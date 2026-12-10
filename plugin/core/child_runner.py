"""Lightweight child-process runner for isolated plugin subprocesses.

Keeping ``_plugin_process_runner`` in its own module lets spawned plugin
subprocesses (Windows and macOS) enter without importing host-only modules such
as ``plugin.core.host``, ``plugin.core.communication``, ``plugin.settings``, or
``utils.config_manager``.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import copy
import importlib
import importlib.machinery
import importlib.util
import inspect
import json
import math
import os
import sys
import threading
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, Optional

from plugin._types.events import EVENT_META_ATTR
from plugin.core import system_audit
from plugin.core.bus.types import dispatch_bus_change
from plugin.core.child_settings import (
    STARTUP_RESULT_REQ_ID,
    get_builtin_plugin_config_root,
    get_plugin_config_roots,
    get_plugin_trigger_timeout,
    get_queue_get_timeout,
    get_user_plugin_exec_root,
)
from plugin.core.context import PluginContext
from plugin.core.entry_executor import EntryExecutor, execute_entry_command
from plugin.core.entry_points import normalize_plugin_entry_point, plugin_package_matches_directory
from plugin.core.json_sanitize import sanitize_json_value as _sanitize_json_value
from plugin.core.rpc import request_deadline
from plugin.core.source_imports import ensure_plugins_namespace as _ensure_plugins_namespace
from plugin.core.zmq_transport import (
    CH_CMD,
    CH_COMM,
    CH_MSG,
    CH_RES,
    CH_RESP,
    CH_STS,
    ChildTransport,
)
from plugin.logging_config import logger
from plugin.logging_layout import sanitize_log_identifier as _sanitize_plugin_id
from plugin.sdk import PERSIST_ATTR
from plugin.sdk.plugin.ui import UI_ACTION_META_ATTR, UI_CONTEXT_META_ATTR
from plugin.sdk.shared.core.base import NekoPluginBase, _entries_by_id, is_computed_attribute
from plugin.sdk.shared.core.call_chain_view import call_chain_scope
from plugin.sdk.shared.core.events import EventHandler
from plugin.sdk.shared.core.finish import normalize_structured_data
from plugin.sdk.shared.core.result_contract import model_schema_from_type
from plugin.sdk.shared.core.router import PluginRouter
from plugin.sdk.shared.permissions.runtime import PERMISSIONS_UPDATE

_ORIGINAL_HOST_BINDINGS: dict[str, Any] = {}


def _host_attr(name: str, current: Any) -> Any:
    """Resolve a symbol through ``plugin.core.host`` if already loaded.

    Spawned child processes never import ``plugin.core.host``, so this lookup
    returns ``current`` with zero import overhead. In-process tests that
    monkeypatch either ``plugin.core.child_runner`` or the ``plugin.core.host``
    facade continue to intercept execution transparently.
    """
    if name in _ORIGINAL_HOST_BINDINGS and current is not _ORIGINAL_HOST_BINDINGS[name]:
        return current
    host_mod = sys.modules.get("plugin.core.host")
    if host_mod is not None and hasattr(host_mod, name):
        return getattr(host_mod, name)
    return current


def _inherited_host_sockets_closed() -> int:
    """Read the fork-hook counter only when the host module is already loaded."""
    host_mod = sys.modules.get("plugin.core.host")
    if host_mod is not None and hasattr(host_mod, "inherited_host_sockets_closed"):
        return int(host_mod.inherited_host_sockets_closed())
    return 0


# ============================================================================
# _plugin_process_runner helpers.
# ============================================================================

def _setup_plugin_logger(plugin_id: str, project_root: Path) -> Any:
    """Configure child-plugin logging via host RobustLoggerConfig under Documents/N.E.K.O/logs/.

    NOTE: never reintroduce loguru, infer paths from cwd, or create another FileHandler.
    See plugin/logging_config.py's opening warning.

    Args:
        plugin_id: Plugin ID.
        project_root: Project root for sys.path injection.

    Returns:
        PluginLoggerAdapter bound to plugin_id.
    """
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from plugin.logging_config import get_logger, setup_plugin_logging
    from plugin.logging_layout import plugin_log_service_name

    setup_plugin_logging(plugin_log_service_name(plugin_id), own_root=True)
    return get_logger(f"plugin.{_sanitize_plugin_id(plugin_id)}").bind(plugin_id=plugin_id)


# Parent UI-context default wait budget, matching CommManager.get_ui_context.
_UI_CONTEXT_DEFAULT_BUDGET = 5.0
# Reserve stop -> serialize -> IPC-return time so degraded actions+context_error
# arrive before parent timeout; otherwise the fallback cannot be reached.
_UI_CONTEXT_REPLY_HEADROOM = 0.75
# For tiny budgets use proportional headroom, never a fixed floor exceeding caller allowances.
_UI_CONTEXT_MIN_REPLY_SHARE = 0.5
# Budgets shorter than one IPC roundtrip are invalid like NaN/Inf and use defaults, also
# avoiding floating underflow because meaningful fractions require values far above subnormal range.
_UI_CONTEXT_MIN_SENSIBLE_BUDGET = 0.001


def _ui_context_provider_budget(requested: object) -> float:
    """Provider budget that always leaves the caller room to receive the reply.

    Invariant, for every input: the result is finite, positive, and strictly
    less than the budget it resolved to. Subtracting a fixed headroom alone
    does not get there — short budgets would be floored above the caller's,
    and budgets large enough to round the subtraction away come back
    unchanged — so both cases fall back to yielding a share of the budget.
    Budgets too small to survive that share (or to fit an IPC round trip at
    all) are nonsense input and resolve to the default instead.
    """
    try:
        budget = float(requested)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        # OverflowError is neither: an int past the float range raises it.
        budget = _UI_CONTEXT_DEFAULT_BUDGET
    # nan slips past every comparison and inf survives the subtraction, so
    # neither may reach asyncio.wait_for as a deadline.
    if not math.isfinite(budget) or budget < _UI_CONTEXT_MIN_SENSIBLE_BUDGET:
        budget = _UI_CONTEXT_DEFAULT_BUDGET
    resolved = max(budget - _UI_CONTEXT_REPLY_HEADROOM, budget * _UI_CONTEXT_MIN_REPLY_SHARE)
    if not resolved < budget:
        resolved = budget * _UI_CONTEXT_MIN_REPLY_SHARE
    return resolved


def _discard_abandoned_task_result(task: asyncio.Future) -> None:
    """Retrieve an abandoned task's outcome so asyncio stops complaining about it."""
    if task.cancelled():
        return
    try:
        task.exception()
    except asyncio.CancelledError:
        pass


async def _await_within_budget(awaitable: Any, budget: float) -> tuple[bool, Any]:
    """Wait at most *budget* seconds. Returns ``(completed, result)``.

    Deliberately not ``asyncio.wait_for``: that cancels the inner task and then
    *awaits* it, so a coroutine which swallows ``CancelledError`` (or blocks in
    a ``finally``) delays — or never triggers — the timeout. The whole point of
    this budget is to answer before the caller's own deadline, so abandon the
    task rather than wait on it.
    """
    task = asyncio.ensure_future(awaitable)
    done, _pending = await asyncio.wait({task}, timeout=budget)
    if task in done:
        try:
            return True, task.result()
        except asyncio.CancelledError as exc:
            # This task exists only locally and cannot be cancelled externally, so reaching here means
            # the awaitable itself leaked CancelledError. As BaseException it bypasses
            # caller except Exception; convert to an ordinary exception so success=False returns.
            # Wrap result() only: genuine cooperative shutdown cancellation comes from await above,
            # and broad wrapping would swallow that signal too.
            raise RuntimeError("awaited task was cancelled") from exc
    task.cancel()
    task.add_done_callback(_discard_abandoned_task_result)
    return False, None


def _iter_plugin_methods(instance: Any) -> Iterator[tuple[str, Any]]:
    """Bind callable members without reading properties or other computed attributes."""
    for name, _ in inspect.getmembers_static(instance):
        if is_computed_attribute(instance, name):
            continue
        member = getattr(instance, name, None)
        if callable(member):
            yield name, member


def _entry_tables_from_handlers(
    handlers: Iterable[tuple[str, EventHandler]],
) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Dict[str, Any]]]:
    records = list(handlers)
    entries = _entries_by_id(records)
    events: Dict[str, Dict[str, Any]] = {}
    for entry_id, item in records:
        event_type = getattr(item.meta, "event_type", None) or "plugin_entry"
        events.setdefault(event_type, {})[entry_id] = item.handler
    return (
        {entry_id: item.handler for entry_id, item in entries.items()},
        {entry_id: item.meta for entry_id, item in entries.items()},
        events,
    )


def _collect_entry_tables(instance: Any) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Dict[str, Any]]]:
    collect = instance.collect_entries
    if getattr(collect, "__func__", None) is NekoPluginBase.collect_entries:
        collected = instance._collect_event_handlers(wrap_with_hooks=True)
        return _entry_tables_from_handlers((entry_id, item) for (_, entry_id), item in collected.items())
    # A plugin may override the SDK method to supply its own entry table.
    return _entry_tables_from_handlers(collect(wrap_with_hooks=True).items())


