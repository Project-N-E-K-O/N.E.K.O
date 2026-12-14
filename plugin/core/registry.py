from __future__ import annotations

from dataclasses import dataclass, field
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from types import SimpleNamespace
import inspect
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Callable, Mapping, Type, Optional, Iterable, cast

from plugin.logging_config import logger

_DEFAULT_LOGGER = logger


_pending_async_shutdown_tasks: set = set()


def _wrap_logger(logger: Any) -> Any:
    """Backward-compatible helper now returning logger directly."""
    return logger


def _import_plugin_entry_module(module_path: str, toml_path: Path, logger: Any) -> Any:
    """Use host import fallbacks lazily so built-in plugins packages cannot shadow user namespaces."""

    from plugin.core.host import _import_plugin_module

    return _import_plugin_module(module_path, toml_path, logger)


try:
    import tomllib  # type: ignore[attr-defined]
except ImportError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]

from plugin._types.events import EventHandler, EventMeta, EVENT_META_ATTR
from plugin._types.entry_metadata import (
    ENTRY_CONTRACT_BOOL_FIELDS,
    ENTRY_CONTRACT_MAPPING_FIELDS,
    ENTRY_PROJECTION_SHAPED_FIELDS,
    entry_contract_fields,
    unhandled_entry_contract_fields,
)
from plugin._types.version import SDK_VERSION
from plugin.sdk.shared.core.events import EventMeta as SdkEventMeta
from plugin.sdk.shared.core.router import router_entry_meta, router_entry_permissions, router_permissions
from plugin.sdk.shared.permissions.narrowing import (
    Component,
    component_label,
    read_declared_permission_ids,
    resolve_component_permissions,
    static_entry_hooks,
    with_permissions,
)
from plugin.server.infrastructure.config_resolver import read_plugin_config_from_path, resolve_plugin_config_from_path
from plugin.server.infrastructure.runtime_overrides import (
    RuntimeOverrideReadError,
    get_runtime_auto_start_override,
    get_runtime_override,
    runtime_override_key,
)
from plugin.core.state import state
from plugin.core.status import notify_plugin_status_available
from plugin.core.entry_points import normalize_plugin_entry_point
from plugin._types.models import PluginMeta, PluginAuthor, PluginDependency
from plugin._types.plugin_types import (
    SUPPORTED_PLUGIN_TYPES,
    format_unsupported_plugin_type,
)
from plugin.core.ui_manifest import normalize_plugin_ui_manifest
from plugin.settings import (
    BUILTIN_PLUGIN_CONFIG_ROOT,
    PLUGIN_ENABLE_ID_CONFLICT_CHECK,
    PLUGIN_ENABLE_DEPENDENCY_CHECK,
)
from plugin.utils import parse_bool_config
from plugin.utils.path_resolution import PathResolutionCache, canonical_read_path

# Import dependency helpers from dependency.py.
from plugin.core.dependency import (
    _parse_specifier,
    _version_matches,
    _check_plugin_dependency,
    _parse_plugin_dependencies,
    _topological_sort_plugins,
)
from plugin.core.python_dependencies import (
    collect_project_python_requirements,
    find_missing_python_requirements,
    load_pyproject_toml,
    split_host_provided_requirements,
)

try:
    from packaging.version import Version, InvalidVersion
    from packaging.specifiers import SpecifierSet, InvalidSpecifier
except ImportError:  # pragma: no cover
    Version = None  # type: ignore
    InvalidVersion = Exception  # type: ignore
    SpecifierSet = None  # type: ignore
    InvalidSpecifier = Exception  # type: ignore


# SimpleEntryMeta is removed; use sdk/events.py EventMeta everywhere.


@dataclass
class PluginContext:
    """Plugin-load context containing parsed configuration."""
    pid: str
    toml_path: Path
    conf: Dict[str, Any]
    pdata: Dict[str, Any]
    entry: str
    dependencies: List[PluginDependency]
    sdk_supported_str: Optional[str]
    sdk_recommended_str: Optional[str]
    sdk_untested_str: Optional[str]
    sdk_conflicts_list: List[str]
    enabled: bool
    auto_start: bool
    activation: str = "always"
    idle_freeze_seconds: Optional[int] = None
    runtime_timeout: Optional[float] = None
    python_requirements: List[str] = field(default_factory=list)
    python_requirement_paths: List[Path] = field(default_factory=list)
    runtime_override_key: str = ""  # Empty if discovery could not verify the preference source.


def _extract_plugin_ui_config(conf: Dict[str, Any], *, plugin_id: str, logger: Any) -> Optional[Dict[str, Any]]:
    _ = logger
    return normalize_plugin_ui_manifest(conf, plugin_id=plugin_id)