def _initial_entry_tables(instance: Any, logger: Any) -> tuple[Dict[str, Any], Dict[str, Any], Dict[str, Dict[str, Any]]]:
    """The plugin process's first entry tables: ``collect_entries()``, else a method scan.

    Returns ``(entry_map, entry_meta_map, events_by_type)``.
    """
    entry_map: Dict[str, Any] = {}
    entry_meta_map: Dict[str, Any] = {}
    events_by_type: Dict[str, Dict[str, Any]] = {}
    # Prefer collect_entries(), supporting Hook wrappers.
    collected_ok = False
    if hasattr(instance, "collect_entries") and callable(instance.collect_entries):
        try:
            entry_map, entry_meta_map, events_by_type = _collect_entry_tables(instance)
            collected_ok = True
            logger.info("Plugin entries collected via collect_entries(): {}", list(entry_map.keys()))
        except Exception as e:
            logger.warning("Failed to collect entries via collect_entries(): {}, falling back to scan", e)
            entry_map.clear()
            entry_meta_map.clear()
            events_by_type.clear()
    
    # Fall back to method scanning if collect_entries is missing or fails.
    # A plugin whose components were all refused by the narrowing check
    # collected nothing on purpose: scanning would bring them back, plus
    # every public method as an entry.
    refused_all = collected_ok and bool(getattr(instance, "_narrowing_refused", None))
    if not entry_map and not refused_all:
        # The same narrowing check collect_entries() runs, for the case
        # collect_entries() failed.
        narrow = getattr(instance, "_apply_permission_narrowing", None)
        scanned: list[tuple[str, Any, Any]] = []
        for name, member in _iter_plugin_methods(instance):
            if name.startswith("_") and not hasattr(member, EVENT_META_ATTR):
                continue
            event_meta = getattr(member, EVENT_META_ATTR, None)
            if not event_meta:
                wrapped = getattr(member, "__wrapped__", None)
                if wrapped is not None:
                    event_meta = getattr(wrapped, EVENT_META_ATTR, None)
            scanned.append((name, member, event_meta))
        # Keyed by (event_type, id): a timer and an entry may share an id.
        kept: Dict[tuple[str, str], Any] | None = None
        check_failed = False
        if callable(narrow):
            try:
                kept = {}
                by_type: Dict[str, Dict[str, Any]] = {}
                for name, member, event_meta in scanned:
                    if event_meta:
                        by_type.setdefault(str(getattr(event_meta, "event_type", None) or "plugin_entry"), {})[
                            str(getattr(event_meta, "id", name))
                        ] = EventHandler(meta=event_meta, handler=member)
                for etype_key, group in by_type.items():
                    for eid_key, item in narrow(group).items():
                        kept[(etype_key, eid_key)] = item
            except Exception as e:
                kept = None
                check_failed = True
                logger.warning("Permission narrowing check failed during fallback scan: {}", e)

        accepted: list[tuple[str, EventHandler]] = []
        for name, member, event_meta in scanned:
            if event_meta:
                eid = getattr(event_meta, "id", name)
                if check_failed and getattr(event_meta, "permissions", None) is not None:
                    # The check could not run: a component that narrows is not
                    # registered unverified. Components without narrowing are
                    # mapped as before.
                    logger.error(
                        "Component not registered: {} {!r} narrows permissions and the narrowing check failed",
                        getattr(event_meta, "event_type", "plugin_entry"), eid,
                    )
                    continue
                if kept is not None:
                    key = (str(getattr(event_meta, "event_type", None) or "plugin_entry"), str(eid))
                    if key not in kept:
                        continue
                    event_meta = kept[key].meta
                accepted.append((eid, EventHandler(meta=event_meta, handler=member)))
            # Members without event metadata are not mapped: they are not
            # declared entries. Plain methods the manifest declares are
            # reached through the executor's attribute fallback.
        entry_map, entry_meta_map, events_by_type = _entry_tables_from_handlers(accepted)
        logger.info("Plugin instance created. Mapped entries: {}", list(entry_map.keys()))
    return entry_map, entry_meta_map, events_by_type


def _find_project_root(config_path: Path) -> Path:
    """
    Discover project roots upward from configuration-file paths.
    
    Args:
        config_path: Plugin configuration-file path.
    
    Returns:
        Project-root path.
    """
    cur = config_path.resolve()
    try:
        if cur.is_file():
            cur = cur.parent
    except Exception:
        pass
    
    for _ in range(10):
        try:
            candidate = cur
            # Repo root should contain both plugin/ and utils/
            if (candidate / "plugin").is_dir() and (candidate / "utils").is_dir():
                return candidate
        except Exception:
            pass
        if cur.parent == cur:
            break
        cur = cur.parent
    
    try:
        logger.debug(
            "[Plugin Process] Could not find project root via exploration from %s; using host-relative root",
            config_path,
        )
    except Exception:
        pass

    # config_path is outside the repository. User plugins live in
    # Documents/{APP_NAME}/plugins/<id>/plugin.toml; counting four parents as in old
    # plugin/plugins/<id>/ layouts yields the user's Documents folder, then inserts it
    # into child sys.path[0], letting arbitrary Documents types.py/utils/
    # precede stdlib/host modules. Trust the host's own location instead:
    # plugin/core/host.py -> plugin/core -> plugin -> repository root.
    # Validate plugin/ only: packaging compiles utils with --include-package=utils,
    # leaving no utils/ directory in dist. Requiring both would force every packaged
    # plugin process into fallback. plugin/ physically exists in both layouts,
    # including dist plugin/plugins/.
    try:
        host_relative_root = Path(_host_attr("__file__", __file__)).resolve().parents[2]
        if (host_relative_root / "plugin").is_dir():
            return host_relative_root
    except Exception:
        pass

    # Final fallback: plugin directory itself. Prefer one fewer import root over putting
    # unrelated directories first on sys.path.
    try:
        return config_path.parent.resolve()
    except Exception:
        return config_path.parent


def _prepare_child_plugin_import_roots(logger: Any) -> None:
    """Expose Core itself without exposing shared plugin candidate roots."""

    try:
        BUILTIN_PLUGIN_CONFIG_ROOT = get_builtin_plugin_config_root()
        PLUGIN_CONFIG_ROOTS = get_plugin_config_roots()
    except Exception as exc:
        logger.debug("[Plugin Process] Failed to load plugin config roots: {}", exc)
        return

    try:
        builtin_root = BUILTIN_PLUGIN_CONFIG_ROOT.resolve()
    except Exception:
        builtin_root = BUILTIN_PLUGIN_CONFIG_ROOT

    # A child process loads only the plugin selected by its config path. Remove
    # any inherited candidate roots so sibling user/builtin plugins cannot
    # shadow standard-library or third-party top-level modules.
    for plugin_config_root in PLUGIN_CONFIG_ROOTS:
        try:
            import_root = plugin_config_root.resolve().parent
        except Exception:
            import_root = plugin_config_root.parent
        value = str(import_root)
        while value in sys.path:
            sys.path.remove(value)

    repo_root = builtin_root.parent.parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))


def _prepare_child_current_plugin_import_root(config_path: Path, logger: Any) -> None:
    """Prepare an isolated namespace for the selected plugin."""

    try:
        plugin_root = config_path.resolve().parent.parent
    except Exception as exc:
        logger.debug("[Plugin Process] Failed to resolve current plugin import root: {}", exc)
        return

    _ensure_plugins_namespace(plugin_root, logger)


def resolve_child_plugin_external_vendor_dir(
    config_path: Path,
    *,
    plugin_id: str | None = None,
    vendor_key: str | None = None,
) -> Path | None:
    """Resolve ``<USER_PLUGIN_EXEC_ROOT>/.v/<vendor_key>/`` for a plugin child process.

    Checks (in order):
    1. Explicit ``vendor_key`` argument or ``NEKO_PLUGIN_VENDOR_KEY`` env var.
    2. Matching active user install in ``HostStateStore["installs"]`` whose
       ``rel_code_path`` resolves to ``config_path.parent``.

    Returns ``None`` on missing/invalid keys, symlinks/escapes, or corrupt store.
    """
    explicit_key = (
        vendor_key.strip()
        if isinstance(vendor_key, str) and vendor_key.strip()
        else os.environ.get("NEKO_PLUGIN_VENDOR_KEY", "").strip()
    )
    # Precondition: host lifecycle exports the active storage layout via
    # ``_refresh_child_storage_layout_env()`` before spawning and passes any
    # bound ``vendor_key`` via ``startup_options["vendor_key"]``.  Under that
    # contract, a child with no explicit ``vendor_key`` whose directory is
    # outside ``user_exec_root`` (or when ``.v/`` does not exist) cannot have
    # an external vendor dir and can skip importing ``code_catalog`` /
    # ``plugin.settings``.
    if (
        not explicit_key
        and "plugin.server.application.plugins.code_catalog" not in sys.modules
    ):
        try:
            user_exec_root = get_user_plugin_exec_root().resolve(strict=False)
            if not (user_exec_root / ".v").is_dir():
                return None
            plugin_dir_probe = Path(config_path).parent.resolve(strict=False)
            if os.name == "nt":
                rel_ok = os.path.normcase(str(plugin_dir_probe)).startswith(
                    os.path.normcase(str(user_exec_root)) + os.sep
                )
            else:
                rel_ok = plugin_dir_probe.is_relative_to(user_exec_root)
            if not rel_ok:
                return None
        except Exception:
            pass

    try:
        from plugin.server.application.plugins.code_catalog import (
            PluginCodeCatalog,
            is_valid_vendor_key,
        )
    except Exception:
        return None

    catalog = PluginCodeCatalog()
    resolved_key: str | None = explicit_key if is_valid_vendor_key(explicit_key) else None

    if resolved_key is None:
        plugin_dir = Path(config_path).parent.resolve(strict=False)
        candidate_ids: list[str] = []
        if isinstance(plugin_id, str) and plugin_id.strip():
            candidate_ids.append(plugin_id.strip())
        try:
            import tomllib

            with open(config_path, "rb") as handle:
                parsed = tomllib.load(handle)
            raw_id = (parsed.get("plugin") or {}).get("id") if isinstance(parsed, dict) else None
            if isinstance(raw_id, str) and raw_id.strip() and raw_id.strip() not in candidate_ids:
                candidate_ids.append(raw_id.strip())
        except Exception:
            pass
        if plugin_dir.name and plugin_dir.name not in candidate_ids:
            candidate_ids.append(plugin_dir.name)

        def _match_install_vendor_key(inst: object) -> str | None:
            if not isinstance(inst, dict) or bool(inst.get("removed", False)):
                return None
            if inst.get("root_id") != "user":
                return None
            rel = inst.get("rel_code_path")
            vk = inst.get("vendor_key")
            if not isinstance(rel, str) or not isinstance(vk, str) or not is_valid_vendor_key(vk):
                return None
            try:
                if catalog.resolve_rel_code_path(rel, root_id="user") == plugin_dir:
                    return vk
            except ValueError:
                return None
            return None

        try:
            from plugin.server.infrastructure.host_state_store import (
                find_install_by_rel_path_in_doc,
                get_host_state_store,
                get_install_record_in_doc,
                iter_installs_in_doc,
            )

            store = get_host_state_store()
            store.refresh_if_changed()
            if not store.corrupt_locked:
                snap = store.snapshot()
                if isinstance(snap, dict):
                    try:
                        target_root_id, target_rel = catalog.rel_code_path_for(plugin_dir)
                    except (AttributeError, ValueError):
                        target_root_id, target_rel = None, None
                    if target_root_id == "user" and target_rel is not None:
                        found = find_install_by_rel_path_in_doc(
                            snap, "user", target_rel, include_removed=False
                        )
                        if found is not None:
                            resolved_key = _match_install_vendor_key(found[1])
                    if resolved_key is None:
                        for pid in candidate_ids:
                            matched = _match_install_vendor_key(
                                get_install_record_in_doc(snap, pid, root_id="user")
                            )
                            if matched is not None:
                                resolved_key = matched
                                break
                    if resolved_key is None:
                        for _install_key, inst in iter_installs_in_doc(
                            snap, root_id="user", include_removed=False
                        ):
                            matched = _match_install_vendor_key(inst)
                            if matched is not None:
                                resolved_key = matched
                                break
        except Exception:
            return None

    if not resolved_key:
        return None

    try:
        vendor_dir = catalog.resolve_vendor_dir(resolved_key)
    except ValueError:
        return None
    return vendor_dir if vendor_dir.is_dir() else None


def _prepare_child_plugin_vendor_path(
    config_path: Path,
    logger: Any,
    *,
    plugin_id: str | None = None,
    vendor_key: str | None = None,
) -> None:
    """Add the plugin's external ``.v/<vendor_key>/`` and bundled ``vendor/`` to ``sys.path``."""
    vendor_dirs: list[Path] = []
    bundled_vendor_dir = config_path.parent / "vendor"
    if bundled_vendor_dir.is_dir():
        vendor_dirs.append(bundled_vendor_dir)

    external_vendor_dir = _host_attr(
        "resolve_child_plugin_external_vendor_dir",
        resolve_child_plugin_external_vendor_dir,
    )(
        config_path,
        plugin_id=plugin_id,
        vendor_key=vendor_key,
    )
    if external_vendor_dir is not None:
        vendor_dirs.append(external_vendor_dir)

    # Insert bundled first, then external at sys.path[0] so external .v/<vendor_key>
    # has top precedence when bound while pre-packaged vendor/ remains supported.
    for vendor_dir in vendor_dirs:
        value = str(vendor_dir)
        if value in sys.path:
            continue
        sys.path.insert(0, value)
        logger.info("[Plugin Process] Added plugin vendor path to sys.path: {}", vendor_dir)


def _is_target_module_missing(exc: ModuleNotFoundError, module_path: str) -> bool:
    """Determine whether the missing module is the target plugin itself rather than its internal dependency."""

    missing_name = getattr(exc, "name", None)
    return bool(missing_name and (missing_name == module_path or module_path.startswith(f"{missing_name}.")))


def _evict_plugin_module_tree(plugin_module_path: str) -> None:
    """Remove one synthetic plugin package without disturbing its siblings."""

    loaded_module = sys.modules.get(plugin_module_path)
    module_prefix = f"{plugin_module_path}."
    for loaded_name in tuple(sys.modules):
        if loaded_name == plugin_module_path or loaded_name.startswith(module_prefix):
            sys.modules.pop(loaded_name, None)

    parent_name, _, child_name = plugin_module_path.rpartition(".")
    parent_module = sys.modules.get(parent_name)
    if parent_module is None:
        return
    bound_child = getattr(parent_module, child_name, None)
    if bound_child is not None and (
        bound_child is loaded_module
        or getattr(bound_child, "__name__", None) == plugin_module_path
    ):
        delattr(parent_module, child_name)


def evict_cached_plugin_modules(plugin_id: str) -> None:
    """Invalidate both import aliases for one plugin after its files change."""

    if not plugin_id or "." in plugin_id:
        return
    _evict_plugin_module_tree(f"plugins.{plugin_id}")
    _evict_plugin_module_tree(f"plugin.plugins.{plugin_id}")
    importlib.invalidate_caches()


def _module_is_loaded_from_plugin_dir(module: Any, plugin_dir: Path) -> bool:
    """Return whether an imported package already represents the selected source."""

    loaded_file = getattr(module, "__file__", None)
    if isinstance(loaded_file, str) and loaded_file:
        try:
            Path(loaded_file).resolve().relative_to(plugin_dir)
            return True
        except (OSError, ValueError):
            pass
    for loaded_path in getattr(module, "__path__", ()):
        try:
            if Path(loaded_path).resolve() == plugin_dir:
                return True
        except (OSError, TypeError, ValueError):
            continue
    return False


def _evict_cached_plugin_source(module_path: str, config_path: Path, logger: Any) -> None:
    """Remove an inherited same-ID package before importing the effective source."""

    parts = module_path.split(".")
    if len(parts) >= 2 and parts[0] == "plugins":
        plugin_id = parts[1]
    elif len(parts) >= 3 and parts[:2] == ["plugin", "plugins"]:
        plugin_id = parts[2]
    else:
        return
    try:
        plugin_dir = config_path.resolve().parent
    except OSError as exc:
        logger.debug("[Plugin Process] Failed to resolve plugin directory for cache eviction: {}", exc)
        return
    if not plugin_package_matches_directory(plugin_id, plugin_dir.name):
        return

    package_prefixes = (f"plugins.{plugin_id}", f"plugin.plugins.{plugin_id}")
    loaded_tree = [
        (name, loaded)
        for name, loaded in tuple(sys.modules.items())
        if any(name == prefix or name.startswith(f"{prefix}.") for prefix in package_prefixes)
    ]
    if loaded_tree and all(
        _module_is_loaded_from_plugin_dir(loaded, plugin_dir) for _name, loaded in loaded_tree
    ):
        return

    evicted = [name for name, _loaded in loaded_tree]
    for name in evicted:
        sys.modules.pop(name, None)
    if evicted:
        logger.info(
            "[Plugin Process] Evicted cached plugin package before source import: {}",
            ", ".join(package_prefixes),
        )


def _import_current_plugin_from_config(module_path: str, config_path: Path, logger: Any) -> Any | None:
    """On namespace-import failure, load plugin packages beside current plugin.toml directly."""

    parts = module_path.split(".")
    if len(parts) < 2 or parts[0] != "plugins":
        return None

    try:
        plugin_dir = config_path.resolve().parent
    except Exception as exc:
        logger.debug("[Plugin Process] Failed to resolve plugin directory for import fallback: {}", exc)
        return None

    if not plugin_package_matches_directory(parts[1], plugin_dir.name):
        logger.debug(
            "[Plugin Process] Import fallback skipped because module '{}' does not match plugin dir '{}'",
            module_path,
            plugin_dir.name,
        )
        return None

    source_file = plugin_dir / "__init__.py"

    plugin_root = plugin_dir.parent
    _ensure_plugins_namespace(plugin_root, logger)
    importlib.invalidate_caches()

    plugin_module_path = ".".join(parts[:2])
    existing = sys.modules.get(plugin_module_path)
    existing_file = getattr(existing, "__file__", None)
    existing_matches = False
    if isinstance(existing_file, str) and existing_file:
        try:
            Path(existing_file).resolve().relative_to(plugin_dir)
            existing_matches = True
        except (OSError, ValueError):
            pass
    if existing is not None and not existing_matches:
        for existing_path in getattr(existing, "__path__", ()):
            try:
                if Path(existing_path).resolve() == plugin_dir:
                    existing_matches = True
                    break
            except (OSError, TypeError, ValueError):
                continue
    if existing is not None and not existing_matches:
        _evict_plugin_module_tree(plugin_module_path)

    if plugin_module_path not in sys.modules:
        if source_file.is_file():
            spec = importlib.util.spec_from_file_location(
                plugin_module_path,
                source_file,
                submodule_search_locations=[str(plugin_dir)],
            )
        else:
            spec = importlib.machinery.ModuleSpec(
                plugin_module_path,
                loader=None,
                is_package=True,
            )
            spec.submodule_search_locations = [str(plugin_dir)]
        if spec is None:
            logger.debug("[Plugin Process] Import could not create spec for: {}", plugin_dir)
            return None

        module = importlib.util.module_from_spec(spec)
        sys.modules[plugin_module_path] = module
        setattr(sys.modules["plugins"], parts[1], module)
        legacy_parent = importlib.import_module("plugin.plugins")
        legacy_module_path = f"plugin.{plugin_module_path}"
        _evict_plugin_module_tree(legacy_module_path)
        sys.modules[legacy_module_path] = module
        setattr(legacy_parent, parts[1], module)
        try:
            if spec.loader is not None:
                spec.loader.exec_module(module)
        except Exception:
            _evict_plugin_module_tree(plugin_module_path)
            _evict_plugin_module_tree(legacy_module_path)
            raise

    if len(parts) > 2:
        try:
            return importlib.import_module(module_path)
        except ModuleNotFoundError as exc:
            if _is_target_module_missing(exc, module_path):
                return None
            raise
    return sys.modules[plugin_module_path]


def _import_plugin_module(module_path: str, config_path: Path | None, logger: Any, *, source_only: bool = False) -> Any:
    """Import plugins with current-directory fallback if user-plugin namespaces fail.

    Without config_path, e.g. runtime extensions lacking plugin.toml paths, skip fallback
    and use ordinary import_module semantics.
    """

    if source_only:
        from plugin.core.source_imports import install_source_imports

        if config_path is None:
            raise ValueError("Source-only plugin imports require a manifest path")
        canonical = module_path.removeprefix("plugin.")
        parts = canonical.split(".")
        directory = config_path.resolve().parent
        if len(parts) < 2 or parts[0] != "plugins" or not plugin_package_matches_directory(parts[1], directory.name):
            raise ValueError("Source-only plugin module must match its source directory")
        package = ".".join(parts[:2])
        _evict_plugin_module_tree(package)
        _evict_plugin_module_tree(f"plugin.{package}")
        _ensure_plugins_namespace(directory.parent, logger)
        install_source_imports(package, directory)
        legacy_parent = importlib.import_module("plugin.plugins")
        spec = importlib.util.find_spec(package)
        if spec is None:
            raise ModuleNotFoundError(f"No source package named '{package}'", name=package)
        root_module = importlib.util.module_from_spec(spec)
        sys.modules[package] = root_module
        sys.modules[f"plugin.{package}"] = root_module
        setattr(sys.modules["plugins"], parts[1], root_module)
        setattr(legacy_parent, parts[1], root_module)
        try:
            if spec.loader is not None:
                spec.loader.exec_module(root_module)
            return importlib.import_module(canonical)
        except BaseException:
            _evict_plugin_module_tree(package)
            _evict_plugin_module_tree(f"plugin.{package}")
            raise

    if config_path is not None and (
        module_path.startswith("plugins.") or module_path.startswith("plugin.plugins.")
    ):
        _evict_cached_plugin_source(module_path, config_path, logger)
    if config_path is not None and module_path.startswith("plugins."):
        configured_module = _import_current_plugin_from_config(
            module_path,
            config_path,
            logger,
        )
        if configured_module is not None:
            return configured_module

    try:
        return importlib.import_module(module_path)
    except ModuleNotFoundError as exc:
        if config_path is None or not _is_target_module_missing(exc, module_path):
            raise
        fallback_module = _import_current_plugin_from_config(module_path, config_path, logger)
        if fallback_module is None:
            raise
        return fallback_module