def _extract_plugin_service_config(conf: Dict[str, Any], pdata: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    raw = pdata.get("service")
    if not isinstance(raw, Mapping):
        plugin_sec = conf.get("plugin")
        raw = plugin_sec.get("service") if isinstance(plugin_sec, Mapping) else None
    if not isinstance(raw, Mapping):
        return None
    return {
        "enabled": parse_bool_config(raw.get("enabled"), default=False),
        "websocket": parse_bool_config(raw.get("websocket"), default=False),
    }


# Mapping from (plugin_id, entry_id) -> actual python method name on the instance.
plugin_entry_method_map: Dict[tuple, str] = {}


def _collect_plugin_python_requirements(
    conf: Dict[str, Any],
    toml_path: Path,
    logger: Any,
    plugin_id: str,
) -> List[str]:
    """Collect plugin Python dependencies from pyproject.toml and legacy requirements.txt."""
    collected: List[str] = []
    seen: set[str] = set()

    def _add_req(item: Any, source: str) -> None:
        if not isinstance(item, str):
            logger.warning(
                "Plugin {}: python dependency in {} must be string, got {}; skipping",
                plugin_id,
                source,
                type(item).__name__,
            )
            return
        req_text = item.strip()
        if not req_text or req_text.startswith("#"):
            return
        key = req_text.lower()
        if key in seen:
            return
        seen.add(key)
        collected.append(req_text)

    try:
        python_requirements = collect_project_python_requirements(load_pyproject_toml(toml_path.parent))
        external_requirements, _host_requirements = split_host_provided_requirements(python_requirements)
        for dep in external_requirements:
            _add_req(dep, "pyproject.toml [project].dependencies")
    except Exception as exc:
        logger.warning(
            "Plugin {}: failed to read pyproject.toml Python dependencies: {}",
            plugin_id,
            exc,
        )

    req_file = toml_path.parent / "requirements.txt"
    if req_file.exists():
        try:
            for raw_line in req_file.read_text(encoding="utf-8").splitlines():
                line = raw_line.split("#", 1)[0].strip()
                if not line:
                    continue
                _add_req(line, "requirements.txt")
        except OSError as exc:
            logger.warning(
                "Plugin {}: failed to read {}: {}",
                plugin_id,
                req_file,
                exc,
            )

    return collected


PYTHON_DEPENDENCIES_PENDING = "PythonDependenciesPending"


def missing_dependencies_error_type(plugin_dir: Path) -> str:
    """Error type for a plugin whose declared Python dependencies are missing.

    ``PythonDependenciesPending`` when they install from the plugin's uv.lock
    (no vendor/ shipped, or one the host installed from the lock), so the
    plugin manager can offer that; ``MissingPythonDependencies`` otherwise.
    """
    from plugin.neko_plugin_cli.core.uv_lock_install import lock_install_applies

    try:
        # Built-in plugins keep the old path: the install endpoint refuses them.
        applies = lock_install_applies(plugin_dir) and not is_builtin_plugin_dir(plugin_dir)
    except OSError:
        applies = False
    return PYTHON_DEPENDENCIES_PENDING if applies else "MissingPythonDependencies"


def is_builtin_plugin_dir(plugin_dir: Path) -> bool:
    """Under the built-in plugin root: its dependencies are never installed from a lock here."""
    from plugin.settings import BUILTIN_PLUGIN_CONFIG_ROOT

    try:
        return Path(plugin_dir).resolve().is_relative_to(Path(BUILTIN_PLUGIN_CONFIG_ROOT).resolve())
    except OSError:
        return False


def lock_dependencies_stale(plugin_dir: Path, *, plugin_id: str | None = None) -> bool:
    """A lock-installed vendor/ made for another uv.lock, Python or platform.

    Its versions may still satisfy the declared requirements, so the missing
    check alone would list the plugin as stopped; the start gate refuses it
    and the plugin manager offers to install again, so the list says so too.
    """
    from plugin.neko_plugin_cli.core.uv_lock_install import lock_install_applies

    try:
        if not (
            lock_install_applies(plugin_dir)
            and not is_builtin_plugin_dir(plugin_dir)
        ):
            return False
    except OSError:
        return False

    try:
        from plugin.server.application.plugin_lock_dependencies import dependencies_pending

        return bool(dependencies_pending(plugin_dir, plugin_id=plugin_id))
    except Exception:
        return True


def _plugin_vendor_path(toml_path: Path) -> Path:
    return toml_path.parent / "vendor"


def _collect_plugin_python_requirement_paths(
    toml_path: Path,
    plugin_id: str | None = None,
) -> List[Path]:
    plugin_dir = toml_path.parent
    vendor_dir = _plugin_vendor_path(toml_path)
    try:
        from plugin.neko_plugin_cli.core.uv_lock_install import (
            lock_install_applies,
            lock_vendor_stale,
        )
        from plugin.server.application.plugin_lock_dependencies import (
            dependencies_pending,
            resolve_effective_vendor_dir,
        )

        if lock_install_applies(plugin_dir) and not is_builtin_plugin_dir(plugin_dir):
            if lock_vendor_stale(plugin_dir):
                if not dependencies_pending(plugin_dir, plugin_id=plugin_id):
                    ext_vendor = resolve_effective_vendor_dir(plugin_dir, plugin_id=plugin_id)
                    if (
                        ext_vendor is not None
                        and ext_vendor.resolve(strict=False) != vendor_dir.resolve(strict=False)
                        and ext_vendor.is_dir()
                    ):
                        return [ext_vendor]
                return []
            if not dependencies_pending(plugin_dir, plugin_id=plugin_id):
                ext_vendor = resolve_effective_vendor_dir(plugin_dir, plugin_id=plugin_id)
                if ext_vendor is not None and ext_vendor.is_dir():
                    return [ext_vendor]
            return []
    except (ImportError, OSError):
        pass
    if vendor_dir.is_dir():
        return [vendor_dir]
    return []


def _ensure_python_requirement_paths(paths: Iterable[Path | str], logger: Any, plugin_id: str) -> None:
    for path in paths:
        value = str(path)
        if not value or value in sys.path:
            continue
        sys.path.insert(0, value)
        logger.info("Plugin {}: added Python requirement path to sys.path: {}", plugin_id, value)


def _find_missing_python_requirements(
    requirements: List[str],
    search_paths: Iterable[Path | str] | None = None,
) -> List[str]:
    """Return unsatisfied requirement specs based on installed distributions."""
    try:
        return find_missing_python_requirements(requirements, search_paths=search_paths)
    except Exception as e:
        logger.warning(
            "Failed to enumerate installed distributions, dependency checks will be skipped: {}",
            e,
        )
        return []


def get_plugins() -> List[Dict[str, Any]]:
    """Return list of plugin dicts (in-process access)."""
    with state.acquire_plugins_read_lock():
        return list(state.plugins.values())


def _calculate_plugin_hash(config_path: Optional[Path] = None, entry_point: Optional[str] = None, plugin_data: Optional[Dict[str, Any]] = None) -> str:
    """
    Hash plugin content for equality comparisons.
    
    Normalize paths through absolute resolve so identical plugins produce stable hashes.
    
    Args:
        config_path: Plugin configuration path.
        entry_point: Plugin entrypoint.
        plugin_data: Optional configuration containing id/name/version/entry.
    
    Returns:
        Hexadecimal plugin hash.
    """
    hash_data = []
    
    # Include optional config paths, normalized for consistency.
    if config_path:
        try:
            # resolve() obtains absolute normalized paths.
            resolved_path = config_path.resolve()
            # Use string forms for cross-platform consistency.
            hash_data.append(f"config_path:{str(resolved_path)}")
        except (OSError, RuntimeError):
            # On resolution failure, use the original path string.
            hash_data.append(f"config_path:{str(config_path)}")
    
    # Include optional entrypoints in standard format.
    if entry_point:
        hash_data.append(f"entry_point:{entry_point.strip()}")
    
    # Include key fields from optional plugin configuration.
    if plugin_data:
        # Identify plugins through key fields in stable order.
        key_fields = ["id", "name", "version", "entry"]
        for field in key_fields:
            if field in plugin_data:
                value = plugin_data[field]
                # Convert values to strings, mapping None to empty.
                if value is None:
                    value = ""
                else:
                    value = str(value).strip()
                hash_data.append(f"{field}:{value}")
    
    # Compute hashes.
    content = "|".join(hash_data)
    return hashlib.sha256(content.encode('utf-8')).hexdigest()[:16]  # Use the first 16 characters as short IDs.


def _get_existing_plugin_info(plugin_id: str) -> Optional[Dict[str, Any]]:
    """
    Get existing plugin information.
    
    Args:
        plugin_id: Plugin ID.
    
    Returns:
        Dict with config_path/entry_point/plugin_meta/etc., or None if absent.
    """
    result = {}
    
    # Required order: plugins_lock -> plugin_hosts_lock -> event_handlers_lock.
    # Get plugin metadata from plugins first.
    with state.acquire_plugins_read_lock():
        if plugin_id in state.plugins:
            plugin_meta_raw = state.plugins[plugin_id]
            if isinstance(plugin_meta_raw, dict):
                result["plugin_meta"] = plugin_meta_raw
                meta_config_path = plugin_meta_raw.get("config_path")
                meta_entry_point = plugin_meta_raw.get("entry_point")
                if meta_config_path:
                    result["config_path"] = meta_config_path
                if meta_entry_point:
                    result["entry_point"] = meta_entry_point
            else:
                result["plugin_meta"] = plugin_meta_raw
                meta_config_path = getattr(plugin_meta_raw, "config_path", None)
                meta_entry_point = getattr(plugin_meta_raw, "entry_point", None)
                if meta_config_path:
                    result["config_path"] = meta_config_path
                if meta_entry_point:
                    result["entry_point"] = meta_entry_point
    
    # Then runtime data from plugin_hosts, possibly newer.
    with state.acquire_plugin_hosts_read_lock():
        if plugin_id in state.plugin_hosts:
            host = state.plugin_hosts[plugin_id]
            config_path = getattr(host, 'config_path', None)
            entry_point = getattr(host, 'entry_point', None)
            if config_path:
                result["config_path"] = config_path
            if entry_point:
                result["entry_point"] = entry_point
    
    # Return if any information was found.
    if result:
        return result
    
    return None


def _resolve_plugin_id_conflict(
    plugin_id: str,
    logger: Any,  # loguru.Logger or logging.Logger
    config_path: Optional[Path] = None,
    entry_point: Optional[str] = None,
    plugin_data: Optional[Dict[str, Any]] = None,
    *,
    purpose: str = "load",
    enable_rename: Optional[bool] = None,
    read_cache: PathResolutionCache | None = None,
) -> Optional[str]:
    """
    Detect and resolve plugin ID conflicts.
    
    If IDs already exist in plugins or plugin_hosts, generate
    unique IDs with numeric suffixes and log warnings.
    Identical content hashes produce more detailed diagnostics.
    
    Args:
        plugin_id: Original ID.
        logger: Logger.
        config_path: Optional current config path for hashing.
        entry_point: Optional current entrypoint for hashing.
        plugin_data: Optional current configuration for hashing.
    
    Returns:
        Resolved ID, original if no conflict, or None for duplicate loading.
    """
    logger = _wrap_logger(logger)
    _ = entry_point
    _ = plugin_data

    if enable_rename is None:
        enable_rename = bool(PLUGIN_ENABLE_ID_CONFLICT_CHECK)

    purpose_norm = str(purpose).strip().lower() if isinstance(purpose, str) else "load"
    if purpose_norm not in ("load", "register"):
        purpose_norm = "load"

    cur_path: Optional[Path] = None
    if config_path is not None:
        try:
            cur_path = canonical_read_path(Path(config_path), cache=read_cache)
        except (OSError, RuntimeError):
            cur_path = Path(config_path)

    with state.acquire_plugins_read_lock():
        plugins_snapshot = dict(state.plugins)
    with state.acquire_plugin_hosts_read_lock():
        hosts_snapshot = dict(state.plugin_hosts)

    def _resolve_existing_path(v: Any) -> Optional[Path]:
        if v is None:
            return None
        try:
            return canonical_read_path(Path(v), cache=read_cache)
        except (OSError, RuntimeError, TypeError, ValueError):
            try:
                return Path(v)
            except Exception:
                return None

    def _get_id_ref(pid: str) -> tuple[Optional[Path], Optional[str]]:
        host = hosts_snapshot.get(pid)
        if host is not None:
            hp = _resolve_existing_path(getattr(host, "config_path", None))
            he = getattr(host, "entry_point", None)
            return hp, str(he) if isinstance(he, str) and he else None
        meta = plugins_snapshot.get(pid)
        if isinstance(meta, dict):
            mp = _resolve_existing_path(meta.get("config_path"))
            me = meta.get("entry_point")
            return mp, str(me) if isinstance(me, str) and me else None
        return None, None

    def _find_id_by_path(p: Path) -> Optional[str]:
        for pid, host in hosts_snapshot.items():
            hp = _resolve_existing_path(getattr(host, "config_path", None))
            if hp is not None and hp == p:
                return str(pid)
        for pid, meta in plugins_snapshot.items():
            if not isinstance(meta, dict):
                continue
            mp = _resolve_existing_path(meta.get("config_path"))
            if mp is not None and mp == p:
                return str(pid)
        return None

    if cur_path is not None:
        existing_by_path = _find_id_by_path(cur_path)
        if isinstance(existing_by_path, str) and existing_by_path:
            if existing_by_path == str(plugin_id):
                if purpose_norm == "load" and str(plugin_id) in hosts_snapshot:
                    return None
                return str(plugin_id)
            return None

    desired = str(plugin_id)
    if desired not in plugins_snapshot and desired not in hosts_snapshot:
        return desired

    existing_path, _existing_entry = _get_id_ref(desired)
    if cur_path is not None and existing_path is not None and cur_path == existing_path:
        if purpose_norm == "load" and desired in hosts_snapshot:
            return None
        return desired

    if purpose_norm == "register" and desired in hosts_snapshot and desired not in plugins_snapshot:
        return desired

    if not bool(enable_rename):
        return None

    counter = 1
    new_id = f"{desired}_{counter}"
    while new_id in plugins_snapshot or new_id in hosts_snapshot:
        counter += 1
        new_id = f"{desired}_{counter}"
    logger.warning(
        "Plugin ID conflict detected: '{}' is already taken by a different plugin. Renaming to '{}'",
        desired,
        new_id,
    )
    return new_id


def register_plugin(
    plugin: PluginMeta,
    logger: Optional[Any] = None,  # loguru.Logger or logging.Logger
    config_path: Optional[Path] = None,
    entry_point: Optional[str] = None,
    *,
    read_cache: PathResolutionCache | None = None,
) -> Optional[str]:
    """
    Register a plugin.
    
    Args:
        plugin: Plugin metadata.
        logger: Optional logger for conflict detection.
        config_path: Optional configuration path for hashing.
        entry_point: Optional entrypoint for hashing.
    
    Returns:
        Actual registered ID, renamed on conflicts.
    """
    logger_ = cast(Any, _wrap_logger(logger or _DEFAULT_LOGGER))

    plugin_type = getattr(plugin, "type", None)
    plugin_id = getattr(plugin, "id", "<unknown>")
    if not isinstance(plugin_type, str) or plugin_type not in SUPPORTED_PLUGIN_TYPES:
        logger_.error(format_unsupported_plugin_type(plugin_type, plugin_id=plugin_id))
        return None

    # Prepare plugin data for hashing.
    plugin_data = {
        "id": plugin.id,
        "name": plugin.name,
        "version": plugin.version,
        "entry": entry_point or "",
    }

    # Detect/resolve ID conflicts.
    resolved_id = _resolve_plugin_id_conflict(
        plugin.id,
        logger_,
        config_path=config_path,
        entry_point=entry_point,
        plugin_data=plugin_data,
        purpose="register",
        enable_rename=bool(PLUGIN_ENABLE_ID_CONFLICT_CHECK),
        read_cache=read_cache,
    )
    
    # None denotes duplicate loading; skip registration.
    if resolved_id is None:
        logger_.warning(
            "Plugin {} is already loaded (duplicate detected), skipping registration",
            plugin.id
        )
        # Return None as the duplicate-load marker.
        return None
    
    # Update metadata after ID renaming.
    if resolved_id != plugin.id:
        plugin = plugin.model_copy(update={"id": resolved_id})

    with state.acquire_plugins_write_lock():
        plugin_dump = plugin.model_dump()
        if config_path is not None:
            plugin_dump["config_path"] = str(config_path)
        if entry_point is not None:
            plugin_dump["entry_point"] = entry_point
        state.plugins[resolved_id] = plugin_dump
    state.invalidate_snapshot_cache("plugins")

    return resolved_id


def _copied_entry_value(value: Any) -> Any:
    """A private copy of a decorator value, or the value itself if it cannot be copied.

    Registry records must not alias the decorator's mutable mappings, but a
    lock or a client handle stashed in decorator metadata makes ``deepcopy``
    raise, and swallowing that would silently drop the configured override
    that shares the same loop iteration. Sharing such a value is the lesser
    harm: it is exactly what the decorator handler itself references.
    """
    try:
        return deepcopy(value)
    except Exception:
        return value


def _inherited_entry_field(base_meta: Any, field_name: str, fallback: Any) -> Any:
    """A display field the declaration never mentions inherits the decorator's.

    Same rule the control fields follow: writing an empty value is a
    declaration, not a fallback. Only a field the declaration never mentions
    falls back to the decorator.
    """
    # Missing fields must inherit decorators: manifest-only timeout overrides previously erased name/
    # description/input_schema. Empty schemas make panels/agents call without parameters,
    # while children still validate actual decorator schemas and
    # reject calls (codex).
    inherited = getattr(base_meta, field_name, None) if base_meta is not None else None
    return _copied_entry_value(inherited) if inherited is not None else fallback


def _member_event_meta(member: Any) -> Any:
    """EVENT_META_ATTR of a member, falling back to its __wrapped__ original."""
    event_meta = getattr(member, EVENT_META_ATTR, None)
    if event_meta is None and hasattr(member, "__wrapped__"):
        event_meta = getattr(member.__wrapped__, EVENT_META_ATTR, None)
    return event_meta


def _iter_router_plugin_entries(cls: type) -> Iterable[tuple[str, Any, Any]]:
    """Yield (entry_id, event_meta, handler) for plugin_entry methods of `cls.__routers__`.

    Shared by the execution table and the static preview so both see the same ids.
    A router instance yields its prefix-resolved collect_entries(); a router class
    (or an instance that collects nothing) is scanned statically.
    When multiple routers declare the same entry id, the last router wins (matching runtime).
    """
    router_entries: dict[str, tuple[Any, Any]] = {}
    for router_item in getattr(cls, "__routers__", None) or []:
        if not isinstance(router_item, type) and hasattr(router_item, "collect_entries"):
            try:
                collected = router_item.collect_entries() or {}
            except Exception:
                collected = {}
            for resolved_id, handler in collected.items():
                event_meta = getattr(handler, "meta", None)
                if event_meta is None:
                    continue
                if (getattr(event_meta, "event_type", None) or "plugin_entry") != "plugin_entry":
                    continue
                eid = str(resolved_id or getattr(event_meta, "id", "") or "")
                if eid:
                    router_entries[eid] = (event_meta, getattr(handler, "handler", handler))
            if collected:
                continue

        router_cls = router_item if isinstance(router_item, type) else type(router_item)
        # One broken router must not drop the entries other routers already yielded.
        try:
            members = inspect.getmembers(router_cls)
        except Exception as e:
            logger.warning("Failed to scan router {} for entries: {}", router_cls, e)
            continue
        try:
            router_level = router_permissions(router_cls)
        except TypeError as e:
            logger.warning("Router {} declares invalid permissions: {}", router_cls, e)
            router_level = None
        for name, member in members:
            if name.startswith("_"):  # runtime _collect_decorated_entries skips these too
                continue
            event_meta = _member_event_meta(member)
            if not event_meta:
                continue
            if (getattr(event_meta, "event_type", None) or "plugin_entry") != "plugin_entry":
                continue
            if isinstance(event_meta, SdkEventMeta):
                # Same router-class inference as the runtime collect_entries(),
                # so a preview carries the contract the running entry will have.
                try:
                    event_meta = router_entry_meta(event_meta, getattr(member, "__func__", member), router_cls)
                except Exception as e:
                    logger.warning("Failed to infer router entry contract {}.{}: {}", router_cls, name, e)
                # Entries that do not narrow inherit the router's narrowing, as at runtime.
                event_meta = router_entry_permissions(event_meta, router_level)
            eid = str(getattr(event_meta, "id", None) or name)
            if eid:
                router_entries[eid] = (event_meta, member)

    yield from ((eid, meta, handler) for eid, (meta, handler) in router_entries.items())


# Stand-in metadata for an entry only the manifest's ``entries`` table
# declares (a plain method): no narrowing of its own, but entry hooks
# targeting it are still checked.
_MANIFEST_ONLY_ENTRY = SimpleNamespace(permissions=None)


def _manifest_entry_ids(conf: dict, pdata: dict) -> List[str]:
    ids: List[str] = []
    for ent in _effective_entries(conf, pdata):
        eid = ent.get("id") if isinstance(ent, dict) else str(ent)
        if eid:
            ids.append(str(eid))
    return ids


def _narrowed_components(
    pid: str,
    cls: type,
    manifest_path: Optional[Path],
    components: Dict[Any, tuple[str, str, Any]],
    *,
    report: bool,
) -> Dict[Any, Any]:
    """Registration check for component narrowing, as the plugin process runs it.

    ``components`` maps a caller key to ``(event_type, entry_id, meta)``. The
    result maps the same keys to the meta to register (recording the
    effective ``permissions``), or ``None`` for a component that narrows
    outside plugin.toml and is not registered. One decision for the static
    tables and the plugin process (``resolve_component_permissions``), so
    both list the same entries. ``report`` logs each refusal.

    The declarations are read from the manifest file (``manifest_path``),
    as the plugin process reads them, never from the effective
    configuration. Without a path nothing is checked; hooks still merge.
    """
    hooks = static_entry_hooks(cls)
    if all(getattr(meta, "permissions", None) is None for _, _, meta in components.values()) and all(
        hook.permissions is None for hook in hooks
    ):
        return {key: meta for key, (_, _, meta) in components.items()}
    resolved = resolve_component_permissions(
        {
            key: Component(
                label=component_label(etype, eid),
                event_type=etype,
                entry_id=eid,
                permissions=getattr(meta, "permissions", None),
            )
            for key, (etype, eid, meta) in components.items()
        },
        hooks,
        read_declared_permission_ids(manifest_path),
    )
    result: Dict[Any, Any] = {}
    for key, (_, _, meta) in components.items():
        resolution = resolved[key]
        if not resolution.registered:
            if report:
                for message in resolution.errors:
                    logger.error("Plugin {}: component not registered: {}", pid, message)
            result[key] = None
        else:
            result[key] = with_permissions(meta, resolution.permissions)
    return result


def scan_static_metadata(
    pid: str, cls: type, conf: dict, pdata: dict, *, manifest_path: Optional[Path] = None,
) -> None:
    """
    Scan class attributes without instantiation, extracting @EventHandler metadata into global tables.

    ``manifest_path`` is the plugin.toml the permission narrowing check reads
    its declarations from (see ``_narrowed_components``).
    """
    # Use module-level logger.
    handlers_updated = False
    decorated_entries: dict[str, EventHandler] = {}
    scanned = [(name, member, _member_event_meta(member)) for name, member in inspect.getmembers(cls)]
    # Two class members declaring one id: the later one overwrites the
    # earlier in the tables below, as in the plugin process. Only the winner
    # takes part, so a refused winner closes the id and a refused loser
    # changes nothing.
    winners: dict[tuple[str, str], str] = {}
    for name, _member, event_meta in scanned:
        if event_meta:
            winners[(getattr(event_meta, "event_type", None) or "plugin_entry", str(getattr(event_meta, "id", name)))] = name
    members = [
        (name, member, event_meta)
        for name, member, event_meta in scanned
        if not event_meta
        or winners[(getattr(event_meta, "event_type", None) or "plugin_entry", str(getattr(event_meta, "id", name)))]
        == name
    ]
    try:
        router_items = list(_iter_router_plugin_entries(cls))
        router_error: Exception | None = None
    except Exception as e:
        router_items, router_error = [], e
    decorated_ids = {
        str(getattr(event_meta, "id", name))
        for name, _member, event_meta in members
        if event_meta and (getattr(event_meta, "event_type", None) or "plugin_entry") == "plugin_entry"
    } | {eid for eid, _meta, _handler in router_items}
    narrowed = _narrowed_components(
        pid,
        cls,
        manifest_path,
        {
            **{
                ("class", name): (
                    getattr(event_meta, "event_type", None) or "plugin_entry",
                    str(getattr(event_meta, "id", name)),
                    event_meta,
                )
                for name, _member, event_meta in members
                if event_meta
            },
            **{("router", eid): ("plugin_entry", eid, event_meta) for eid, event_meta, _handler in router_items},
            **{
                ("manifest", eid): ("plugin_entry", eid, _MANIFEST_ONLY_ENTRY)
                for eid in _manifest_entry_ids(conf, pdata)
                if eid not in decorated_ids
            },
        },
        report=True,
    )
    # Entry ids whose winning handler was refused: nothing else registers
    # under them (the plugin process drops the id the same way).
    closed_entries: set[str] = set()
    for name, member, event_meta in members:
        if event_meta:
            narrowed_meta = narrowed[("class", name)]
            if narrowed_meta is None:
                if (getattr(event_meta, "event_type", None) or "plugin_entry") == "plugin_entry":
                    closed_entries.add(str(getattr(event_meta, "id", name)))
                continue
            event_meta = narrowed_meta
            etype = getattr(event_meta, "event_type", None) or "plugin_entry"
            eid = getattr(event_meta, "id", name)
            handler_obj = EventHandler(meta=event_meta, handler=member)
            with state.acquire_event_handlers_write_lock():
                if etype == "plugin_entry":
                    state.event_handlers[f"{pid}.{eid}"] = handler_obj
                    state.event_handlers[f"{pid}:plugin_entry:{eid}"] = handler_obj
                else:
                    state.event_handlers[f"{pid}:{etype}:{eid}"] = handler_obj
            handlers_updated = True
            if etype == "plugin_entry":
                decorated_entries[str(eid)] = handler_obj
                plugin_entry_method_map[(pid, str(eid))] = name
    # Router entries (`__routers__`) must reach event_handlers too, otherwise execution
    # cannot find their timeout and falls back to PLUGIN_EXECUTION_TIMEOUT. Entries on the
    # plugin class win on id clashes. The method is not on the plugin class, so
    # plugin_entry_method_map is not written.
    try:
        if router_error is not None:
            raise router_error
        for eid, event_meta, handler in router_items:
            if eid in decorated_entries or eid in closed_entries:
                continue
            event_meta = narrowed[("router", eid)]
            if event_meta is None:
                closed_entries.add(eid)
                continue
            handler_obj = EventHandler(meta=event_meta, handler=handler)
            with state.acquire_event_handlers_write_lock():
                state.event_handlers[f"{pid}.{eid}"] = handler_obj
                state.event_handlers[f"{pid}:plugin_entry:{eid}"] = handler_obj
            handlers_updated = True
            decorated_entries[eid] = handler_obj
    except Exception as e:
        logger.warning("Plugin {}: failed to scan __routers__ entries: {}", pid, e, exc_info=True)
    entries = _effective_entries(conf, pdata)
    for ent in entries:
        try:
            eid = ent.get("id") if isinstance(ent, dict) else str(ent)
            if not eid or str(eid) in closed_entries:
                continue
            if narrowed.get(("manifest", str(eid)), _MANIFEST_ONLY_ENTRY) is None:
                # An entry hook targeting it lists an undeclared permission.
                continue
            decorated = decorated_entries.get(str(eid))
            try:
                handler_fn = decorated.handler if decorated is not None else getattr(cls, eid)
            except AttributeError:
                logger.warning(
                    "Entry id {} for plugin {} has no handler on class {}, skipping",
                    eid,
                    pid,
                    cls.__name__,
                )
                continue
            declared = _normalized_entry_declaration(ent if isinstance(ent, dict) else {})
            base_meta = decorated.meta if decorated is not None else None
            entry_meta = EventMeta(
                event_type="plugin_entry",
                id=eid,
                name=declared.get("name", _inherited_entry_field(base_meta, "name", "")),
                description=declared.get(
                    "description", _inherited_entry_field(base_meta, "description", "")
                ),
                input_schema=declared.get(
                    "input_schema", _inherited_entry_field(base_meta, "input_schema", {})
                ),
            )
            # Only explicitly configured fields override the decorator contract.
            # Copy decorator metadata where possible; deepcopy fails on locks/modules in metadata/extra,
            # and swallowed TypeError silently drops configured timeouts.
            # Normalization already copied config values, so mutable configuration and
            # registry entries cannot affect one another.
            controls = {
                name: _copied_entry_value(value)
                for name, value in entry_contract_fields(base_meta).items()
            }
            controls.update(
                (name, value)
                for name, value in declared.items()
                if name not in _ENTRY_DISPLAY_FIELDS
            )
            for field_name, value in controls.items():
                setattr(entry_meta, field_name, value)
            eh = EventHandler(meta=entry_meta, handler=handler_fn)
            with state.acquire_event_handlers_write_lock():
                state.event_handlers[f"{pid}.{eid}"] = eh
                state.event_handlers[f"{pid}:plugin_entry:{eid}"] = eh
            handlers_updated = True
        except (AttributeError, KeyError, TypeError) as e:
            logger.warning("Error parsing entry {} for plugin {}: {}", ent, pid, e, exc_info=True)
            # Continue other entries without aborting whole plugin loads.
    if handlers_updated:
        state.invalidate_snapshot_cache("handlers")


def _remove_scanned_metadata(pid: str) -> None:
    removed_any = False
    with state.acquire_event_handlers_write_lock():
        prefix_dot = f"{pid}."
        prefix_colon = f"{pid}:"
        keys_to_remove = [
            key
            for key in list(state.event_handlers.keys())
            if key.startswith(prefix_dot) or key.startswith(prefix_colon)
        ]
        for key in keys_to_remove:
            del state.event_handlers[key]
            removed_any = True
    for plugin_key in list(plugin_entry_method_map.keys()):
        if plugin_key[0] == pid:
            del plugin_entry_method_map[plugin_key]
            removed_any = True
    if removed_any:
        state.invalidate_snapshot_cache("handlers")


def _extract_plugin_toolbar_config(pdata: dict) -> Optional[Dict[str, Any]]:
    """Normalize optional ``[plugin.toolbar]`` recommendations without failing plugin load."""
    raw = pdata.get("toolbar")
    if not isinstance(raw, Mapping):
        return None
    try:
        from plugin.config.schema import PluginToolbarSchema

        validated = PluginToolbarSchema.model_validate(dict(raw))
        dumped = validated.model_dump(exclude_none=True)
        return dumped or None
    except Exception:
        return None


def _normalize_quick_action_config(raw: Any) -> Optional[Dict[str, Any]]:
    """Serialize ``QuickActionConfig`` dataclasses or dicts to a bounded wire mapping."""
    if raw is None:
        return None
    if isinstance(raw, Mapping):
        icon_raw = raw.get("icon")
        priority_raw = raw.get("priority", 0)
    else:
        icon_raw = getattr(raw, "icon", None)
        priority_raw = getattr(raw, "priority", 0)
    icon = icon_raw.strip() if isinstance(icon_raw, str) and icon_raw.strip() else None
    try:
        priority = int(priority_raw) if not isinstance(priority_raw, bool) else 0
    except (TypeError, ValueError, OverflowError):
        priority = 0
    result: Dict[str, Any] = {"priority": priority}
    if icon is not None:
        result["icon"] = icon
    return result


def _build_plugin_meta(
    pid: str,
    pdata: dict,
    *,
    sdk_supported_str: Optional[str] = None,
    sdk_recommended_str: Optional[str] = None,
    sdk_untested_str: Optional[str] = None,
    sdk_conflicts_list: Optional[List[str]] = None,
    dependencies: Optional[List[PluginDependency]] = None,
    input_schema: Optional[Dict[str, Any]] = None,
    plugin_ui: Optional[Dict[str, Any]] = None,
    service_config: Optional[Dict[str, Any]] = None,
) -> PluginMeta:
    """Build PluginMeta centrally, removing disabled/normal duplication."""
    author_data = pdata.get("author")
    author = None
    if author_data and isinstance(author_data, dict):
        author = PluginAuthor(
            name=author_data.get("name"),
            email=author_data.get("email"),
        )

    # Read keywords regex lists and short_description.
    raw_keywords = pdata.get("keywords", [])
    keywords: list[str] = []
    if isinstance(raw_keywords, list):
        for kw in raw_keywords:
            if isinstance(kw, str) and kw.strip():
                keywords.append(kw.strip())
    short_desc = str(pdata.get("short_description", "") or "").strip()
    # Defensive cap on plugin manifest short_description. 200 tokens — same
    # as task_executor's downstream short_description LLM-prompt cap, so the
    # value is consistent across "plugin descriptive blurb" callsites.
    # Byte-level tokenization cannot exceed the UTF-8 byte count. Match the
    # tokenizer fallback's surrogate handling and avoid initializing its large
    # encoding table for descriptions that already fit this upper bound.
    if len(short_desc.encode("utf-8", errors="surrogatepass")) > 200:
        from utils.tokenize import count_tokens, truncate_to_tokens

        if count_tokens(short_desc) > 200:
            short_desc = truncate_to_tokens(short_desc, 200)
    passive = parse_bool_config(pdata.get("passive"), default=False)

    meta = PluginMeta(
        id=pid,
        name=pdata.get("name", pid),
        type=pdata.get("type", "plugin"),
        description=pdata.get("description", ""),
        short_description=short_desc,
        keywords=keywords,
        passive=passive,
        version=pdata.get("version", "0.1.0"),
        sdk_version=sdk_supported_str or SDK_VERSION,
        sdk_recommended=sdk_recommended_str,
        sdk_supported=sdk_supported_str,
        sdk_untested=sdk_untested_str,
        sdk_conflicts=sdk_conflicts_list or [],
        input_schema=input_schema or {"type": "object", "properties": {}},
        author=author,
        dependencies=dependencies or [],
    )
    if plugin_ui is not None:
        setattr(meta, "plugin_ui", plugin_ui)
    toolbar_config = _extract_plugin_toolbar_config(pdata)
    if toolbar_config is not None:
        setattr(meta, "toolbar", toolbar_config)
    if service_config is not None:
        setattr(meta, "service", service_config)
    i18n_config = pdata.get("i18n")
    if not isinstance(i18n_config, dict):
        i18n_config = {}
    setattr(meta, "i18n", {
        "default_locale": str(i18n_config.get("default_locale") or "en"),
        "locales_dir": str(i18n_config.get("locales_dir") or "i18n"),
    })
    return meta


def _entry_mapping(value: Any) -> Dict[str, Any]:
    """A mapping-valued entry field as a dict; anything else is an empty one."""
    if isinstance(value, dict):
        return value
    try:
        if hasattr(value, "model_dump"):
            dumped = value.model_dump()
            return dumped if isinstance(dumped, dict) else {}
    except Exception:
        # A model that cannot dump itself is a preview gap, not a listing failure.
        pass
    return {}


def _entry_string_list(value: Any) -> List[str]:
    """A list-valued entry field with only its distinct, non-blank strings."""
    if not isinstance(value, list):
        return []
    out: List[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        field_name = item.strip()
        if not field_name or field_name in seen:
            continue
        seen.add(field_name)
        out.append(field_name)
    return out


def _set_declared_result_fields(preview: Dict[str, Any], declared: Any) -> None:
    """Write llm_result_fields only when the source actually declared a list.

    Absence and an explicit empty list mean different things downstream: the
    consumer derives the fields from llm_result_schema when the key is missing
    and takes a list as the final answer.
    """
    # Normalizing absent fields to [] looks explicit and disables consumer schema inference,
    # while handlers still infer, making before/after startup result fields disagree.
    # SDK inference uses required; all-default models have empty required and None
    # fields despite schema properties, so this path is real (coderabbit).
    if isinstance(declared, list):
        preview["llm_result_fields"] = _entry_string_list(declared)


def _entry_preview(pid: str, eid: str, event_meta: Any) -> Dict[str, Any]:
    """Build the static preview dict for one entry.

    One builder for decorator entries, router entries and the skeleton of a
    config-only entry (``event_meta=None``), so the three previews cannot
    drift apart when the entry contract grows.
    """
    name_obj = getattr(event_meta, "name", None)
    description_obj = getattr(event_meta, "description", None)
    return_message_obj = getattr(event_meta, "return_message", None)
    if name_obj is None:
        name_obj = ""
    if description_obj is None:
        description_obj = ""
    if return_message_obj is None:
        return_message_obj = ""
    preview: Dict[str, Any] = {
        "id": eid,
        "name": name_obj if isinstance(name_obj, (str, dict)) else str(name_obj),
        "description": description_obj if isinstance(description_obj, (str, dict)) else str(description_obj),
        "event_key": f"{pid}.{eid}",
        "input_schema": _entry_mapping(getattr(event_meta, "input_schema", {}) or {}),
        "return_message": return_message_obj if isinstance(return_message_obj, (str, dict)) else str(return_message_obj),
        "event_type": str(getattr(event_meta, "event_type", "plugin_entry") or "plugin_entry"),
        "kind": str(getattr(event_meta, "kind", "action") or "action"),
        "auto_start": bool(getattr(event_meta, "auto_start", False)),
        "timeout": getattr(event_meta, "timeout", None),
        "model_validate": bool(getattr(event_meta, "model_validate", True)),
        "llm_result_schema": _entry_mapping(getattr(event_meta, "llm_result_schema", {}) or {}),
        "metadata": _entry_mapping(getattr(event_meta, "metadata", {}) or {}),
    }
    _set_declared_result_fields(preview, getattr(event_meta, "llm_result_fields", None))
    meta_dict = getattr(event_meta, "metadata", None)
    if isinstance(meta_dict, dict) and "llm_result_fields" in meta_dict:
        preview["llm_result_fields"] = meta_dict["llm_result_fields"]
    if bool(getattr(event_meta, "quick_action", False)):
        preview["quick_action"] = True
        qa_cfg = _normalize_quick_action_config(getattr(event_meta, "quick_action_config", None))
        if qa_cfg is not None:
            preview["quick_action_config"] = qa_cfg
    for name, value in unhandled_entry_contract_fields(event_meta, ENTRY_PROJECTION_SHAPED_FIELDS).items():
        preview[name] = _entry_mapping(value) if name in ENTRY_CONTRACT_MAPPING_FIELDS else value
    return preview


def _effective_entries(conf: dict, pdata: dict) -> Any:
    """The ``entries`` table the effective configuration declares.

    Selected by key presence, not by truthiness. An overlay that sets
    ``entries = []`` is removing them, and ``deep_merge`` keeps that empty list;
    reading it as "no entries table here" falls through to the manifest and
    shows the user the very entries their configuration removed (coderabbit).
    """
    for table in (conf, pdata):
        if isinstance(table, dict) and "entries" in table:
            value = table["entries"]
            return value if isinstance(value, (list, dict)) else []
    return []


_ENTRY_DISPLAY_FIELDS = ("name", "description", "input_schema")
_ENTRY_BOOL_FIELDS = ENTRY_CONTRACT_BOOL_FIELDS
_ENTRY_MAPPING_FIELDS = ("input_schema", *ENTRY_CONTRACT_MAPPING_FIELDS)
_ENTRY_TEXT_FIELDS = ("name", "description", "return_message")


def _normalized_entry_declaration(declaration: Dict[str, Any]) -> Dict[str, Any]:
    """Every field a configured entry mentions, coerced to its wire shape.

    Presence is the declaration: an explicit empty value stays an explicit
    empty value. The shapes match what decorator previews already carry, so a
    preview and a handler built from one declaration agree, and a manifest typo
    (``metadata = "x"``, ``llm_result_fields = ["a", 1]``) cannot put a
    non-mapping or a non-string item on the wire. Values are copied so registry
    records never alias the mutable configuration tables.
    """
    fields = entry_contract_fields(declaration)
    # The output contract runs in the plugin process from the decorator; a
    # manifest override would be published but never enforced, so it is not
    # taken (neko-plugin validate warns about it).
    # ``permissions`` (component narrowing) is checked at registration from
    # the decorator; a manifest value would skip that check, so it is not taken.
    for name in ("output_schema", "strict_output", "permissions"):
        fields.pop(name, None)
    for name in _ENTRY_DISPLAY_FIELDS:
        if name in declaration:
            fields[name] = declaration[name]
    for name, value in list(fields.items()):
        if name == "kind":
            fields[name] = str(value or "action")
        elif name in _ENTRY_BOOL_FIELDS:
            fields[name] = bool(value)
        elif name in _ENTRY_MAPPING_FIELDS:
            fields[name] = _entry_mapping(value)
        elif name == "llm_result_fields":
            # Only lists declare values; wrong types must not mean explicit clearing,
            # disabling schema fallback. Treat nonlists as absent keys.
            if isinstance(value, list):
                fields[name] = _entry_string_list(value)
            else:
                del fields[name]
        elif name in _ENTRY_TEXT_FIELDS:
            fields[name] = value if isinstance(value, (str, dict)) else str(value or "")
    return deepcopy(fields)


def _overlay_entry_declaration(
    previews: list[dict[str, Any]], conf: dict, pdata: dict,
) -> list[dict[str, Any]]:
    """Apply every explicitly declared field to scanned or packaged previews.

    Same presence-based precedence the registration path uses, display fields
    included: preview and handler must describe one entry the same way. Only a
    preview some declaration matches is rebuilt; the others pass through as
    they are, so a plugin without an ``entries`` table costs nothing here.
    """
    results = list(previews)
    positions = {str(entry.get("id")): index for index, entry in enumerate(results)}
    for declaration in _effective_entries(conf, pdata):
        if not isinstance(declaration, dict):
            continue
        position = positions.get(str(declaration.get("id")))
        if position is None:
            continue
        preview = dict(results[position])
        # Decorators populate seen first, suppressing configured previews, so explicit config
        # name/description/input_schema overrides never reach lists. Stopped plugins report
        # decorator schemas, running ones config schemas, making clients construct
        # calls from conflicting parameter sets (codex).
        declared = _normalized_entry_declaration(declaration)
        if "metadata" in declared and "llm_result_fields" not in declared:
            # Result fields may originate in legacy decorator metadata. Replacing all metadata
            # makes handler query_service fall back to SDK fields/schema inference;
            # previews must mirror that instead of retaining obsolete values.
            old_metadata = preview.get("metadata")
            if isinstance(old_metadata, dict) and "llm_result_fields" in old_metadata:
                preview.pop("llm_result_fields", None)
            if "llm_result_fields" in declared["metadata"]:
                declared["llm_result_fields"] = declared["metadata"]["llm_result_fields"]
        preview.update(declared)
        results[position] = preview
    return results


def _extract_entries_preview(
    pid: str, cls: type, conf: dict, pdata: dict, *, manifest_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Extract entry metadata for UI visibility without registering event handlers.

    NOTE: This function must not touch state.event_handlers. It is intended for disabled
    plugins (visibility only) so that UI can still display entries.
    """
    results: List[Dict[str, Any]] = []
    seen: set[str] = set()

    # 1) Decorator-based metadata (@plugin_entry / EVENT_META_ATTR)
    class_items: list[tuple[str, Any]] = []
    class_positions: dict[str, int] = {}
    try:
        for name, member in inspect.getmembers(cls):
            event_meta = _member_event_meta(member)

            if not event_meta:
                continue
            etype = getattr(event_meta, "event_type", None) or "plugin_entry"
            if etype != "plugin_entry":
                continue

            eid = str(getattr(event_meta, "id", None) or name)
            if not eid:
                continue
            if eid in class_positions:
                # Two members declare the id: the later one is what the
                # registration scan and the plugin process keep.
                class_items[class_positions[eid]] = (eid, event_meta)
                continue
            seen.add(eid)
            class_positions[eid] = len(class_items)
            class_items.append((eid, event_meta))
    except Exception:
        # Best-effort: preview must never break plugin listing.
        pass

    # 1b) Router-decorated entries declared via `__routers__`.
    #     @plugin_entry decorates PluginRouter subclass methods, but static previews
    #     previously inspected plugin-class members only, hiding router entries
    #     from UI/agent lists, meow. Also scan __routers__ classes/instances,
    #     extracting metadata only without runtime activation, like step 1.
    #
    #     For instances, prefer collect_entries() with resolved prefixes,
    #     preventing preview/runtime ID differences and false seen deduplication, meow.
    router_items: list[tuple[str, Any]] = []
    try:
        for eid, event_meta, _handler in _iter_router_plugin_entries(cls):
            if eid in seen:
                continue
            seen.add(eid)
            router_items.append((eid, event_meta))
    except Exception:
        pass

    # Same narrowing decision as the registration scan (refusals are logged
    # there, not on every preview). A refused id stays in ``seen``: no other
    # declaration shows it, matching the registered tables.
    items = class_items + router_items
    manifest_only = [eid for eid in _manifest_entry_ids(conf, pdata) if eid not in seen]
    try:
        narrowed = _narrowed_components(
            pid,
            cls,
            manifest_path,
            {
                **{index: ("plugin_entry", eid, meta) for index, (eid, meta) in enumerate(items)},
                **{("manifest", eid): ("plugin_entry", eid, _MANIFEST_ONLY_ENTRY) for eid in manifest_only},
            },
            report=False,
        )
    except Exception:
        narrowed = {index: meta for index, (_eid, meta) in enumerate(items)}
    # Manifest-only ids an entry hook closes: shown nowhere.
    seen.update(eid for eid in manifest_only if narrowed.get(("manifest", eid), _MANIFEST_ONLY_ENTRY) is None)
    for index, (eid, _meta) in enumerate(items):
        event_meta = narrowed[index]
        if event_meta is None:
            continue
        try:
            results.append(_entry_preview(pid, eid, event_meta))
        except Exception:
            # Best-effort, like the scans above.
            continue

    # 2) Config-specified entries (conf/pdata). Only the skeleton is built here:
    #    the declared fields are written by the overlay below, the same way it
    #    writes them onto decorator previews, so there is one normalization.
    for ent in _effective_entries(conf, pdata):
        eid = str(ent.get("id") or "") if isinstance(ent, dict) else str(ent)
        if not eid or eid in seen:
            continue
        seen.add(eid)
        results.append(_entry_preview(pid, eid, None))

    return _overlay_entry_declaration(results, conf, pdata)


# ============================================================================
# load_plugins_from_toml helpers.
# ============================================================================

def _check_sdk_compatibility(
    pid: str,
    sdk_config: Optional[Dict[str, Any]],
    logger: Any,
) -> tuple[bool, Optional[str], Optional[str], Optional[str], List[str]]:
    """
    Check plugin SDK version compatibility.
    
    Args:
        pid: Plugin ID.
        sdk_config: plugin.sdk configuration.
        logger: Logger.
    
    Returns:
        (is_compatible, sdk_supported_str, sdk_recommended_str, sdk_untested_str, sdk_conflicts_list)
        is_compatible is False for incompatible versions.
    """
    sdk_supported_str = None
    sdk_recommended_str = None
    sdk_untested_str = None
    sdk_conflicts_list: List[str] = []
    
    # Parse SDK configuration.
    if isinstance(sdk_config, dict):
        sdk_recommended_str = sdk_config.get("recommended")
        sdk_supported_str = sdk_config.get("supported") or sdk_config.get("compatible")
        sdk_untested_str = sdk_config.get("untested")
        raw_conflicts = sdk_config.get("conflicts") or []
        if isinstance(raw_conflicts, list):
            sdk_conflicts_list = [str(c) for c in raw_conflicts if c]
        elif isinstance(raw_conflicts, str) and raw_conflicts.strip():
            sdk_conflicts_list = [raw_conflicts.strip()]
    elif sdk_config is not None:
        logger.error(
            "Plugin {}: SDK configuration must be a dict (plugin.sdk block), got {}; skipping load",
            pid, type(sdk_config).__name__
        )
        return False, None, None, None, []
    
    # Version checks.
    host_version_obj: Optional[Any] = None
    if Version and SpecifierSet:
        try:
            host_version_obj = Version(SDK_VERSION)
        except InvalidVersion as e:
            logger.error("Invalid host SDK_VERSION {}: {}", SDK_VERSION, e)
            host_version_obj = None
    
    if host_version_obj:
        supported_spec = _parse_specifier(sdk_supported_str, logger)
        recommended_spec = _parse_specifier(sdk_recommended_str, logger)
        untested_spec = _parse_specifier(sdk_untested_str, logger)
        conflict_specs = [_parse_specifier(c, logger) for c in sdk_conflicts_list]
        
        # Validate specifier syntax.
        if sdk_supported_str and supported_spec is None:
            logger.error("Plugin {}: invalid supported SDK spec '{}'; skipping load", pid, sdk_supported_str)
            return False, None, None, None, []
        if sdk_untested_str and untested_spec is None:
            logger.error("Plugin {}: invalid untested SDK spec '{}'; skipping load", pid, sdk_untested_str)
            return False, None, None, None, []
        invalid_conflicts = [c for c, s in zip(sdk_conflicts_list, conflict_specs) if c and s is None]
        if invalid_conflicts:
            logger.error("Plugin {}: invalid conflict SDK spec(s) {}; skipping load", pid, invalid_conflicts)
            return False, None, None, None, []
        
        # Conflict checks.
        if any(spec and _version_matches(spec, host_version_obj) for spec in conflict_specs):
            logger.error(
                "Plugin {} conflicts with host SDK {} (conflict ranges: {}); skipping load",
                pid, SDK_VERSION, sdk_conflicts_list
            )
            return False, None, None, None, []
        
        # Compatibility checks.
        in_supported = _version_matches(supported_spec, host_version_obj)
        in_untested = _version_matches(untested_spec, host_version_obj)
        
        if supported_spec and not (in_supported or in_untested):
            logger.error(
                "Plugin {} requires SDK in {} (or untested {}) but host SDK is {}; skipping load",
                pid, sdk_supported_str, sdk_untested_str, SDK_VERSION
            )
            return False, None, None, None, []
        
        # Warnings.
        if recommended_spec and not _version_matches(recommended_spec, host_version_obj):
            logger.warning("Plugin {}: host SDK {} is outside recommended range {}", pid, SDK_VERSION, sdk_recommended_str)
        if in_untested and not in_supported:
            logger.warning("Plugin {}: host SDK {} is within untested range {}; proceed with caution", pid, SDK_VERSION, sdk_untested_str)
    else:
        # Fall back to string comparisons.
        if sdk_supported_str and sdk_supported_str != SDK_VERSION:
            logger.error("Plugin {} requires sdk_version {} but host SDK is {}; skipping load", pid, sdk_supported_str, SDK_VERSION)
            return False, None, None, None, []
    
    return True, sdk_supported_str, sdk_recommended_str, sdk_untested_str, sdk_conflicts_list


def _parse_single_plugin_config(
    toml_path: Path,
    processed_paths: set,
    logger: Any,
    *,
    apply_user_overlays: bool = True,
    materialize_runtime_config: bool = True,
    allow_conflict_rename: bool = True,
    conflicting: bool = False,
    read_cache: PathResolutionCache | None = None,
) -> Optional[PluginContext]:
    """
    Parse one plugin TOML configuration.
    
    Args:
        toml_path: TOML path.
        processed_paths: Previously processed paths for deduplication.
        logger: Logger.
    
    Returns:
        PluginContext, or None on failure/skip.
    """
    logger.debug("Processing plugin config: {}", toml_path)
    
    try:
        with toml_path.open("rb") as f:
            conf = tomllib.load(f)
    except (tomllib.TOMLDecodeError, OSError) as e:
        logger.error("Failed to parse plugin config {}: {}", toml_path, e)
        return None
    
    pdata = conf.get("plugin") or {}
    pid = pdata.get("id")
    if not pid:
        logger.warning("Plugin config {} has no 'id' field, skipping", toml_path)
        return None
    
    # Apply user overlays.
    #
    # Packaging uses apply_user_overlays=False to read staged plugin.toml itself,
    # excluding author-local runtime settings/active profiles. Shipping private
    # overlays gives recipients entries/schemas inferred from someone else's config,
    # despite matching source fingerprints (codex).
    try:
        if apply_user_overlays and isinstance(conf, dict):
            resolver = resolve_plugin_config_from_path if materialize_runtime_config else read_plugin_config_from_path
            resolved_conf = resolver(
                str(pid),
                config_path=toml_path,
                base_config=conf,
                include_effective_config=True,
                validate_schema=True,
                **({} if materialize_runtime_config else {"read_cache": read_cache}),
            )
            effective = resolved_conf.get("effective_config")
            if isinstance(effective, dict):
                conf = cast(Dict[str, Any], effective)
                # Refresh pdata from post-overlay config so new fields (passive, keywords, etc.) pick up overrides
                pdata = conf.get("plugin") or pdata
            for warning in resolved_conf.get("warnings", []):
                if isinstance(warning, dict):
                    logger.warning(
                        "Plugin config warning [{}] field={} msg={}",
                        warning.get("code"),
                        warning.get("field"),
                        warning.get("message"),
                    )
                elif warning:
                    logger.warning("Plugin config warning: {}", warning)
    except Exception as e:
        logger.warning(
            "Plugin {}: failed to apply user config profile overlay: {}. Using base config only.",
            pid, e,
        )

    plugin_type = pdata.get("type", "plugin")
    if not isinstance(plugin_type, str) or plugin_type not in SUPPORTED_PLUGIN_TYPES:
        logger.error(format_unsupported_plugin_type(plugin_type, plugin_id=pid))
        return None
    
    logger.debug("Plugin ID: {}", pid)
    
    # Check duplicate paths.
    try:
        resolved_path = canonical_read_path(toml_path, cache=read_cache)
        if str(resolved_path) in processed_paths:
            logger.warning(
                "Plugin config file {} has already been processed in this scan, skipping duplicate",
                toml_path
            )
            return None
        processed_paths.add(str(resolved_path))
    except (OSError, RuntimeError) as e:
        logger.debug("Failed to resolve path for duplicate check: {}", e)
    
    # Validate entrypoints.
    entry = pdata.get("entry")
    if not entry or ":" not in entry:
        logger.warning("Plugin {} has invalid entry point '{}', skipping", pid, entry)
        return None
    entry = normalize_plugin_entry_point(
        str(entry),
        config_path=toml_path,
        builtin_plugin_root=BUILTIN_PLUGIN_CONFIG_ROOT,
    )
    
    logger.debug("Plugin {} entry point: {}", pid, entry)
    
    # Parse runtime settings.
    runtime_cfg = conf.get("plugin_runtime")
    enabled_val = True
    # 没写 plugin_runtime.auto_start 时默认关闭，和 PluginRuntimeSchema 一致。
    auto_start_val = False
    activation_val = "always"
    idle_freeze_seconds_val: Optional[int] = None
    runtime_timeout_val: Optional[float] = None
    if isinstance(runtime_cfg, dict):
        enabled_val = parse_bool_config(runtime_cfg.get("enabled"), default=True)
        auto_start_val = parse_bool_config(runtime_cfg.get("auto_start"), default=False)
        raw_activation = runtime_cfg.get("activation")
        if isinstance(raw_activation, str):
            norm_activation = raw_activation.strip().lower()
            if norm_activation in {"always", "on_demand"}:
                activation_val = norm_activation
        raw_idle = runtime_cfg.get("idle_freeze_seconds")
        if isinstance(raw_idle, int) and not isinstance(raw_idle, bool) and 10 <= raw_idle <= 86400:
            idle_freeze_seconds_val = raw_idle
        raw_timeout = runtime_cfg.get("timeout")
        if isinstance(raw_timeout, (int, float)) and not isinstance(raw_timeout, bool):
            t_float = float(raw_timeout)
            if 0 < t_float <= 300.0:
                runtime_timeout_val = t_float

    # Resolve before building previews or checking dependencies: duplicate
    # manifests can have different settings even before a runtime ID is picked.
    preference_key = str(pid)
    if apply_user_overlays and allow_conflict_rename:
        try:
            preference_key = runtime_override_key(str(pid), toml_path, conflicting=conflicting)
        except RuntimeOverrideReadError:
            # Keep the manifest visible, but don't publish a guessed write
            # target that would survive recovery until the next refresh.
            logger.warning("Plugin {} preference source unreadable; using manifest defaults until refresh", pid)
            preference_key = ""
            apply_user_overlays = False
    override = get_runtime_override(preference_key) if apply_user_overlays else None
    if override is not None and override != enabled_val:
        logger.debug(
            "Plugin {} runtime_enabled overridden by user preference: {} -> {}",
            pid,
            enabled_val,
            override,
        )
        enabled_val = override

    auto_start_override = (
        get_runtime_auto_start_override(preference_key) if apply_user_overlays else None
    )
    if auto_start_override is not None and auto_start_override != auto_start_val:
        logger.debug(
            "Plugin {} runtime_auto_start overridden by user preference: {} -> {}",
            pid,
            auto_start_val,
            auto_start_override,
        )
        auto_start_val = auto_start_override

    if not enabled_val:
        logger.debug(
            "Plugin {} is disabled by plugin_runtime.enabled=false; will register for visibility only (no runtime load)",
            pid,
        )
    if not auto_start_val:
        logger.debug(
            "Plugin {} has plugin_runtime.auto_start=false; treating as manual-start-only (will register metadata but skip auto process start)",
            pid,
        )
    
    # SDK compatibility checks.
    sdk_config = pdata.get("sdk")
    is_compatible, sdk_supported_str, sdk_recommended_str, sdk_untested_str, sdk_conflicts_list = \
        _check_sdk_compatibility(pid, sdk_config, logger)
    
    if not is_compatible:
        return None
    
    # Parse inter-plugin dependencies.
    dependencies = _parse_plugin_dependencies(conf, logger, pid)
    # Parse third-party Python runtime dependencies.
    python_requirements = _collect_plugin_python_requirements(conf, toml_path, logger, pid)
    python_requirement_paths = _collect_plugin_python_requirement_paths(toml_path, plugin_id=pid)
    
    return PluginContext(
        pid=pid,
        toml_path=toml_path,
        conf=conf,
        pdata=pdata,
        entry=entry,
        dependencies=dependencies,
        sdk_supported_str=sdk_supported_str,
        sdk_recommended_str=sdk_recommended_str,
        sdk_untested_str=sdk_untested_str,
        sdk_conflicts_list=sdk_conflicts_list,
        enabled=enabled_val,
        auto_start=auto_start_val,
        activation=activation_val,
        idle_freeze_seconds=idle_freeze_seconds_val,
        runtime_timeout=runtime_timeout_val,
        python_requirements=python_requirements,
        python_requirement_paths=python_requirement_paths,
        runtime_override_key=preference_key,
    )


def _collect_plugin_contexts(
    plugin_config_root: Path,
    logger: Any,
) -> tuple[List[PluginContext], Dict[str, PluginContext]]:
    """
    Phase 1: collect and parse all plugin configurations.
    
    Args:
        plugin_config_root: Plugin configuration root.
        logger: Logger.
    
    Returns:
        (plugin_contexts, pid_to_context)
    """
    found_toml_files = list(plugin_config_root.glob("*/plugin.toml"))
    logger.info("Found {} plugin.toml files in {}", len(found_toml_files), plugin_config_root)
    logger.debug("plugin.toml files in {}: {}", plugin_config_root, [str(p) for p in found_toml_files])
    
    plugin_contexts: List[PluginContext] = []
    processed_paths: set = set()
    pid_to_context: Dict[str, PluginContext] = {}
    
    for toml_path in found_toml_files:
        try:
            ctx = _parse_single_plugin_config(toml_path, processed_paths, logger)
            if ctx is not None:
                if ctx.pid in pid_to_context:
                    logger.error(
                        "Duplicate plugin id '{}' found in '{}' and '{}'; skipping later config",
                        ctx.pid,
                        pid_to_context[ctx.pid].toml_path,
                        toml_path,
                    )
                    continue
                plugin_contexts.append(ctx)
                pid_to_context[ctx.pid] = ctx
        except Exception:
            logger.exception("Unexpected error processing config {}", toml_path)
            continue
    
    return plugin_contexts, pid_to_context


def _collect_plugin_contexts_from_roots(
    plugin_config_roots: Iterable[Path],
    logger: Any,
) -> tuple[List[PluginContext], Dict[str, PluginContext]]:
    """Collect configurations from multiple roots, deduplicating in one namespace."""
    plugin_contexts: List[PluginContext] = []
    pid_to_context: Dict[str, PluginContext] = {}
    processed_paths: set[Path] = set()

    for plugin_config_root in plugin_config_roots:
        try:
            root = plugin_config_root.resolve()
        except Exception:
            root = plugin_config_root

        if not root.exists():
            logger.info("No plugin config directory {}, skipping", root)
            continue

        found_toml_files = list(root.glob("*/plugin.toml"))
        logger.info("Found {} plugin.toml files in {}", len(found_toml_files), root)
        logger.debug("plugin.toml files in {}: {}", root, [str(p) for p in found_toml_files])

        for toml_path in found_toml_files:
            try:
                ctx = _parse_single_plugin_config(toml_path, processed_paths, logger)
                if ctx is None:
                    continue
                if ctx.pid in pid_to_context:
                    logger.error(
                        "Duplicate plugin id '{}' found in '{}' and '{}'; skipping later config",
                        ctx.pid,
                        pid_to_context[ctx.pid].toml_path,
                        toml_path,
                    )
                    continue
                plugin_contexts.append(ctx)
                pid_to_context[ctx.pid] = ctx
            except Exception:
                logger.exception("Unexpected error processing config {}", toml_path)
                continue

    return plugin_contexts, pid_to_context


def _prepare_plugin_import_roots(plugin_config_roots: Iterable[Path], logger: Any) -> None:
    """Compatibility hook that intentionally avoids shared plugin roots.

    User plugins are loaded from their selected ``plugin.toml`` directory by
    :func:`plugin.core.host._import_plugin_module`.  Adding a shared root here
    would also expose every unselected sibling as a top-level Python module.
    """

    del plugin_config_roots, logger


def _shutdown_host_safely(host: Any, logger: Any, plugin_id: str) -> None:
    """
    Safely close plugin hosts.
    
    Args:
        host: Plugin host.
        logger: Logger.
        plugin_id: ID for logging.
    """
    import asyncio
    
    try:
        if hasattr(host, "shutdown_sync"):
            host.shutdown_sync(timeout=1.0)
        elif hasattr(host, "shutdown"):
            if asyncio.iscoroutinefunction(host.shutdown):
                try:
                    loop = asyncio.get_running_loop()
                    task = loop.create_task(host.shutdown(timeout=1.0))
                    _pending_async_shutdown_tasks.add(task)
                    
                    def _on_done(t: asyncio.Task) -> None:
                        _pending_async_shutdown_tasks.discard(t)
                        try:
                            _ = t.exception()
                        except asyncio.CancelledError:
                            pass
                        except Exception:
                            pass
                    
                    task.add_done_callback(_on_done)
                    logger.debug("Plugin {} scheduled async shutdown", plugin_id)
                except RuntimeError:
                    asyncio.run(host.shutdown(timeout=1.0))
            else:
                host.shutdown(timeout=1.0)
        elif hasattr(host, "process") and getattr(host, "process", None):
            host.process.terminate()
            host.process.join(timeout=1.0)
    except Exception as e:
        logger.debug("Error shutting down plugin {}: {}", plugin_id, e)


def _migrate_plugin_id(
    old_pid: str,
    new_pid: str,
    host: Any,
    logger: Any,
) -> None:
    """
    Migrate plugin IDs across all associated maps.
    
    Args:
        old_pid: Original ID.
        new_pid: New ID.
        host: Plugin host.
        logger: Logger.
    """
    logger.warning(
        "Plugin ID changed during registration from '{}' to '{}', updating plugin_hosts",
        old_pid, new_pid
    )
    
    # Update plugin_hosts.
    notify_after_lock = False
    with state.acquire_plugin_hosts_write_lock():
        if old_pid in state.plugin_hosts:
            existing_host = state.plugin_hosts.pop(old_pid)
            state.plugin_hosts[new_pid] = existing_host
            notify_after_lock = True
            if hasattr(existing_host, 'plugin_id'):
                existing_host.plugin_id = new_pid
            logger.info("Plugin host moved from '{}' to '{}' in plugin_hosts", old_pid, new_pid)
        else:
            # old_pid not in plugin_hosts; register the passed-in host under new_pid
            if host is not None:
                state.plugin_hosts[new_pid] = host
                notify_after_lock = True
                if hasattr(host, 'plugin_id'):
                    host.plugin_id = new_pid
                logger.warning("Plugin host for '{}' not found during migration; registered passed-in host under '{}'", old_pid, new_pid)
            else:
                logger.warning("Plugin host for '{}' not found during migration and passed-in host is None; skipping host registration for '{}'", old_pid, new_pid)
    if notify_after_lock:
        notify_plugin_status_available()
    
    # Migrate downlink sender
    with state._plugin_downlink_senders_lock:
        sender = state._plugin_downlink_senders.pop(old_pid, None)
        if sender is not None:
            state._plugin_downlink_senders[new_pid] = sender

    # Migrate event handlers.
    with state.acquire_event_handlers_write_lock():
        handlers_to_migrate = [
            k for k in list(state.event_handlers.keys())
            if k.startswith(f"{old_pid}.") or k.startswith(f"{old_pid}:")
        ]
        for old_key in handlers_to_migrate:
            if old_key.startswith(f"{old_pid}."):
                new_key = old_key.replace(f"{old_pid}.", f"{new_pid}.", 1)
            else:
                new_key = old_key.replace(f"{old_pid}:", f"{new_pid}:", 1)
            state.event_handlers[new_key] = state.event_handlers.pop(old_key)
    
    # Migrate plugin_entry_method_map.
    for (p, eid), method in list(plugin_entry_method_map.items()):
        if p == old_pid:
            plugin_entry_method_map[(new_pid, eid)] = method
            del plugin_entry_method_map[(p, eid)]


def _load_disabled_plugin(
    ctx: PluginContext,
    logger: Any,
) -> None:
    """
    Load disabled plugins as metadata only, without starting processes.
    
    Args:
        ctx: Plugin context.
        logger: Logger.
    """
    entries_preview = _extract_entries_preview(
        ctx.pid,
        cls=type("DisabledPluginStub", (), {}),
        conf=ctx.conf,
        pdata=ctx.pdata,
    )
    
    plugin_meta = _build_plugin_meta(
        ctx.pid, ctx.pdata,
        sdk_supported_str=ctx.sdk_supported_str,
        sdk_recommended_str=ctx.sdk_recommended_str,
        sdk_untested_str=ctx.sdk_untested_str,
        sdk_conflicts_list=ctx.sdk_conflicts_list,
        dependencies=ctx.dependencies,
        plugin_ui=_extract_plugin_ui_config(ctx.conf, plugin_id=ctx.pid, logger=logger),
        service_config=_extract_plugin_service_config(ctx.conf, ctx.pdata),
    )
    
    resolved_id = register_plugin(
        plugin_meta,
        logger,
        config_path=ctx.toml_path,
        entry_point=ctx.entry,
    )
    
    if resolved_id is not None:
        with state.acquire_plugins_write_lock():
            meta = state.plugins.get(resolved_id)
            if isinstance(meta, dict):
                meta["runtime_override_key"] = ctx.runtime_override_key
                meta["runtime_enabled"] = False
                meta["runtime_auto_start"] = False
                meta["entries_preview"] = entries_preview
                state.plugins[resolved_id] = meta


def _register_failed_plugin(
    ctx: PluginContext,
    logger: Any,
    *,
    plugin_id: Optional[str],
    entries_preview: Optional[List[Dict[str, Any]]] = None,
    error_type: str,
    error_message: str,
    error_phase: str,
) -> None:
    """
    Register failed-plugin metadata as visible but nonrunnable.

    Args:
        ctx: Plugin context.
        logger: Logger.
        plugin_id: Registration ID, possibly different from ctx.pid after conflict renaming.
        entries_preview: Extracted entry previews, falling back to FailedPluginStub if absent.
        error_type: Error type.
        error_message: Error message.
        error_phase: Failure phase, e.g. dependency_check/import/start_process.
    """
    pid = plugin_id or ctx.pid
    existing_meta: Optional[Dict[str, Any]] = None
    with state.acquire_plugins_read_lock():
        raw_meta = state.plugins.get(pid)
        if isinstance(raw_meta, dict):
            existing_meta = dict(raw_meta)

    same_config_registered = False
    if existing_meta is not None:
        existing_config_path = existing_meta.get("config_path")
        if isinstance(existing_config_path, str) and existing_config_path:
            try:
                same_config_registered = Path(existing_config_path).resolve() == ctx.toml_path.resolve()
            except (OSError, RuntimeError):
                same_config_registered = existing_config_path == str(ctx.toml_path)

    if same_config_registered:
        with state.acquire_plugin_hosts_read_lock():
            existing_host = state.plugin_hosts.get(pid)
        if existing_host is not None and hasattr(existing_host, "is_alive") and existing_host.is_alive():
            logger.info(
                "Plugin {} from {} is already registered and running, skipping duplicate failed registration",
                pid, ctx.toml_path,
            )
            return

    provided_entries_preview = entries_preview
    if provided_entries_preview is None:
        provided_entries_preview = _extract_entries_preview(
            pid,
            cls=type("FailedPluginStub", (), {}),
            conf=ctx.conf,
            pdata=ctx.pdata,
        )

    plugin_meta = _build_plugin_meta(
        pid, ctx.pdata,
        sdk_supported_str=ctx.sdk_supported_str,
        sdk_recommended_str=ctx.sdk_recommended_str,
        sdk_untested_str=ctx.sdk_untested_str,
        sdk_conflicts_list=ctx.sdk_conflicts_list,
        dependencies=ctx.dependencies,
        plugin_ui=_extract_plugin_ui_config(ctx.conf, plugin_id=pid, logger=logger),
        service_config=_extract_plugin_service_config(ctx.conf, ctx.pdata),
    )

    resolved_id = register_plugin(
        plugin_meta,
        logger,
        config_path=ctx.toml_path,
        entry_point=ctx.entry,
    )
    if resolved_id is None:
        return

    with state.acquire_plugins_write_lock():
        meta = state.plugins.get(resolved_id)
        if isinstance(meta, dict):
            meta["runtime_override_key"] = ctx.runtime_override_key
            meta["runtime_enabled"] = bool(ctx.enabled)
            meta["runtime_auto_start"] = bool(ctx.auto_start)
            meta["runtime_load_state"] = "failed"
            meta["runtime_load_error_type"] = str(error_type or "LoadFailed")
            meta["runtime_load_error_message"] = str(error_message or "Unknown load error")
            meta["runtime_load_error_phase"] = str(error_phase or "unknown")
            meta["runtime_load_error_time"] = datetime.now(timezone.utc).isoformat()
            meta["entries_preview"] = provided_entries_preview
            state.plugins[resolved_id] = meta
    state.invalidate_snapshot_cache("plugins")

    logger.warning(
        "Plugin {} registered as load_failed (phase={}, error_type={}): {}",
        resolved_id,
        error_phase,
        error_type,
        error_message,
    )


def _load_adapter_plugin(
    ctx: PluginContext,
    logger: Any,
    process_host_factory: Callable[..., Any],
    plugin_id: Optional[str] = None,
) -> Optional[Any]:
    """
    Load adapter plugins.
    
    Adapters are specialized plugins that:
    1. Gateway external protocols into NEKO plugins.
    2. Route and directly handle external requests.
    3. Bridge different protocols.
    
    Run independently with higher startup priority.
    
    Args:
        ctx: Plugin context.
        logger: Logger.
        process_host_factory: Process-host factory.
    
    Returns:
        Created host, or None on failure.
    """
    pid = plugin_id or ctx.pid
    conf = ctx.conf
    pdata = ctx.pdata
    toml_path = ctx.toml_path
    entry = ctx.entry
    
    # Parse adapter configuration.
    adapter_conf = ctx.conf.get("adapter", {})
    adapter_mode = adapter_conf.get("mode", "hybrid")
    entries_preview: List[Dict[str, Any]] = []
    scanned_metadata_registered = False
    scanned_class_name: Optional[str] = None
    module_path: Optional[str] = None
    class_name: Optional[str] = None
    
    logger.info(
        "Loading adapter '{}' (mode={})",
        pid, adapter_mode,
    )

    def _rollback_scanned_metadata() -> None:
        nonlocal scanned_metadata_registered
        if not scanned_metadata_registered:
            return
        logger.debug(
            "Adapter {}: removing scanned static metadata for entry='{}' class='{}'",
            pid,
            entry,
            scanned_class_name or class_name or "unknown",
        )
        _remove_scanned_metadata(pid)
        scanned_metadata_registered = False

    try:
        module_path, class_name = entry.split(":", 1)
        mod = _import_plugin_entry_module(module_path, toml_path, logger)
        cls = getattr(mod, class_name)
        if isinstance(cls, type):
            entries_preview = _extract_entries_preview(pid, cls, conf, pdata, manifest_path=toml_path)
            scan_static_metadata(pid, cls, conf, pdata, manifest_path=toml_path)
            scanned_metadata_registered = True
            scanned_class_name = cls.__name__
    except Exception:
        logger.debug("Adapter {}: failed to extract entries preview", pid, exc_info=True)
    
    # Build plugin metadata.
    plugin_meta = _build_plugin_meta(
        pid, pdata,
        sdk_supported_str=ctx.sdk_supported_str,
        sdk_recommended_str=ctx.sdk_recommended_str,
        sdk_untested_str=ctx.sdk_untested_str,
        sdk_conflicts_list=ctx.sdk_conflicts_list,
        dependencies=ctx.dependencies,
        plugin_ui=_extract_plugin_ui_config(ctx.conf, plugin_id=pid, logger=logger),
        service_config=_extract_plugin_service_config(ctx.conf, ctx.pdata),
    )
    
    # Create process hosts.
    host = None
    try:
        logger.debug("Adapter {}: creating process host...", pid)
        host = process_host_factory(pid, entry, toml_path)
        set_service_config = getattr(host, "set_service_config", None)
        if callable(set_service_config):
            svc_cfg = _extract_plugin_service_config(ctx.conf, ctx.pdata)
            set_service_config(
                enabled=bool(svc_cfg and svc_cfg.get("enabled")),
                websocket=bool(svc_cfg and svc_cfg.get("websocket")),
            )
        logger.info(
            "Adapter {}: process host created successfully (pid: {}, alive: {})",
            pid,
            getattr(host.process, 'pid', 'N/A') if hasattr(host, 'process') and host.process else 'N/A',
            host.process.is_alive() if hasattr(host, 'process') and host.process else False
        )
        
        # Register in plugin_hosts.
        with state.acquire_plugin_hosts_write_lock():
            state.plugin_hosts[pid] = host
        state.invalidate_snapshot_cache("hosts")
        notify_plugin_status_available()
        
    except (OSError, RuntimeError) as e:
        logger.error("Failed to start adapter process for {}: {}", pid, e, exc_info=True)
        _rollback_scanned_metadata()
        _register_failed_plugin(
            ctx,
            logger,
            plugin_id=pid,
            entries_preview=entries_preview,
            error_type=type(e).__name__,
            error_message=str(e),
            error_phase="start_process",
        )
        return None
    except Exception:
        logger.exception("Unexpected error starting adapter process for {}", pid)
        _rollback_scanned_metadata()
        _register_failed_plugin(
            ctx,
            logger,
            plugin_id=pid,
            entries_preview=entries_preview,
            error_type="UnexpectedStartProcessError",
            error_message=f"Unexpected error starting adapter process for {pid}",
            error_phase="start_process",
        )
        return None
    
    # Register plugin metadata.
    resolved_id = register_plugin(
        plugin_meta,
        logger,
        config_path=toml_path,
        entry_point=entry,
    )
    
    if resolved_id is None:
        # Duplicate load: close host.
        if host is not None:
            _shutdown_host_safely(host, logger, pid)
            with state.acquire_plugin_hosts_write_lock():
                state.plugin_hosts.pop(pid, None)
            state.invalidate_snapshot_cache("hosts")
        _remove_scanned_metadata(pid)
        return None
    
    # Update runtime state.
    with state.acquire_plugins_write_lock():
        meta = state.plugins.get(resolved_id)
        if isinstance(meta, dict):
            meta["runtime_override_key"] = ctx.runtime_override_key
            meta["runtime_enabled"] = ctx.enabled
            meta["runtime_auto_start"] = ctx.auto_start
            # type is authoritative; plugin_type is a compatibility mirror only.
            meta["type"] = "adapter"
            meta["plugin_type"] = meta["type"]
            meta["entries_preview"] = entries_preview
            meta["adapter_mode"] = adapter_mode
            state.plugins[resolved_id] = meta
    state.invalidate_snapshot_cache("plugins")

    if resolved_id != pid:
        _migrate_plugin_id(pid, resolved_id, host, logger)
    
    logger.info("Adapter '{}' loaded successfully", resolved_id)
    return host


def _check_plugin_already_loaded(
    pid: str,
    toml_path: Path,
    logger: Any,
) -> bool:
    """
    Check whether a plugin is already loaded.
    
    Args:
        pid: Plugin ID.
        toml_path: Configuration path.
        logger: Logger.
    
    Returns:
        True if loaded and should be skipped.
    """
    with state.acquire_plugin_hosts_read_lock():
        if pid in state.plugin_hosts:
            existing_host = state.plugin_hosts[pid]
            existing_config_path = getattr(existing_host, 'config_path', None)
            if existing_config_path:
                try:
                    existing_resolved = Path(existing_config_path).resolve()
                    current_resolved = toml_path.resolve()
                    if existing_resolved == current_resolved:
                        logger.warning(
                            "Plugin {} from {} is already loaded (same config path), skipping duplicate load",
                            pid, toml_path
                        )
                        return True
                except (OSError, RuntimeError):
                    if str(existing_config_path) == str(toml_path):
                        logger.warning(
                            "Plugin {} from {} is already loaded (same config path), skipping duplicate load",
                            pid, toml_path
                        )
                        return True
    return False


def _check_plugin_already_registered(
    pid: str,
    toml_path: Path,
    logger: Any,
) -> bool:
    """
    Check whether a plugin is registered but stopped.
    
    Args:
        pid: Plugin ID.
        toml_path: Configuration path.
        logger: Logger.
    
    Returns:
        True if registered and should be skipped.
    """
    with state.acquire_plugins_read_lock():
        plugin_already_registered = pid in state.plugins
    
    if plugin_already_registered:
        with state.acquire_plugin_hosts_read_lock():
            if pid in state.plugin_hosts:
                existing_host = state.plugin_hosts[pid]
                if hasattr(existing_host, 'is_alive') and existing_host.is_alive():
                    logger.info(
                        "Plugin {} from {} is already registered and running, skipping duplicate load",
                        pid, toml_path
                    )
                    return True
                else:
                    logger.info(
                        "Plugin {} from {} is already registered but not running, skipping duplicate load",
                        pid, toml_path
                    )
                    return True
            else:
                logger.warning(
                    "Plugin {} from {} is already registered in state.plugins but has no host in plugin_hosts. "
                    "This indicates the plugin was registered but the host creation was skipped or failed. "
                    "Please start the plugin manually via POST /plugin/{}/start",
                    pid, toml_path, pid
                )
                return True
    return False


def load_plugins_from_roots(
    plugin_config_roots: Iterable[Path],
    logger: Any,
    process_host_factory: Callable[..., Any],
) -> None:
    """
    Scan configurations, start child processes, and statically scan registration metadata.
    process_host_factory receives plugin_id/entry_point/config_path and returns hosts.
    
    Three loading stages:
    1. Collect: scan TOML and parse configuration/dependencies.
    2. Sort: topological ordering loads dependencies first.
    3. Load: perform actual loading sequentially.
    """
    logger = _wrap_logger(logger)
    roots: list[Path] = []
    for plugin_config_root in plugin_config_roots:
        try:
            root = plugin_config_root.resolve()
        except Exception:
            root = plugin_config_root
        if root not in roots:
            roots.append(root)

    if not roots:
        logger.info("No plugin config roots provided, skipping")
        return

    logger.info("Loading plugins from roots: {}", [str(root) for root in roots])

    # plugin.toml uses canonical plugin.plugins.xxx entrypoints; installed user plugins
    # normalize them to top-level plugins.xxx import namespaces.
    _prepare_plugin_import_roots(roots, logger)
    logger.info("Current working directory: {}", os.getcwd())
    logger.info("Python path (first 3): {}", sys.path[:3])
    
    # === Phase 1: Collect and Parse ===
    plugin_contexts, pid_to_context = _collect_plugin_contexts_from_roots(roots, logger)
    
    if not plugin_contexts:
        logger.info("No valid plugins found to load")
        return
    
    # === Phase 2: Topological Sort ===
    final_order = _topological_sort_plugins(plugin_contexts, pid_to_context, logger)
    
    # === Phase 3: Load ===
    # Load each plugin.
    for pid in final_order:
        ctx = pid_to_context.get(pid)
        if not ctx:
            continue
            
        toml_path = ctx.toml_path
        conf = ctx.conf
        pdata = ctx.pdata
        entry = ctx.entry
        dependencies = ctx.dependencies
        sdk_supported_str = ctx.sdk_supported_str
        sdk_recommended_str = ctx.sdk_recommended_str
        sdk_untested_str = ctx.sdk_untested_str
        sdk_conflicts_list = ctx.sdk_conflicts_list
        enabled_val = ctx.enabled
        auto_start_val = ctx.auto_start
        
        logger.info("Loading plugin: {}", pid)

        # disabled plugins: visibility only
        if not enabled_val:
            _load_disabled_plugin(ctx, logger)
            continue
        # Dispatch loading by plugin type.
        plugin_type = pdata.get("type", "plugin")
        
        # Dependency checks, configurable off.
        dependency_check_failed = False
        dependency_check_error: Optional[str] = None
        if PLUGIN_ENABLE_DEPENDENCY_CHECK and dependencies:
            logger.debug("Plugin {}: checking {} dependency(ies)...", pid, len(dependencies))
            for dep in dependencies:
                # Check simplified/full dependency declarations.
                satisfied, error_msg = _check_plugin_dependency(dep, logger, pid)
                if not satisfied:
                    logger.error(
                        "Plugin {}: dependency check failed: {}; skipping load",
                        pid, error_msg
                    )
                    dependency_check_failed = True
                    dependency_check_error = str(error_msg) if error_msg else "dependency check failed"
                    break
                logger.debug("Plugin {}: dependency '{}' check passed", pid, getattr(dep, 'id', getattr(dep, 'entry', getattr(dep, 'custom_event', 'unknown'))))
            if not dependency_check_failed:
                logger.debug("Plugin {}: all dependencies satisfied", pid)
        elif not PLUGIN_ENABLE_DEPENDENCY_CHECK and dependencies:
            logger.warning(
                "Plugin {}: has {} dependency(ies), but dependency check is disabled. "
                "Loading plugin without dependency validation.",
                pid, len(dependencies)
            )
        else:
            logger.debug("Plugin {}: no dependencies to check", pid)
        
        if dependency_check_failed:
            logger.debug("Plugin {}: skipping due to failed dependency check", pid)
            _register_failed_plugin(
                ctx,
                logger,
                plugin_id=pid,
                error_type="DependencyCheckFailed",
                error_message=dependency_check_error or "Plugin dependency check failed",
                error_phase="dependency_check",
            )
            continue

        unsatisfied_python_requirements = _find_missing_python_requirements(
            ctx.python_requirements,
            search_paths=ctx.python_requirement_paths,
        )
        if (unsatisfied_python_requirements and missing_dependencies_error_type(toml_path.parent) == (
            PYTHON_DEPENDENCIES_PENDING
        )) or (
            not unsatisfied_python_requirements
            and lock_dependencies_stale(toml_path.parent, plugin_id=pid)
        ):
            logger.info(
                "Plugin {}: Python dependencies not installed yet; they install from its uv.lock on first start: {}",
                pid,
                unsatisfied_python_requirements,
            )
            _register_failed_plugin(
                ctx,
                logger,
                plugin_id=pid,
                error_type=PYTHON_DEPENDENCIES_PENDING,
                error_message=(
                    f"Python dependencies not installed yet: {unsatisfied_python_requirements}"
                    if unsatisfied_python_requirements
                    else "Python dependencies need installing again: vendor/ was made for another uv.lock or Python"
                ),
                error_phase="python_requirements",
            )
            continue
        if unsatisfied_python_requirements:
            logger.error(
                "Plugin {}: unsatisfied Python dependencies: {}. "
                "Please install them into this plugin's vendor/ directory "
                "(declared in pyproject.toml [project].dependencies or legacy requirements.txt).",
                pid,
                unsatisfied_python_requirements,
            )
            _register_failed_plugin(
                ctx,
                logger,
                plugin_id=pid,
                error_type="MissingPythonDependencies",
                error_message=f"Unsatisfied Python dependencies: {unsatisfied_python_requirements}",
                error_phase="python_requirements",
            )
            continue

        # Check whether already loaded.
        if _check_plugin_already_loaded(pid, toml_path, logger):
            continue
        
        # Detect/resolve plugin ID conflicts.
        plugin_data_for_hash = {
            "id": pid,
            "name": pdata.get("name", pid),
            "version": pdata.get("version", "0.1.0"),
            "entry": entry or "",
        }
        original_pid = pid
        resolved_pid = _resolve_plugin_id_conflict(
            pid, logger,
            config_path=toml_path,
            entry_point=entry,
            plugin_data=plugin_data_for_hash,
            purpose="load",
            enable_rename=bool(PLUGIN_ENABLE_ID_CONFLICT_CHECK),
        )

        if resolved_pid is None:
            logger.info("Plugin {} from {} is already loaded (duplicate detected), skipping", original_pid, toml_path)
            continue

        pid = resolved_pid
        if pid != original_pid:
            logger.warning("Plugin {} from {}: ID changed from '{}' to '{}' due to conflict", original_pid, toml_path, original_pid, pid)

        # Check prior registration.
        if _check_plugin_already_registered(pid, toml_path, logger):
            continue

        _ensure_python_requirement_paths(ctx.python_requirement_paths, logger, pid)

        # Adapter-specific startup follows shared dependency/duplicate checks.
        if plugin_type == "adapter":
            _load_adapter_plugin(ctx, logger, process_host_factory, plugin_id=pid)
            continue

        module_path, class_name = entry.split(":", 1)
        logger.debug("Plugin {}: importing {}:{}", pid, module_path, class_name)
        try:
            mod = _import_plugin_entry_module(module_path, toml_path, logger)
            cls: Type[Any] = getattr(mod, class_name)
        except (ImportError, ModuleNotFoundError) as e:
            logger.error("Failed to import module '{}' for plugin {}: {}", module_path, pid, e, exc_info=True)
            _register_failed_plugin(
                ctx,
                logger,
                plugin_id=pid,
                error_type=type(e).__name__,
                error_message=str(e),
                error_phase="import_module",
            )
            continue
        except AttributeError as e:
            logger.error("Class '{}' not found in module '{}' for plugin {}: {}", class_name, module_path, pid, e, exc_info=True)
            _register_failed_plugin(
                ctx,
                logger,
                plugin_id=pid,
                error_type="AttributeError",
                error_message=f"Class '{class_name}' not found in module '{module_path}'",
                error_phase="import_class",
            )
            continue
        except Exception:
            logger.exception("Unexpected error importing plugin class {} for plugin {}", entry, pid)
            _register_failed_plugin(
                ctx,
                logger,
                plugin_id=pid,
                error_type="UnexpectedImportError",
                error_message=f"Unexpected error importing plugin class {entry}",
                error_phase="import_module",
            )
            continue

        host = None
        if enabled_val and auto_start_val:
            try:
                logger.debug("Plugin {}: creating process host...", pid)
                host = process_host_factory(pid, entry, toml_path)
                set_service_config = getattr(host, "set_service_config", None)
                if callable(set_service_config):
                    svc_cfg = _extract_plugin_service_config(ctx.conf, ctx.pdata)
                    set_service_config(
                        enabled=bool(svc_cfg and svc_cfg.get("enabled")),
                        websocket=bool(svc_cfg and svc_cfg.get("websocket")),
                    )
                logger.info(
                    "Plugin {}: process host created successfully (pid: {}, alive: {})",
                    pid,
                    getattr(host.process, 'pid', 'N/A') if hasattr(host, 'process') and host.process else 'N/A',
                    host.process.is_alive() if hasattr(host, 'process') and host.process else False
                )
                
                # If IDs rename, update host.plugin_id where supported.
                if pid != original_pid and hasattr(host, 'plugin_id'):
                    host.plugin_id = pid
                    logger.debug("Updated host plugin_id to '{}'", pid)
                
                skip_register = False
                notify_after_lock = False
                with state.acquire_plugin_hosts_write_lock():
                    # Check existing entries to prevent duplicate registration.
                    if pid in state.plugin_hosts:
                        existing_host = state.plugin_hosts[pid]
                        existing_config = getattr(existing_host, 'config_path', None)
                        if existing_config:
                            try:
                                if Path(existing_config).resolve() == toml_path.resolve():
                                    logger.warning(
                                        "Plugin {} from {} is already registered in plugin_hosts, skipping duplicate registration",
                                        pid, toml_path
                                    )
                                    skip_register = True
                            except (OSError, RuntimeError):
                                pass

                    if not skip_register:
                        # Register hosts.
                        state.plugin_hosts[pid] = host
                        notify_after_lock = True
                        # Immediately verify registration succeeded.
                        registered_keys = list(state.plugin_hosts.keys())
                        logger.info(
                            "Plugin {}: registered in plugin_hosts. Current plugin_hosts keys: {}",
                            pid, registered_keys
                        )
                        # Check host presence under the same lock, preventing intervening removal.
                        if pid not in state.plugin_hosts:
                            logger.error(
                                "Plugin {} host was removed from plugin_hosts immediately after registration! "
                                "This should not happen. Current plugin_hosts keys: {}. "
                                "Re-registering host to continue...",
                                pid, list(state.plugin_hosts.keys())
                            )
                            # Reregister hosts possibly cleared accidentally.
                            state.plugin_hosts[pid] = host
                            notify_after_lock = True
                            logger.debug("Plugin {}: re-registered in plugin_hosts", pid)

                if notify_after_lock:
                    notify_plugin_status_available()
                if skip_register:
                    _shutdown_host_safely(host, logger, pid)
                    continue
            except (OSError, RuntimeError) as e:
                logger.error("Failed to start process for plugin {}: {}", pid, e, exc_info=True)
                _register_failed_plugin(
                    ctx,
                    logger,
                    plugin_id=pid,
                    error_type=type(e).__name__,
                    error_message=str(e),
                    error_phase="start_process",
                )
                continue
            except Exception:
                logger.exception("Unexpected error starting process for plugin {}", pid)
                _register_failed_plugin(
                    ctx,
                    logger,
                    plugin_id=pid,
                    error_type="UnexpectedStartProcessError",
                    error_message=f"Unexpected error starting process for plugin {pid}",
                    error_phase="start_process",
                )
                continue

        scan_static_metadata(pid, cls, conf, pdata, manifest_path=toml_path)

        plugin_meta = _build_plugin_meta(
            pid, pdata,
            sdk_supported_str=sdk_supported_str,
            sdk_recommended_str=sdk_recommended_str,
            sdk_untested_str=sdk_untested_str,
            sdk_conflicts_list=sdk_conflicts_list,
            dependencies=dependencies,
            input_schema=getattr(cls, "input_schema", {}) or {"type": "object", "properties": {}},
            plugin_ui=_extract_plugin_ui_config(conf, plugin_id=pid, logger=logger),
            service_config=_extract_plugin_service_config(conf, pdata),
        )
        
        # Verify plugin_hosts still contains the host before register_plugin.
        # Manual-start-only auto_start=false plugins may have host=None; require no plugin_hosts entry then.
        host_still_exists = False
        if host is not None:
            with state.acquire_plugin_hosts_read_lock():
                host_still_exists = pid in state.plugin_hosts
                if not host_still_exists:
                    logger.error(
                        "Plugin {} host was removed from plugin_hosts before register_plugin call! "
                        "This should not happen. Current plugin_hosts keys: {}",
                        pid, list(state.plugin_hosts.keys())
                    )
        
        resolved_id = register_plugin(
            plugin_meta,
            logger,
            config_path=toml_path,
            entry_point=entry
        )

        # Mark runtime flags for dependency/conflict filtering.
        if resolved_id is not None:
            with state.acquire_plugins_write_lock():
                meta = state.plugins.get(resolved_id)
                if isinstance(meta, dict):
                    meta["runtime_override_key"] = ctx.runtime_override_key
                    meta["runtime_enabled"] = True
                    meta["runtime_auto_start"] = bool(auto_start_val)
                    state.plugins[resolved_id] = meta
        
        logger.debug(
            "Plugin {}: register_plugin returned resolved_id={}, original pid={}",
            pid, resolved_id, pid
        )
        
        # Verify hosts remain after register_plugin.
        if host is not None:
            with state.acquire_plugin_hosts_read_lock():
                host_after_register = pid in state.plugin_hosts
                all_keys_after = list(state.plugin_hosts.keys())
                if host_still_exists and not host_after_register:
                    logger.error(
                        "Plugin {} host was removed from plugin_hosts during register_plugin call! "
                        "resolved_id={}, host_still_exists={}, host_after_register={}, "
                        "Current plugin_hosts keys: {}",
                        pid, resolved_id, host_still_exists, host_after_register, all_keys_after
                    )
                elif host_still_exists and host_after_register:
                    logger.debug(
                        "Plugin {} host still exists in plugin_hosts after register_plugin (resolved_id={})",
                        pid, resolved_id
                    )
        
        # register_plugin returning None denotes duplicate loads.
        if resolved_id is None:
            logger.warning("Plugin {} from {} detected as duplicate in register_plugin, removing from plugin_hosts", pid, toml_path)
            existing_host = None
            with state.acquire_plugin_hosts_write_lock():
                if pid in state.plugin_hosts:
                    existing_host = state.plugin_hosts.pop(pid)
            if existing_host is not None:
                _shutdown_host_safely(existing_host, logger, pid)
            _remove_scanned_metadata(pid)
            logger.debug("Plugin {} removed from plugin_hosts due to duplicate detection", pid)
            continue
        
        # Further ID renaming migrates all associated maps.
        if resolved_id != pid:
            _migrate_plugin_id(pid, resolved_id, host, logger)
            pid = resolved_id

        logger.info("Loaded plugin {} (Process: {})", pid, getattr(host, "process", None))
        try:
            from plugin.server.messaging.lifecycle_events import emit_lifecycle_event
            from plugin.server.infrastructure.utils import now_iso

            emit_lifecycle_event({"type": "plugin_loaded", "plugin_id": pid, "time": now_iso()})
        except Exception:
            logger.debug("Failed to enqueue lifecycle event for plugin {}", pid, exc_info=True)


def load_plugins_from_toml(
    plugin_config_root: Path,
    logger: Any,
    process_host_factory: Callable[..., Any],
) -> None:
    """Legacy entry: load from one plugin root."""
    load_plugins_from_roots((plugin_config_root,), logger, process_host_factory)