async def _handle_config_update_command(
    msg: dict,
    ctx: Any,
    events_by_type: dict,
    plugin_id: str,
    res_sender: Any,
    logger: Any,
) -> None:
    """Handle CONFIG_UPDATE for hot configuration changes.

    The host is the single source of truth and always sends a full effective
    config snapshot tagged with a monotonic ``config_rev``.

    ``res_sender`` is the :class:`ChannelSender` for the result channel.
    """
    req_id = msg.get("req_id", "unknown")
    raw_new_config = msg.get("config", {})
    new_config = copy.deepcopy(dict(raw_new_config)) if isinstance(raw_new_config, Mapping) else {}
    mode = str(msg.get("mode") or "temporary")  # temporary | permanent | sync
    raw_rev = msg.get("config_rev")
    incoming_rev = (
        raw_rev
        if isinstance(raw_rev, int) and not isinstance(raw_rev, bool)
        else None
    )

    ret_payload = {"req_id": req_id, "success": False, "data": None, "error": None}

    try:
        logger.info(
            "[Plugin Process] Received CONFIG_UPDATE: plugin_id={}, mode={}, config_rev={}, req_id={}",
            plugin_id, mode, incoming_rev, req_id,
        )

        apply_snapshot = getattr(ctx, "_apply_config_snapshot", None)
        rollback_snapshot = getattr(ctx, "_rollback_config_snapshot", None)
        refresh_runtime_config = getattr(ctx, "_refresh_instance_runtime_config", None)
        lifecycle_events = events_by_type.get("lifecycle", {})
        config_change_handler = lifecycle_events.get("config_change")

        if callable(apply_snapshot):
            applied, old_config, applied_config = apply_snapshot(
                new_config,
                config_rev=incoming_rev,
                force=(incoming_rev is None),
                notify=True,
            )
            if not applied:
                logger.info(
                    "[Plugin Process] Ignoring stale CONFIG_UPDATE: plugin_id={}, incoming_rev={}, current_rev={}",
                    plugin_id,
                    incoming_rev,
                    getattr(ctx, "_config_rev", 0),
                )
                ret_payload["success"] = True
                ret_payload["data"] = {
                    "mode": mode,
                    "config_applied": False,
                    "stale": True,
                    "handler_called": False,
                }
                res_sender.put(ret_payload, timeout=10.0)
                return
        else:
            had_cached = isinstance(getattr(ctx, "_effective_config", None), dict)
            old_config = copy.deepcopy(ctx._effective_config) if had_cached else {}
            applied_config = copy.deepcopy(new_config)
            ctx._effective_config = applied_config
            if incoming_rev is not None:
                ctx._config_rev = incoming_rev
            if callable(refresh_runtime_config):
                refresh_runtime_config(copy.deepcopy(applied_config))

        # Trigger config_change lifecycle callbacks when present.
        if config_change_handler:
            logger.debug("[Plugin Process] Triggering config_change lifecycle event")
            try:
                with ctx._handler_scope("lifecycle.config_change"):
                    result = config_change_handler(
                        old_config=copy.deepcopy(old_config),
                        new_config=copy.deepcopy(applied_config),
                        mode=mode,
                    )
                    if inspect.isawaitable(result):
                        await result
                logger.info("[Plugin Process] config_change handler executed successfully")
            except Exception as e:
                logger.exception("[Plugin Process] config_change handler failed")
                if mode == "temporary":
                    if callable(rollback_snapshot):
                        rolled_back = rollback_snapshot(old_config, expected_rev=incoming_rev)
                        if rolled_back:
                            logger.debug("[Plugin Process] Temporary config rolled back after handler failure")
                        else:
                            logger.debug(
                                "[Plugin Process] Skipped temporary config rollback because a newer rev was installed"
                            )
                    else:
                        ctx._effective_config = copy.deepcopy(old_config)
                        if callable(refresh_runtime_config):
                            refresh_runtime_config(copy.deepcopy(old_config))
                ret_payload["error"] = f"config_change handler failed: {e}"
                res_sender.put(ret_payload, timeout=10.0)
                return

        ret_payload["success"] = True
        ret_payload["data"] = {
            "mode": mode,
            "config_applied": True,
            "handler_called": config_change_handler is not None,
        }

        logger.info("[Plugin Process] CONFIG_UPDATE completed successfully, mode={}", mode)

    except Exception as e:
        logger.exception("[Plugin Process] CONFIG_UPDATE failed")
        ret_payload["error"] = str(e)

    try:
        res_sender.put(ret_payload, timeout=10.0)
    except Exception:
        logger.exception("[Plugin Process] Failed to send CONFIG_UPDATE response")


def _call_handle_config_update_command(**kwargs: Any) -> Any:
    """Dispatch CONFIG_UPDATE through ``plugin.core.host`` if monkeypatched."""
    return _host_attr("_handle_config_update_command", _handle_config_update_command)(**kwargs)


def _resolve_cancel_run_id(msg: Mapping[str, Any]) -> Optional[str]:
    raw_run_id = msg.get("run_id")
    if isinstance(raw_run_id, str):
        stripped = raw_run_id.strip()
        if stripped:
            return stripped
    return None


def _resolve_trigger_task_key(msg: Mapping[str, Any]) -> str:
    run_id: Optional[str] = None
    args = msg.get("args")
    if isinstance(args, Mapping):
        ctx_obj = args.get("_ctx")
        if isinstance(ctx_obj, Mapping):
            raw_run_id = ctx_obj.get("run_id")
            if isinstance(raw_run_id, str):
                stripped = raw_run_id.strip()
                if stripped:
                    run_id = stripped
    if run_id is not None:
        return run_id
    return f"trigger:{msg.get('req_id') or uuid.uuid4()}"


class _ContextCopyingThreadPoolExecutor(concurrent.futures.ThreadPoolExecutor):
    """Run each submitted call in a copy of the submitting thread's context.

    Installed as the loop's default executor, so ``run_in_executor(None, ...)``
    and asyncio's own executor work (``loop.getaddrinfo``) see the context
    variables of the task that scheduled them, like ``asyncio.to_thread`` does.
    The copy is taken at submit time, so each call gets its own snapshot.
    Its ``submit`` only passes the job on: the system.* audit counts the job
    as its caller's (``system_audit.pass_through``).
    """

    @system_audit.pass_through
    def submit(self, fn, /, *args, **kwargs):
        ctx = contextvars.copy_context()
        return super().submit(ctx.run, fn, *args, **kwargs)


async def _run_with_model_client_cleanup(ctx: PluginContext, awaitable: Any) -> Any:
    """Run plugin code on this asyncio.run loop and clean up before it closes.

    The loop gets a context-copying default executor; ``asyncio.run`` shuts it
    down when the loop finishes. This loop's HTTP client is released here.
    """
    # Same thread name prefix as asyncio's lazily created default executor.
    asyncio.get_running_loop().set_default_executor(
        _ContextCopyingThreadPoolExecutor(thread_name_prefix="asyncio")
    )
    try:
        return await awaitable
    finally:
        models = getattr(ctx, "_models", None)
        if models is not None:
            try:
                await models.aclose()
            except Exception as exc:
                # Cleanup must not replace a plugin result or hide its error.
                logger.warning("[Plugin Process] Model client cleanup failed: {}", type(exc).__name__)


async def _persist_plugin_state(
    instance: object,
    freezable_keys: list[str],
    reason: str,
    log: Any = logger,
) -> None:
    """Persist freezable plugin state and raise on explicit Result failure."""
    sp = getattr(instance, "_state_persistence", None) or getattr(instance, "_freeze_checkpoint", None)
    if not sp:
        return

    save_method = getattr(sp, "save", None)
    if not callable(save_method):
        return

    use_legacy_sig = False
    try:
        sig = inspect.signature(save_method)
    except (ValueError, TypeError):
        sig = None

    if sig is not None:
        try:
            sig.bind(instance)
        except TypeError:
            sig.bind(instance, freezable_keys, reason=reason)
            use_legacy_sig = True

    if use_legacy_sig:
        save_result = save_method(instance, freezable_keys, reason=reason)
    else:
        save_result = save_method(instance)

    if inspect.isawaitable(save_result):
        save_result = await save_result

    is_ok = getattr(save_result, "is_ok", None)
    if callable(is_ok) and not is_ok():
        error_obj = getattr(save_result, "error", None)
        log.warning(
            "[Plugin Process] State persistence save failed (reason={}): {}",
            reason,
            error_obj,
        )
        raise RuntimeError(f"state persistence save failed: {error_obj}")


def _resolve_persist_mode(
    instance: object,
    effective_cfg: object,
    plugin_id: str = "",
    log: Any = logger,
) -> str:
    """Return the state persist mode for a plugin instance.

    Order: a valid ``[plugin_state].persist_mode`` wins, including an explicit
    ``"off"``. Otherwise start from the instance default: ``__persist_mode__``
    (``NekoPluginBase`` defines it as ``"off"``, so ``__freeze_mode__`` is only
    read for objects without that attribute), else ``"off"``. When that default
    is ``"off"``, a valid legacy ``[plugin_checkpoint].freeze_mode`` still applies.

    An invalid instance default only logs a warning, and only when it is the
    value that takes effect: it keeps its current effect (not "auto", so no
    class-level auto persistence, yet not "off", so explicit method-level
    persist settings still apply).
    """
    from plugin.sdk.shared.storage.state import PluginStatePersistence

    valid_persist_modes = PluginStatePersistence.VALID_PERSIST_MODES
    persist_mode = getattr(instance, "__persist_mode__", None)
    if persist_mode is None:
        persist_mode = getattr(instance, "__freeze_mode__", "off")
    resolved = _resolve_configured_persist_mode(persist_mode, effective_cfg, valid_persist_modes, log)
    if resolved is persist_mode and persist_mode not in valid_persist_modes:
        log.warning(
            "[Plugin Process] Plugin {} declares an invalid class persist mode {!r}; expected one of: {}",
            plugin_id,
            persist_mode,
            ", ".join(valid_persist_modes),
        )
    return resolved


def _resolve_configured_persist_mode(
    persist_mode: Any,
    effective_cfg: object,
    valid_persist_modes: tuple[str, ...],
    log: Any,
) -> Any:
    """Apply [plugin_state] and the legacy [plugin_checkpoint] on top of the instance default."""
    if not isinstance(effective_cfg, dict):
        return persist_mode

    # New [plugin_state] settings; an explicit valid value is final.
    state_cfg = effective_cfg.get("plugin_state")
    if isinstance(state_cfg, dict):
        cfg_persist_mode = state_cfg.get("persist_mode")
        if cfg_persist_mode in valid_persist_modes:
            log.debug("[Plugin Process] persist_mode from effective config: {}", cfg_persist_mode)
            return cfg_persist_mode

    # Backward-compatible old [plugin_checkpoint] settings, only when
    # [plugin_state] left persist_mode unset or invalid.
    if persist_mode == "off":
        checkpoint_cfg = effective_cfg.get("plugin_checkpoint")
        if isinstance(checkpoint_cfg, dict):
            cfg_freeze_mode = checkpoint_cfg.get("freeze_mode")
            if cfg_freeze_mode in valid_persist_modes:
                log.debug("[Plugin Process] persist_mode from legacy plugin_checkpoint config: {}", cfg_freeze_mode)
                return cfg_freeze_mode
    return persist_mode


def _install_system_audit(
    plugin_id: str,
    config_path: Path,
    project_root: Path,
    permissions: Any,
    message_sender: Any,
    logger: Any,
    *,
    vendor_key: str | None = None,
) -> Any | None:
    """Record this process's own ``system.*`` uses (observe only, see system_audit).

    Installed before the plugin module is imported. A failure here leaves the
    plugin running without the records.
    """
    try:
        from types import SimpleNamespace

        from plugin.core import system_audit
        from plugin.logging_config import resolve_plugin_log_directory
        from plugin.sdk.shared.core.base_runtime import (
            resolve_plugin_shared_dir,
            resolve_plugin_storage_dir,
        )

        exempt_dirs = [
            resolve_plugin_storage_dir(SimpleNamespace(plugin_id=plugin_id)),
            resolve_plugin_shared_dir(plugin_id),
        ]
        own_files = None
        try:
            from plugin.logging_layout import plugin_log_service_name
            from utils.logging_layout import is_service_log_file

            # Only this plugin's own log files (with error copies and
            # rotations): the plugin log directory is shared by all plugins,
            # and the log root also holds the host's logs and the audit.
            service = plugin_log_service_name(plugin_id)
            own_files = (
                resolve_plugin_log_directory(log_subdir="plugin"),
                lambda name: is_service_log_file(name, service),
            )
        except Exception:
            pass  # no log directory known: its files are simply not exempt
        read_exempt_dirs: list[Path] = []
        try:
            ext_vendor_dir = _host_attr(
                "resolve_child_plugin_external_vendor_dir",
                resolve_child_plugin_external_vendor_dir,
            )(
                config_path,
                plugin_id=plugin_id,
                vendor_key=vendor_key,
            )
            if ext_vendor_dir is not None and ext_vendor_dir.is_dir():
                read_exempt_dirs.append(ext_vendor_dir)
        except Exception:
            pass  # no external vendor directory known: simply not exempt
        auditor = system_audit.SystemAuditor(
            plugin_dir=Path(config_path).parent,
            exempt_dirs=exempt_dirs,
            read_exempt_dirs=read_exempt_dirs,
            project_root=project_root,
            permissions=permissions,
            sender=message_sender.put_nowait,
            own_files=own_files,
        )
        return system_audit.install(auditor)
    except Exception as exc:
        logger.warning("[Plugin Process] system permission audit not installed: {}", type(exc).__name__)
        return None


def _close_system_audit(auditor: Any | None) -> None:
    """Send the records still queued while the uplink is open; never raises."""
    if auditor is None:
        return
    try:
        auditor.close()
    except Exception:
        pass  # shutting down: losing the last records must not stop the exit


def _plugin_process_runner(
    plugin_id: str,
    entry_point: str,
    config_path: Path,
    downlink_endpoint: str,
    uplink_endpoint: str,
    uplink_token: str = "",
    stop_event: Any | None = None,
    startup_options: dict[str, object] | None = None,
    *,
    message_uplink_endpoint: str,
    image_uplink_endpoint: str | None = None,
    model_gateway_options: dict[str, str] | None = None,
    service_options: dict[str, Any] | None = None,
) -> None:
    """Separate-process runner communicating with hosts through ZMQ."""
    uplink_token = str(uplink_token or "").strip()
    if not uplink_token:
        raise ValueError("Plugin child process requires an uplink token")

    # Store the process-level stop event.
    process_stop_event = stop_event
    startup_failure_policy = str((startup_options or {}).get("startup_failure") or "warn").strip().lower()
    
    # Initialize project-root discovery and logging.
    project_root = _host_attr("_find_project_root", _find_project_root)(config_path)
    logger = _host_attr("_setup_plugin_logger", _setup_plugin_logger)(plugin_id, project_root)
    
    # Fork inherited the host descriptor table; hooks already dropped HTTP sockets
    # (see _close_inherited_host_sockets above). Leave one observable trace here.
    released_sockets = _inherited_host_sockets_closed()
    if released_sockets:
        logger.info(
            "[Plugin Process] released {} host socket(s) inherited over fork",
            released_sockets,
        )
    
    # ── ZMQ child-side transport ─────────────────────────────────
    child_transport_kwargs: dict[str, object] = {
        "message_uplink_endpoint": message_uplink_endpoint,
    }
    if image_uplink_endpoint:
        child_transport_kwargs["image_uplink_endpoint"] = image_uplink_endpoint
    child_transport_cls = _host_attr("ChildTransport", ChildTransport)
    child_transport = child_transport_cls(
        downlink_endpoint,
        uplink_endpoint,
        uplink_token,
        **child_transport_kwargs,
    )
    res_sender = child_transport.channel_sender(CH_RES)
    status_sender = child_transport.channel_sender(CH_STS)
    message_sender = child_transport.channel_sender(CH_MSG)
    comm_sender = child_transport.channel_sender(CH_COMM)

    # Grants as the host sent them at launch. ctx.permissions adopts this copy
    # below; the audit hook reads it from before the plugin module is imported.
    from plugin.sdk.shared.permissions.runtime import PluginPermissions

    raw_vendor_key = (startup_options or {}).get("vendor_key")
    startup_vendor_key = (
        raw_vendor_key.strip()
        if isinstance(raw_vendor_key, str) and raw_vendor_key.strip()
        else None
    )

    launch_permissions = PluginPermissions(logger)
    initial_permissions = (startup_options or {}).get("permissions")
    if initial_permissions is not None:
        launch_permissions.apply(initial_permissions)
    system_auditor = _host_attr("_install_system_audit", _install_system_audit)(
        plugin_id,
        config_path,
        project_root,
        launch_permissions,
        message_sender,
        logger,
        vendor_key=startup_vendor_key,
    )
    ctx: Any = None

    def _stop_plugin_service() -> None:
        if ctx is None or not getattr(ctx, "_service_enabled", False):
            return
        inst = getattr(ctx, "_instance", None)
        svc = inst.__dict__.get("service") if inst is not None and hasattr(inst, "__dict__") else None
        stopper = getattr(svc, "_stop_managed_asgi", None)
        if callable(stopper):
            try:
                stopper()
            except Exception as exc:
                logger.debug("[Plugin Process] Service stop failed: {}", exc)

    try:
        _host_attr("_prepare_child_plugin_import_roots", _prepare_child_plugin_import_roots)(logger)
        _host_attr(
            "_prepare_child_current_plugin_import_root",
            _prepare_child_current_plugin_import_root,
        )(config_path, logger)
        _host_attr("_prepare_child_plugin_vendor_path", _prepare_child_plugin_vendor_path)(
            config_path,
            logger,
            plugin_id=plugin_id,
            vendor_key=startup_vendor_key,
        )
        try:
            BUILTIN_PLUGIN_CONFIG_ROOT = get_builtin_plugin_config_root()
            entry_point = normalize_plugin_entry_point(
                entry_point,
                config_path=config_path,
                builtin_plugin_root=BUILTIN_PLUGIN_CONFIG_ROOT,
            )
        except Exception as e:
            logger.debug("[Plugin Process] Failed to normalize entry point: {}", e)

        if str(project_root) not in sys.path:
            sys.path.insert(0, str(project_root))
            logger.info("[Plugin Process] Added project root to sys.path: {}", project_root)
        
        logger.info("[Plugin Process] Starting plugin '{}' from {}", plugin_id, entry_point)
        
        module_path, class_name = entry_point.split(":", 1)
        logger.debug("[Plugin Process] Importing module: {}", module_path)
        mod = _host_attr("_import_plugin_module", _import_plugin_module)(
            module_path, config_path, logger,
            source_only=(startup_options or {}).get("source_only") is True,
        )
        cls = getattr(mod, class_name)
        logger.debug("[Plugin Process] Class loaded: {}", cls.__name__)

        plugin_context_cls = _host_attr("PluginContext", PluginContext)
        ctx = plugin_context_cls(
            plugin_id=plugin_id,
            logger=logger,
            config_path=config_path,
            status_queue=status_sender,
            message_queue=message_sender,
            _plugin_comm_queue=comm_sender,
            _image_transport=child_transport,
            _entry_map=None,
            _instance=None,
            _model_gateway_base_url=(model_gateway_options or {}).get("base_url", ""),
            _model_gateway_token=(model_gateway_options or {}).get("token", ""),
            _service_enabled=bool((service_options or {}).get("enabled", False)),
            _service_websocket=bool((service_options or {}).get("websocket", False)),
            _service_token=str((service_options or {}).get("token", "") or ""),
            _service_host_base_url=str((service_options or {}).get("host_base_url", "") or ""),
            _service_public_path=str((service_options or {}).get("public_path", "") or ""),
            _service_permission_checks_disabled=bool(
                (service_options or {}).get("permission_checks_disabled", False)
            ),
        )
        # The context owns this instance's credential from now on.
        if model_gateway_options is not None:
            model_gateway_options.clear()
        if service_options is not None:
            service_options.clear()
        ctx._permissions = launch_permissions
        if initial_permissions is None:
            logger.warning(
                "[Plugin Process] no permission snapshot at launch; ctx.permissions reports "
                "enforced permissions as denied until the host sends one"
            )
        # Cleared until the downlink loop starts reading. Uploads launched by
        # timer / custom-event handlers before that point would have no reader
        # for their reply, so they wait here instead of timing out (Codex).
        ctx._downlink_ready = threading.Event()

        # Routers are composition units within ordinary plugins, never standalone plugin entry points.
        if isinstance(cls, type) and issubclass(cls, PluginRouter):
            logger.error(
                "[Plugin Process] Entry class '{}' is a PluginRouter subclass, not a NekoPluginBase. "
                "Mount the router from a normal plugin with include_router(). "
                "/ 入口类是 PluginRouter；请在普通插件中用 include_router() 挂载。"
                "/ エントリークラスは PluginRouter です。通常プラグインから include_router() でマウントしてください。"
                "Aborting process for plugin '{}'.",
                cls.__name__, plugin_id,
            )
            status_sender.put_nowait({
                "type": "plugin_status",
                "plugin_id": plugin_id,
                "status": "error",
                "error": f"Plugin '{plugin_id}' entry is a PluginRouter, not a NekoPluginBase. "
                         "Mount it from a normal plugin with include_router(). "
                         "/ 请在普通插件中用 include_router() 挂载。"
                         "/ 通常プラグインから include_router() でマウントしてください。",
            })
            _close_system_audit(system_auditor)
            try:
                ctx.close()
            except Exception as e:
                logger.debug("[Plugin Process] Context close failed after invalid router entry: {}", e)
            try:
                child_transport.close()
            except Exception:
                pass
            return

        # Host-SSoT: install the host-computed startup snapshot before cls(ctx)
        # so child plugins never read config files from disk directly and never
        # deadlock awaiting downlink RPCs during __init__.
        startup_opts = startup_options or {}
        initial_config = startup_opts.get("initial_config")
        initial_config_rev = startup_opts.get("initial_config_rev")
        initial_config_fp = startup_opts.get("initial_config_fingerprint")
        startup_config_fingerprint: str | None = (
            initial_config_fp
            if isinstance(initial_config_fp, str) and initial_config_fp
            else None
        )
        effective_cfg: dict[str, Any] = {}
        if isinstance(initial_config, Mapping):
            effective_cfg = copy.deepcopy(dict(initial_config))
            rev = (
                int(initial_config_rev)
                if isinstance(initial_config_rev, int)
                and not isinstance(initial_config_rev, bool)
                and initial_config_rev > 0
                else 1
            )
            apply_snapshot = getattr(ctx, "_apply_config_snapshot", None)
            if callable(apply_snapshot):
                apply_snapshot(
                    effective_cfg,
                    config_rev=rev,
                    allow_equal_rev=True,
                    notify=False,
                )
            else:
                ctx._effective_config = copy.deepcopy(effective_cfg)
                ctx._config_rev = rev
            if startup_config_fingerprint is None:
                from plugin.core.config_fingerprint import (
                    fingerprint_config,
                )

                startup_config_fingerprint = fingerprint_config(effective_cfg)

        instance = cls(ctx)

        freezable_keys = getattr(instance, "__freezable__", []) or []
        try:
            persist_mode = _resolve_persist_mode(instance, effective_cfg, plugin_id, logger)
        except Exception as e:
            # Keep startup alive on odd class values, as the inline resolution did.
            logger.warning("[Plugin Process] Could not resolve persist mode, using \"off\": {}", type(e).__name__)
            persist_mode = "off"

        # Mark restored frozen state for unfreeze lifecycle events.
        ctx._restored_from_freeze = False
        
        if freezable_keys:
            logger.debug("[Plugin Process] Freezable attributes: {}, mode: {}", freezable_keys, persist_mode)
            # Attempt restoring saved state if present.
            state_persistence = getattr(instance, "_state_persistence", None) or getattr(instance, "_freeze_checkpoint", None)
            if state_persistence:
                try:
                    def _unwrap_state_result(op_name: str, result_obj: object) -> object:
                        is_ok = getattr(result_obj, "is_ok", None)
                        if callable(is_ok):
                            if is_ok():
                                return getattr(result_obj, "value", None)
                            error_obj = getattr(result_obj, "error", None)
                            logger.warning(
                                "[Plugin Process] State persistence {} failed: {}",
                                op_name,
                                error_obj,
                            )
                            raise RuntimeError(f"state persistence {op_name} failed: {error_obj}")
                        return result_obj

                    has_saved_state_result = asyncio.run(state_persistence.has_saved_state())
                    has_saved_state = _unwrap_state_result("has_saved_state", has_saved_state_result)
                    if bool(has_saved_state):
                        logger.debug("[Plugin Process] Restoring saved state...")
                        load_result_obj = asyncio.run(state_persistence.load(instance))
                        load_result = _unwrap_state_result("load", load_result_obj)
                        if bool(load_result):
                            clear_result_obj = asyncio.run(state_persistence.clear())  # Clear after restoration.
                            clear_result = _unwrap_state_result("clear", clear_result_obj)
                            if not bool(clear_result):
                                raise RuntimeError("state persistence clear returned falsy result")
                            ctx._restored_from_freeze = True  # Mark restored from freeze.
                except Exception as e:
                    logger.warning("[Plugin Process] Failed to restore saved state: {}", e)
        
        def _should_persist(method) -> bool:
            """Determine whether state should persist."""
            if not freezable_keys or persist_mode == "off":
                return False
            # Check method-level persist settings.
            method_persist = getattr(method, PERSIST_ATTR, None)
            if method_persist is not None:
                return method_persist  # Explicit method setting.
            # Follow class-level settings.
            return persist_mode == "auto"

        entry_map: Dict[str, Any] = {}
        entry_meta_map: Dict[str, Any] = {}  # Store EventMeta for custom settings such as timeout.
        events_by_type: Dict[str, Dict[str, Any]] = {}
        ui_context_map: Dict[str, Any] = {}

        def _get_ui_context_meta(member: Any) -> dict[str, Any] | None:
            candidates: list[Any] = [member]
            if hasattr(member, "__func__"):
                candidates.append(member.__func__)
            current = getattr(member, "__wrapped__", None)
            seen: set[int] = set()
            while current is not None and id(current) not in seen:
                seen.add(id(current))
                candidates.append(current)
                if hasattr(current, "__func__"):
                    candidates.append(current.__func__)
                current = getattr(current, "__wrapped__", None)
            for candidate in candidates:
                meta = getattr(candidate, UI_CONTEXT_META_ATTR, None)
                if isinstance(meta, dict):
                    return dict(meta)
            return None

        def _rebuild_ui_context_map() -> None:
            ui_context_map.clear()
            for _name, member in _iter_plugin_methods(instance):
                meta = _get_ui_context_meta(member)
                if not meta:
                    continue
                context_id = str(meta.get("id") or "main").strip() or "main"
                ui_context_map[context_id] = member

        def _serialize_ui_context_result(result: Any) -> Dict[str, Any]:
            schema: Dict[str, Any] | None = None
            data: Any
            model_dump = getattr(result, "model_dump", None)
            if callable(model_dump):
                # normalize_structured_data already handles model_dump mode fallback for handwritten
                # implementations lacking mode, recursively flattening Mapping/dataclass/tuple
                # into primitives. Do not duplicate it.
                data = normalize_structured_data(result)
                schema = model_schema_from_type(type(result))
            elif isinstance(result, (dict, list)):
                data = normalize_structured_data(result)
            else:
                data = {"value": normalize_structured_data(result)}
            # Normalize to JSON-safe values in children: results first cross pickle to parents, then
            # FastAPI responses. Locks/sockets/async generators prevent the entire response,
            # including action whitelists, from sending, leaving parents waiting until timeout.
            # Custom classes unavailable to parent imports also fail pickle.loads. Failing here
            # becomes ordinary context_error at callers, symmetric with provider exceptions.
            data = json.loads(
                json.dumps(_sanitize_json_value(data), default=str, ensure_ascii=False, allow_nan=False)
            )
            if schema is not None:
                schema = json.loads(
                    json.dumps(_sanitize_json_value(schema), default=str, ensure_ascii=False, allow_nan=False)
                )
            return {"state": data, "state_schema": schema}

        def _get_ui_action_meta(member: Any) -> dict[str, Any] | None:
            candidates: list[Any] = [member]
            if hasattr(member, "__func__"):
                candidates.append(member.__func__)
            current = getattr(member, "__wrapped__", None)
            seen: set[int] = set()
            while current is not None and id(current) not in seen:
                seen.add(id(current))
                candidates.append(current)
                if hasattr(current, "__func__"):
                    candidates.append(current.__func__)
                current = getattr(current, "__wrapped__", None)
            for candidate in candidates:
                meta = getattr(candidate, UI_ACTION_META_ATTR, None)
                if isinstance(meta, dict):
                    return dict(meta)
            return None

        def _collect_ui_actions() -> list[dict[str, Any]]:
            actions: list[dict[str, Any]] = []
            for entry_id, handler in entry_map.items():
                # Per-entry tolerance: invalid metadata drops only that action,
                # not the entire authorization whitelist, which makes every panel button return 403.
                try:
                    entry_meta = entry_meta_map.get(entry_id)
                    if (getattr(entry_meta, "event_type", None) or "plugin_entry") != "plugin_entry":
                        continue
                    ui_meta = _get_ui_action_meta(handler)
                    if not ui_meta:
                        continue
                    action_id = str(ui_meta.get("id") or entry_id)
                    raw_schema = getattr(entry_meta, "input_schema", None)
                    actions.append({
                        "id": action_id,
                        "entry_id": entry_id,
                        "label": ui_meta.get("label") or getattr(entry_meta, "name", entry_id),
                        "description": getattr(entry_meta, "description", ""),
                        # Plugin-written input_schema may be nonmapping, e.g. strings.
                        "input_schema": dict(raw_schema) if isinstance(raw_schema, dict) else {},
                        "icon": ui_meta.get("icon"),
                        "tone": ui_meta.get("tone") or "default",
                        "group": ui_meta.get("group"),
                        "order": int(ui_meta.get("order") or 0),
                        "confirm": ui_meta.get("confirm") or False,
                        "refresh_context": bool(ui_meta.get("refresh_context", True)),
                    })
                except Exception:
                    logger.exception("Skipping malformed UI action metadata for entry '{}'", entry_id)
            actions.sort(key=lambda item: (str(item.get("group") or ""), int(item.get("order") or 0), str(item.get("label") or item.get("id"))))
            # Plugin-written label/confirm can be arbitrary objects. Responses cross pickle then HTTP;
            # flattening here ensures whitelist responses remain transferable.
            # Normalize first: confirm declares Mapping, and passing nondict Mapping directly to
            # json.dumps would let default=str turn it into
            # a useless string.
            return json.loads(
                json.dumps(
                    _sanitize_json_value(normalize_structured_data(actions)),
                    default=str,
                    ensure_ascii=False,
                    allow_nan=False,
                )
            )

        def _rebuild_entry_map() -> None:
            """Rebuild entry_map and events_by_type."""
            new_entries, new_metadata, new_events = _collect_entry_tables(instance)
            entry_map.clear()
            entry_map.update(new_entries)
            entry_meta_map.clear()
            entry_meta_map.update(new_metadata)
            events_by_type.clear()
            events_by_type.update(new_events)
            ctx._entry_map = entry_map

        # The components generation the maps reflect, read before the snapshot:
        # a change made while it is taken leaves the recorded value behind, so
        # the first call rebuilds (same order as EntryExecutor._resolve). The
        # executor is built after on_startup, which may change components again.
        initial_maps_generation = getattr(instance, "_components_generation", None)
        initial_map, initial_meta_map, initial_events = _initial_entry_tables(instance, logger)
        entry_map.update(initial_map)
        entry_meta_map.update(initial_meta_map)
        events_by_type.update(initial_events)
        
        ctx._entry_map = entry_map
        ctx._instance = instance
        _rebuild_ui_context_map()
        if ui_context_map:
            logger.info("Plugin UI contexts collected: {}", list(ui_context_map.keys()))

        _pending_downlink: list[tuple[str, dict]] = []

        async def _route_response(msg: Any) -> None:
            if not ctx._dispatch_rpc_response(msg):
                logger.warning("Unknown plugin RPC response type")

        async def _lifecycle_downlink_pump(stop_event: asyncio.Event) -> None:
            poll_ms = max(1, int(get_queue_get_timeout() * 1000))
            while not stop_event.is_set():
                result = await child_transport.recv_downlink(timeout_ms=poll_ms)
                if result is None:
                    continue
                ch, msg = result
                if ch == CH_RESP:
                    await _route_response(msg)
                    continue
                if isinstance(msg, dict):
                    _pending_downlink.append((ch, msg))

        async def _run_with_downlink(awaitable: Any) -> Any:
            # Lifecycle callbacks may await host replies while the ordinary
            # command reader is paused. Defer commands to preserve their order;
            # even a queued STOP must not cut off the shutdown callback's replies.
            stop_event = asyncio.Event()
            pump_task = asyncio.create_task(_lifecycle_downlink_pump(stop_event), name="lifecycle-downlink-pump")
            pump_scope_fn = getattr(ctx, "_downlink_pump_scope", None)
            try:
                if callable(pump_scope_fn):
                    with pump_scope_fn():
                        return await awaitable
                return await awaitable
            finally:
                stop_event.set()
                pump_task.cancel()
                try:
                    await pump_task
                except asyncio.CancelledError:
                    pass

        # Lifecycle: startup.
        lifecycle_events = events_by_type.get("lifecycle", {})

        def _resolve_startup_config_fingerprint() -> str | None:
            current_cfg: dict[str, Any] | None = None
            get_copy = getattr(ctx, "get_effective_config_copy", None)
            if callable(get_copy):
                candidate = get_copy()
                if isinstance(candidate, Mapping):
                    current_cfg = copy.deepcopy(dict(candidate))
            else:
                lock = getattr(ctx, "_config_lock", None)
                if lock is not None:
                    with lock:
                        eff = getattr(ctx, "_effective_config", None)
                        if isinstance(eff, Mapping):
                            current_cfg = copy.deepcopy(dict(eff))
                else:
                    eff = getattr(ctx, "_effective_config", None)
                    if isinstance(eff, Mapping):
                        current_cfg = copy.deepcopy(dict(eff))
            if current_cfg is not None:
                from plugin.core.config_fingerprint import (
                    fingerprint_config,
                )

                return fingerprint_config(current_cfg)
            return startup_config_fingerprint

        def _send_startup_result(startup_error: str | None) -> None:
            try:
                startup_success = startup_error is None
                startup_data: dict[str, Any] = {
                    "status": "ready" if startup_success else "failed",
                }
                effective_fp = _resolve_startup_config_fingerprint()
                if effective_fp:
                    startup_data["config_fingerprint"] = effective_fp
                if startup_success and ctx._service_enabled:
                    svc = (
                        instance.__dict__.get("service")
                        if hasattr(instance, "__dict__")
                        else None
                    )
                    bound_port = getattr(svc, "local_port", None)
                    if (
                        isinstance(bound_port, int)
                        and not isinstance(bound_port, bool)
                        and 1 <= bound_port <= 65535
                    ):
                        startup_data["service_port"] = bound_port
                if startup_error is not None:
                    startup_data["startup_error"] = startup_error
                res_sender.put(
                    {
                        "req_id": STARTUP_RESULT_REQ_ID,
                        "success": startup_success,
                        "data": startup_data,
                        "error": startup_error,
                    },
                    timeout=10.0,
                )
            except Exception:
                logger.exception("[Plugin Process] Failed to send startup result")

        run_with_model_cleanup = _host_attr(
            "_run_with_model_client_cleanup",
            _run_with_model_client_cleanup,
        )
        threading_mod = _host_attr("threading", threading)

        startup_fn = lifecycle_events.get("startup")
        startup_error: str | None = None
        if startup_fn:
            try:
                with ctx._handler_scope("lifecycle.startup"):
                    asyncio.run(run_with_model_cleanup(ctx, _run_with_downlink(startup_fn())))
            except (KeyboardInterrupt, SystemExit):
                # Propagate system-level interruptions directly.
                raise
            except Exception as e:
                error_msg = f"Error in lifecycle.startup: {str(e)}"
                logger.exception(error_msg)
                startup_error = error_msg
                # Record errors without aborting process startup.
                # Fatal startup failures may raise PluginLifecycleError here.
        
        # Lifecycle: unfreeze when restored from frozen state.
        # Determine frozen restoration by checking restored state.
        _restored_from_freeze = False
        if freezable_keys:
            state_persistence = getattr(instance, "_state_persistence", None) or getattr(instance, "_freeze_checkpoint", None)
            # Check ctx restoration flags set by restore logic.
            _restored_from_freeze = getattr(ctx, "_restored_from_freeze", False)
        
        unfreeze_fn = lifecycle_events.get("unfreeze")
        if unfreeze_fn and _restored_from_freeze:
            try:
                logger.info("[Plugin Process] Executing unfreeze lifecycle (restored from frozen state)...")
                with ctx._handler_scope("lifecycle.unfreeze"):
                    asyncio.run(run_with_model_cleanup(ctx, _run_with_downlink(unfreeze_fn())))
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as e:
                error_msg = f"Error in lifecycle.unfreeze: {str(e)}"
                logger.exception(error_msg)

        if startup_error is None and ctx._service_enabled:
            svc = getattr(instance, "service", None)
            starter = getattr(svc, "_start_managed_asgi_if_declared", None)
            if callable(starter):
                try:
                    with ctx._handler_scope("service.asgi"):
                        asyncio.run(run_with_model_cleanup(ctx, _run_with_downlink(starter())))
                except (KeyboardInterrupt, SystemExit):
                    raise
                except Exception as e:
                    error_msg = f"Error starting plugin service: {str(e)}"
                    logger.exception(error_msg)
                    startup_error = error_msg

        ctx._service_startup_ok = startup_error is None
        _send_startup_result(startup_error)
        if startup_error is not None and startup_failure_policy == "fail":
            logger.info("[Plugin Process] Startup failed with policy='fail'; skipping auto-start work")
            _stop_plugin_service()
            _close_system_audit(system_auditor)
            try:
                ctx.close()
            except Exception as e:
                logger.debug("[Plugin Process] Context close failed after startup failure: {}", e)
            try:
                child_transport.close()
            except Exception:
                pass
            return

        # Scheduled tasks: timer auto_start interval.
        def _run_timer_interval(fn, interval_seconds: int, fn_name: str, stop_event: threading.Event):
            while not stop_event.is_set():
                try:
                    with ctx._handler_scope(f"timer.{fn_name}"):
                        asyncio.run(run_with_model_cleanup(ctx, fn()))
                except (KeyboardInterrupt, SystemExit):
                    # System-level interruptions stop scheduled tasks.
                    logger.info("Timer '{}' interrupted, stopping", fn_name)
                    break
                except Exception:
                    logger.exception("Timer '{}' failed", fn_name)
                    # Individual scheduled-task failures must not break the loop.
                stop_event.wait(interval_seconds)

        timer_events = events_by_type.get("timer", {})
        timer_stop_events: list[threading.Event] = []
        for eid, fn in timer_events.items():
            meta = getattr(fn, EVENT_META_ATTR, None)
            if not meta or not getattr(meta, "auto_start", False):
                continue
            mode = getattr(meta, "extra", {}).get("mode")
            if mode == "interval":
                seconds = getattr(meta, "extra", {}).get("seconds", 0)
                if seconds > 0:
                    timer_stop_event = threading_mod.Event()
                    timer_stop_events.append(timer_stop_event)
                    t = threading_mod.Thread(
                        target=_run_timer_interval,
                        args=(fn, seconds, eid, timer_stop_event),
                        daemon=True,
                    )
                    t.start()
                    logger.info("Started timer '{}' every {}s", eid, seconds)

        # Handle custom events with automatic startup.
        def _run_custom_event_auto(fn, fn_name: str, event_type: str):
            """Run autostart custom events."""
            try:
                with ctx._handler_scope(f"{event_type}.{fn_name}"):
                    asyncio.run(run_with_model_cleanup(ctx, fn()))
            except (KeyboardInterrupt, SystemExit):
                logger.info("Custom event '{}' (type: {}) interrupted", fn_name, event_type)
            except Exception:
                logger.exception("Custom event '{}' (type: {}) failed", fn_name, event_type)

        # Scan every custom event type.
        for event_type, events in events_by_type.items():
            if event_type in ("plugin_entry", "lifecycle", "message", "timer"):
                continue  # Skip standard types.
            
            # Custom event type.
            logger.info("Found custom event type: {} with {} handlers", event_type, len(events))
            for eid, fn in events.items():
                meta = getattr(fn, EVENT_META_ATTR, None)
                if not meta:
                    continue
                
                # Process autostart custom events.
                if getattr(meta, "auto_start", False):
                    trigger_method = getattr(meta, "extra", {}).get("trigger_method", "auto")
                    if trigger_method == "auto":
                        # Start in a separate thread.
                        t = threading_mod.Thread(
                            target=_run_custom_event_auto,
                            args=(fn, eid, event_type),
                            daemon=True,
                        )
                        t.start()
                        logger.info("Started auto custom event '{}' (type: {})", eid, event_type)

        # ────────────────────────────────────────────────────
        #  Async command loop  (replaces the old sync while-loop)
        # ────────────────────────────────────────────────────


        async def _save_plugin_state(reason: str) -> None:
            await _persist_plugin_state(instance, freezable_keys, reason, log=logger)

        # run_id → asyncio.Task – used by CANCEL_RUN to propagate cancellation
        _run_tasks: Dict[str, asyncio.Task] = {}

        executor = EntryExecutor(
            plugin_id=plugin_id, context=ctx, instance=instance, entries=entry_map,
            metadata=entry_meta_map, events=events_by_type, default_timeout=get_plugin_trigger_timeout(),
            refresh=_rebuild_entry_map, should_persist=_should_persist, persist=_save_plugin_state, logger=logger,
            maps_generation=initial_maps_generation,
            manifest_entry_ids=(startup_options or {}).get("manifest_entry_ids"),
        )

        async def _execute_command(msg: dict):
            logger.info("[Plugin Process] {} entry={} req_id={}", msg.get("type"),
                        msg.get("event_id") or msg.get("entry_id"), msg.get("req_id"))
            # Host-built call-chain view for ctx.call_chain; covers function,
            # router and dynamic entries alike since all run through the executor.
            with call_chain_scope(plugin_id, msg.get("_call_chain")):
                ret = await execute_entry_command(executor, msg)
            try:
                await asyncio.to_thread(res_sender.put, ret, timeout=10.0)
            except Exception:
                logger.exception("Failed to send response for req_id={}", msg.get("req_id"))

        async def _handle_trigger(msg: dict):
            await _execute_command(msg)

        async def _handle_trigger_custom(msg: dict):
            await _execute_command(msg)

        async def _handle_ui_context(msg: dict):
            req_id = msg.get("req_id", "unknown")
            context_id = str(msg.get("context_id") or "main")
            ret = {"req_id": req_id, "success": False, "data": None, "error": None}
            # Bind outside try so fallback/finally can use it after any later failure.
            actions: list[dict[str, Any]] = []
            context_payload: Dict[str, Any] = {"state": {}, "state_schema": None}
            context_error: str | None = None
            try:
                # Derive actions only from @ui.action decorator metadata, never invoking plugin providers.
                # Keep independent of plugin-written @ui.context: missing/failed/timed-out providers
                # must not hide api.call authorization whitelists, or every panel button
                # returns 500 unrelated to the actual cause.
                actions = _collect_ui_actions()
                if context_id == "__chat_card__":
                    # Card buttons need the UI-action list, not a panel's state provider.
                    ret.update(success=True, data={"state": {}, "actions": actions})
                    return
                provider_budget = _ui_context_provider_budget(msg.get("timeout"))
                # The caller's clock started when it sent the request, not when this process read
                # it: a busy process reads late, and that wait must come out of the provider's share.
                deadline = request_deadline(msg, None)
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    provider_budget = (
                        min(provider_budget, _ui_context_provider_budget(remaining))
                        if remaining >= _UI_CONTEXT_MIN_SENSIBLE_BUDGET
                        else 0.0
                    )

                provider = ui_context_map.get(context_id)
                if provider is None:
                    # rebuild uses inspect.getmembers on plugin instances, potentially triggering
                    # failing __getattr__/properties. Treat failure as provider absence,
                    # preserving already computed whitelists.
                    try:
                        _rebuild_ui_context_map()
                    except Exception:
                        logger.exception("Failed to rebuild UI context map for '{}'", context_id)
                    provider = ui_context_map.get(context_id)

                if provider is None:
                    context_error = f"UI context '{context_id}' not found"
                    logger.warning(
                        "UI context '{}' not found; serving actions without state", context_id,
                    )
                else:
                    try:
                        result = provider()
                        completed = True
                        if inspect.isawaitable(result):
                            completed, result = await _await_within_budget(result, provider_budget)
                        if completed:
                            context_payload = _serialize_ui_context_result(result)
                        else:
                            logger.warning(
                                "UI context '{}' timed out after {}s", context_id, provider_budget,
                            )
                            context_error = (
                                f"UI context '{context_id}' timed out after {provider_budget}s"
                            )
                    except Exception as e:
                        logger.exception("Failed to execute UI context '{}'", context_id)
                        context_error = str(e) or type(e).__name__

                ret["success"] = True
                ret["data"] = {
                    **context_payload,
                    "actions": actions,
                    "context_error": context_error,
                }
            except Exception as e:
                logger.exception("Failed to build UI context '{}'", context_id)
                reason = str(e) or type(e).__name__
                if actions:
                    # Keep computed whitelists so panels remain usable; report causes as warnings.
                    ret["success"] = True
                    ret["data"] = {
                        "state": {},
                        "state_schema": None,
                        "actions": actions,
                        "context_error": reason,
                    }
                else:
                    # Fail only when no actions exist; sending an empty whitelist makes every
                    # button return 403, harder to diagnose than 500.
                    ret["error"] = reason
            finally:
                try:
                    res_sender.put(ret, timeout=10.0)
                except Exception:
                    logger.exception("Failed to send UI context response for req_id={}", req_id)

        async def _async_command_loop():
            poll_ms = max(1, int(get_queue_get_timeout() * 1000))
            on_command_loop_start = getattr(instance, "_on_command_loop_start", None)
            if callable(on_command_loop_start):
                try:
                    with ctx._handler_scope("lifecycle.command_loop_start"):
                        result = on_command_loop_start()
                        if inspect.isawaitable(result):
                            await result
                except Exception:
                    logger.exception("[Plugin Process] _on_command_loop_start failed")

            # Downlink is live from here: everything below reads replies. Set
            # AFTER _on_command_loop_start, because that hook can await for an
            # arbitrary time and uploads launched during it would still have no
            # reader. Timer and custom-event threads started earlier block on
            # this instead of sending into a void (Codex).
            try:
                ctx._downlink_ready.set()
                from plugin.core.bus.rev import notify_receiver_ready

                notify_receiver_ready()
            except Exception:
                logger.exception("[Plugin Process] failed to mark downlink ready")

            while True:
                try:
                    if process_stop_event is not None and process_stop_event.is_set():
                        break
                except Exception:
                    pass

                try:
                    if _pending_downlink:
                        result = _pending_downlink.pop(0)
                    else:
                        result = await child_transport.recv_downlink(timeout_ms=poll_ms)
                except asyncio.CancelledError:
                    logger.info("[Plugin Process] Command loop cancelled, shutting down")
                    break
                if result is None:
                    continue
                ch, msg = result

                # Plugin-to-plugin responses arrive on the downlink tagged CH_RESP
                if ch == CH_RESP:
                    await _route_response(msg)
                    continue

                if ch != CH_CMD or not isinstance(msg, dict):
                    continue
                msg_type = msg.get("type")
                if not msg_type:
                    continue

                # ── STOP ──
                if msg_type == "STOP":
                    break

                # ── CANCEL_RUN ──
                if msg_type == "CANCEL_RUN":
                    run_id = _resolve_cancel_run_id(msg)
                    task = _run_tasks.get(run_id) if run_id else None
                    if task and not task.done():
                        task.cancel()
                        logger.info("[Plugin Process] Cancel sent for run_id={}", run_id)
                    continue

                # ── FREEZE ──
                if msg_type == "FREEZE":
                    req_id = msg.get("req_id", "unknown")
                    logger.info("[Plugin Process] FREEZE req_id={}", req_id)
                    ctx._image_uploads_blocked = True
                    ret = {"req_id": req_id, "success": False, "data": None, "error": None}
                    try:
                        freeze_fn = lifecycle_events.get("freeze")
                        if freeze_fn:
                            with ctx._handler_scope("lifecycle.freeze"):
                                await _run_with_downlink(freeze_fn())
                        if freezable_keys:
                            await _save_plugin_state("freeze")
                        ret["success"] = True
                        ret["data"] = {"frozen": True, "freezable_keys": freezable_keys}
                    except Exception as e:
                        logger.exception("[Plugin Process] Freeze failed")
                        ret["error"] = str(e)
                    res_sender.put(ret, timeout=10.0)
                    if ret["success"]:
                        break
                    ctx._image_uploads_blocked = False
                    continue

                # ── BUS_CHANGE ──
                if msg_type == "BUS_CHANGE":
                    try:
                        dispatch_bus_change(
                            sub_id=str(msg.get("sub_id") or ""),
                            bus=str(msg.get("bus") or ""),
                            op=str(msg.get("op") or ""),
                            delta=msg.get("delta") if isinstance(msg.get("delta"), dict) else None,
                        )
                    except Exception as e:
                        logger.debug("Failed to dispatch bus change: {}", e)
                    continue

                # ── PERMISSIONS_UPDATE ──
                if msg_type == PERMISSIONS_UPDATE:
                    try:
                        with ctx._handler_scope("lifecycle.permissions_update"):
                            accepted = ctx.permissions.apply(msg)
                        if accepted:
                            checks_off = msg.get("checks_disabled")
                            if isinstance(checks_off, bool):
                                ctx._service_permission_checks_disabled = checks_off
                            if ctx._service_enabled:
                                svc = getattr(instance, "service", None)
                                sync_fn = getattr(svc, "_sync_permission_state", None)
                                if callable(sync_fn):
                                    await _run_with_downlink(sync_fn())
                    except Exception:
                        logger.exception("[Plugin Process] failed to apply permission update")
                    continue

                # ── CONFIG_UPDATE ──
                if msg_type == "CONFIG_UPDATE":
                    # Preserve the image-upload gate during config changes.
                    # Control replies still drain, but business commands wait
                    # until the update and its callbacks have completed.
                    ctx._downlink_ready.clear()
                    try:
                        await _run_with_downlink(_call_handle_config_update_command(
                            msg=msg, ctx=ctx, events_by_type=events_by_type,
                            plugin_id=plugin_id, res_sender=res_sender,
                            logger=logger,
                        ))
                    finally:
                        ctx._downlink_ready.set()
                    continue

                # ── TRIGGER_CUSTOM ──
                if msg_type == "TRIGGER_CUSTOM":
                    req_id = str(msg.get("req_id") or uuid.uuid4())
                    task_key = f"custom:{req_id}"
                    task = asyncio.create_task(_handle_trigger_custom(msg))
                    _run_tasks[task_key] = task
                    task.add_done_callback(lambda _t, key=task_key: _run_tasks.pop(key, None))
                    continue

                # ── UI_CONTEXT ──
                if msg_type == "UI_CONTEXT":
                    req_id = str(msg.get("req_id") or uuid.uuid4())
                    task_key = f"ui_context:{req_id}"
                    task = asyncio.create_task(_handle_ui_context(msg))
                    _run_tasks[task_key] = task
                    task.add_done_callback(lambda _t, key=task_key: _run_tasks.pop(key, None))
                    continue

                # ── TRIGGER ──
                if msg_type == "TRIGGER":
                    task = asyncio.create_task(_handle_trigger(msg))
                    # Register every trigger so shutdown cancels it before the
                    # model clients close; only run_id keys are cancellable by CANCEL_RUN.
                    task_key = _resolve_trigger_task_key(msg)
                    _run_tasks[task_key] = task
                    task.add_done_callback(
                        lambda _t, key=task_key: _run_tasks.pop(key, None) if _run_tasks.get(key) is _t else None
                    )
                    continue

        async def _command_loop_with_cleanup():
            try:
                await _async_command_loop()
            finally:
                # Also clean up when transport/handler dispatch raises. Close
                # model clients only after their request tasks have unwound.
                tasks = list(_run_tasks.values())
                for task in tasks:
                    if not task.done():
                        task.cancel()
                if tasks:
                    await asyncio.gather(*tasks, return_exceptions=True)
                    _run_tasks.clear()

        asyncio.run(run_with_model_cleanup(ctx, _command_loop_with_cleanup()))

        # Best-effort shutdown lifecycle and stop all scheduled tasks.
        try:
            for ev in timer_stop_events:
                try:
                    ev.set()
                except Exception:
                    pass
        except Exception:
            pass

        _stop_plugin_service()

        shutdown_fn = lifecycle_events.get("shutdown")
        if shutdown_fn:
            try:
                with ctx._handler_scope("lifecycle.shutdown"):
                    result = shutdown_fn()
                    if asyncio.iscoroutine(result):
                        asyncio.run(run_with_model_cleanup(ctx, _run_with_downlink(result)))
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception as e:
                logger.exception("Error in lifecycle.shutdown: {}", e)

        _close_system_audit(system_auditor)
        try:
            ctx.close()
        except Exception as e:
            logger.debug("[Plugin Process] Context close failed during shutdown: {}", e)

        child_transport.close()

    except (KeyboardInterrupt, SystemExit):
        logger.info("Plugin process {} interrupted", plugin_id)
        try:
            for ev in timer_stop_events:
                try:
                    ev.set()
                except Exception:
                    pass
        except Exception:
            pass
        _stop_plugin_service()
        try:
            shutdown_fn = lifecycle_events.get("shutdown")
            if shutdown_fn:
                with ctx._handler_scope("lifecycle.shutdown"):
                    result = shutdown_fn()
                    if asyncio.iscoroutine(result):
                        asyncio.run(run_with_model_cleanup(ctx, _run_with_downlink(result)))
        except BaseException:
            pass
        _close_system_audit(system_auditor)
        try:
            ctx.close()
        except Exception:
            pass
        try:
            child_transport.close()
        except Exception:
            pass
    except Exception as e:
        # Process crash: record details.
        logger.exception("Plugin process {} crashed", plugin_id)
        _stop_plugin_service()
        _close_system_audit(system_auditor)
        # Try reporting errors through the result queue.
        try:
            res_sender.put({
                "req_id": "CRASH",
                "success": False,
                "data": None,
                "error": f"Process crashed: {str(e)}"
            }, timeout=10.0)
            res_sender.put({
                "req_id": STARTUP_RESULT_REQ_ID,
                "success": False,
                "data": None,
                "error": f"Process crashed: {str(e)}"
            }, timeout=10.0)
        except Exception:
            pass  # If queues also failed, abandon reporting.
        raise  # Reraise so the process exits.



_ORIGINAL_HOST_BINDINGS.update({
    "__file__": __file__,
    "ChildTransport": ChildTransport,
    "PluginContext": PluginContext,
    "_find_project_root": _find_project_root,
    "_handle_config_update_command": _handle_config_update_command,
    "_import_plugin_module": _import_plugin_module,
    "_install_system_audit": _install_system_audit,
    "_prepare_child_current_plugin_import_root": _prepare_child_current_plugin_import_root,
    "_prepare_child_plugin_import_roots": _prepare_child_plugin_import_roots,
    "_prepare_child_plugin_vendor_path": _prepare_child_plugin_vendor_path,
    "_run_with_model_client_cleanup": _run_with_model_client_cleanup,
    "_setup_plugin_logger": _setup_plugin_logger,
    "resolve_child_plugin_external_vendor_dir": resolve_child_plugin_external_vendor_dir,
    "threading": threading,
})
