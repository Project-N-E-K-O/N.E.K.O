from __future__ import annotations

import asyncio
import threading
from collections import Counter
try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    import tomli as tomllib  # type: ignore[no-redef]
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Mapping

from plugin.core.dependency import _topological_sort_plugins
from plugin.core.entry_points import describe_plugin_entry_directory_mismatch
from plugin.core.registry import (
    PluginContext,
    _build_plugin_meta,
    _check_plugin_dependency,
    _extract_entries_preview,
    _extract_plugin_service_config,
    _overlay_entry_declaration,
    _extract_plugin_ui_config,
    _find_missing_python_requirements,
    _parse_single_plugin_config,
    is_builtin_plugin_dir,
    missing_dependencies_error_type,
    _prepare_plugin_import_roots,
    _resolve_plugin_id_conflict,
    register_plugin,
)
from plugin.server.application.plugin_lock_dependencies import (
    dependencies_pending as lock_dependencies_pending,
    resolve_effective_vendor_dir,
)
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.infrastructure.runtime_overrides import (
    RuntimeOverridePersistenceError,
    runtime_override_key,
    separate_conflicting_preferences,
)
from plugin.server.infrastructure.autostart_approvals import (
    clear_autostart_pending,
    is_autostart_approved,
    mark_autostart_pending,
)
from plugin.server.infrastructure.packaged_metadata import (
    PLACEHOLDER_INPUT_SCHEMA,
    PackagedPluginMetadata,
    entries_config_digest,
    read_packaged_metadata,
)
from plugin.core.state import state
from plugin.logging_config import get_logger
from plugin.utils.path_resolution import PathResolutionCache, canonical_read_path
from plugin.server.domain.errors import ServerDomainError
from plugin.server.domain.normalization import is_valid_plugin_id
from plugin.settings import BUILTIN_PLUGIN_CONFIG_ROOT, PLUGIN_CONFIG_ROOTS
from plugin.server.application.plugins.operation_lock import (
    _HeldPluginOperationLock,
    _operation_lock_is_held_by_current_task,
    serialized_plugin_operation,
)
from plugin.server.application.plugins.project_sources import (
    PROJECT_SOURCE,
    ProjectSource,
    list_project_sources_sync,
    project_source_dir,
)

logger = get_logger("server.application.plugins.registry")

_MANAGED_META_KEYS = {
    "project_id",
    "source_dir",
    "id",
    "name",
    "type",
    "plugin_type",
    "description",
    "short_description",
    "keywords",
    "passive",
    "version",
    "sdk_version",
    "sdk_recommended",
    "sdk_supported",
    "sdk_untested",
    "sdk_conflicts",
    "input_schema",
    "author",
    "dependencies",
    "i18n",
    "plugin_ui",
    "toolbar",
    "service",
    "config_path",
    "entry_point",
    "runtime_enabled",
    "runtime_override_key",
    "runtime_override_conflicting",
    "runtime_auto_start",
    "runtime_activation",
    "runtime_idle_freeze_seconds",
    "runtime_timeout",
    "runtime_load_state",
    "runtime_load_error_type",
    "runtime_load_error_message",
    "runtime_load_error_phase",
    "entries_preview",
    "adapter_mode",
    "runtime_source_missing",
    "source",
    "effective_source",
    "builtin_version",
    "shadowed_builtin_path",
}


@dataclass(slots=True)
class PluginDiscoveryRecord:
    plugin_id: str
    original_plugin_id: str
    config_path: Path
    entry_point: str
    plugin_type: str
    enabled: bool
    auto_start: bool
    meta_payload: dict[str, object]


@dataclass(slots=True)
class PluginDiscoveryFailure:
    plugin_id: str | None
    config_path: Path
    error: str
    error_code: str | None = None


@dataclass(slots=True)
class PluginDiscoverySnapshot:
    records: list[PluginDiscoveryRecord]
    failures: list[PluginDiscoveryFailure]
    config_paths: set[Path]
    shadowed: list[PluginDiscoveryRecord]


def _get_registered_plugin_snapshot_sync() -> dict[str, dict[str, object]]:
    with state.acquire_plugins_read_lock():
        snapshot: dict[str, dict[str, object]] = {}
        for plugin_id, meta in state.plugins.items():
            if isinstance(plugin_id, str) and isinstance(meta, dict):
                snapshot[plugin_id] = dict(meta)
        return snapshot


def _list_running_plugin_ids_sync() -> set[str]:
    running: set[str] = set()
    with state.acquire_plugin_hosts_read_lock():
        for plugin_id, host_obj in state.plugin_hosts.items():
            if not isinstance(plugin_id, str):
                continue
            try:
                if hasattr(host_obj, "is_alive") and host_obj.is_alive():
                    running.add(plugin_id)
            except Exception:
                continue
    return running


def _remap_entries_preview_plugin_id(
    entries_preview: list[dict[str, object]],
    *,
    plugin_id: str,
) -> list[dict[str, object]]:
    remapped: list[dict[str, object]] = []
    for item in entries_preview:
        entry_copy = dict(item)
        entry_id_obj = entry_copy.get("id")
        if isinstance(entry_id_obj, str) and entry_id_obj:
            entry_copy["event_key"] = f"{plugin_id}.{entry_id_obj}"
        remapped.append(entry_copy)
    return remapped


def _select_managed_fields(meta: dict[str, object]) -> dict[str, object]:
    return {
        key: meta[key]
        for key in _MANAGED_META_KEYS
        if key in meta
    }


def _catalog_for_roots(
    roots: tuple[Path, ...],
    *,
    read_cache: PathResolutionCache | None = None,
) -> PluginCodeCatalog:
    """Build a :class:`PluginCodeCatalog` matching ``roots`` and ``BUILTIN_PLUGIN_CONFIG_ROOT``."""
    from plugin import settings as _settings

    resolved_roots = tuple(_resolve_config_path(root, read_cache=read_cache) for root in roots)
    builtin_root = _resolve_config_path(BUILTIN_PLUGIN_CONFIG_ROOT, read_cache=read_cache)
    default_roots = tuple(
        _resolve_config_path(root, read_cache=read_cache)
        for root in (_settings.USER_PLUGIN_EXEC_ROOT, _settings.BUILTIN_PLUGIN_CONFIG_ROOT)
    )
    if (
        resolved_roots == default_roots
        and builtin_root == _resolve_config_path(_settings.BUILTIN_PLUGIN_CONFIG_ROOT, read_cache=read_cache)
    ):
        return PluginCodeCatalog()

    if builtin_root in resolved_roots:
        user_roots = [root for root in resolved_roots if root != builtin_root]
        user_root = user_roots[0] if user_roots else (builtin_root / ".__no_user__")
        return PluginCodeCatalog(user_exec_root=user_root, builtin_root=builtin_root)

    if resolved_roots:
        user_root = resolved_roots[0]
        return PluginCodeCatalog(
            user_exec_root=user_root,
            builtin_root=user_root / ".__no_builtin__",
        )
    sentinel = builtin_root / ".__empty__"
    return PluginCodeCatalog(user_exec_root=sentinel, builtin_root=sentinel)


def _find_plugin_config_path(
    plugin_id: str,
    roots: tuple[Path, ...],
    *,
    read_cache: PathResolutionCache | None = None,
) -> Path | None:
    normalized_plugin_id = plugin_id.strip()
    if not is_valid_plugin_id(normalized_plugin_id):
        return None

    catalog = _catalog_for_roots(roots, read_cache=read_cache)
    active_dir = catalog.resolve_active_dir(normalized_plugin_id, include_projects=False)
    if active_dir is not None:
        manifest = canonical_read_path(active_dir / "plugin.toml", cache=read_cache)
        if manifest.is_file():
            return manifest

    # Fallback for directory-name lookup across configured roots.
    for root in roots:
        resolved_root = canonical_read_path(root, cache=read_cache)
        config_file = canonical_read_path(
            resolved_root / normalized_plugin_id / "plugin.toml", cache=read_cache
        )
        if resolved_root not in config_file.parents:
            continue
        if config_file.exists():
            return config_file
    return None


def _source_for_config_path(
    config_path: Path, *, read_cache: PathResolutionCache | None = None
) -> str:
    builtin_root = _resolve_config_path(
        BUILTIN_PLUGIN_CONFIG_ROOT, read_cache=read_cache
    )
    resolved = _resolve_config_path(config_path, read_cache=read_cache)
    return "builtin" if resolved.parent.parent == builtin_root else "user"


def _select_effective_records(
    records: list[PluginDiscoveryRecord],
    roots: tuple[Path, ...],
    *,
    read_cache: PathResolutionCache | None = None,
) -> tuple[list[PluginDiscoveryRecord], list[PluginDiscoveryRecord]]:
    """Apply the sole supported same-ID source precedence rule.

    Only canonical ``<root>/<id>/plugin.toml`` installations across distinct
    roots form a builtin/user override. Other duplicate declarations remain
    real conflicts and continue through the legacy ``_1`` resolution path.
    """
    grouped: dict[str, list[PluginDiscoveryRecord]] = {}
    order: list[str] = []
    for record in records:
        if record.plugin_id not in grouped:
            grouped[record.plugin_id] = []
            order.append(record.plugin_id)
        grouped[record.plugin_id].append(record)

    selected: list[PluginDiscoveryRecord] = []
    shadowed: list[PluginDiscoveryRecord] = []
    for plugin_id in order:
        group = grouped[plugin_id]
        canonical = [
            record for record in group if record.config_path.parent.name == plugin_id
        ]
        sources = {
            _source_for_config_path(record.config_path, read_cache=read_cache)
            for record in canonical
        }
        if not {"builtin", "user"}.issubset(sources):
            # This is a real legacy ID conflict, not a supported source
            # override. Preserve the historical builtin-first winner even
            # though discovery roots are now ordered user-first.
            winners = sorted(
                group,
                key=lambda record: (
                    _source_for_config_path(record.config_path, read_cache=read_cache)
                    != "builtin"
                ),
            )
            hidden: list[PluginDiscoveryRecord] = []
        else:
            winners = sorted(
                (
                    record
                    for record in group
                    if record not in canonical
                    or _source_for_config_path(
                        record.config_path, read_cache=read_cache
                    )
                    == "user"
                ),
                key=lambda record: record not in canonical,
            )
            hidden = [record for record in canonical if record not in winners]

        builtin_hidden = next(
            (
                record
                for record in hidden
                if _source_for_config_path(record.config_path, read_cache=read_cache)
                == "builtin"
            ),
            None,
        )
        for record in winners:
            source = _source_for_config_path(record.config_path, read_cache=read_cache)
            record.meta_payload["source"] = source
            record.meta_payload["effective_source"] = source
            if source == "builtin":
                record.meta_payload["builtin_version"] = str(record.meta_payload.get("version", ""))
            elif builtin_hidden is not None and record in canonical:
                record.meta_payload["builtin_version"] = str(
                    builtin_hidden.meta_payload.get("version", "")
                )
                record.meta_payload["shadowed_builtin_path"] = str(builtin_hidden.config_path)
        selected.extend(winners)
        shadowed.extend(hidden)
    return selected, shadowed


def _resolve_meta_config_path(
    meta: dict[str, object] | None, *, read_cache: PathResolutionCache | None = None
) -> Path | None:
    if not isinstance(meta, dict):
        return None

    config_path_obj = meta.get("config_path")
    if not isinstance(config_path_obj, str) or not config_path_obj:
        return None

    try:
        return canonical_read_path(Path(config_path_obj), cache=read_cache)
    except Exception:
        return Path(config_path_obj)


def _resolve_config_path(
    path: Path, *, read_cache: PathResolutionCache | None = None
) -> Path:
    try:
        return canonical_read_path(path, cache=read_cache)
    except Exception:
        return path


def _config_path_belongs_to_roots(
    config_path: Path,
    roots: tuple[Path, ...],
    *,
    read_cache: PathResolutionCache | None = None,
) -> bool:
    resolved_path = _resolve_config_path(config_path, read_cache=read_cache)
    return any(
        _resolve_config_path(root, read_cache=read_cache) in resolved_path.parents
        for root in roots
    )


def _find_existing_runtime_plugin_id_by_config_path(
    config_path: Path,
    existing_snapshot: dict[str, dict[str, object]],
    *,
    read_cache: PathResolutionCache | None = None,
) -> str | None:
    resolved_config_path = _resolve_config_path(config_path, read_cache=read_cache)
    for plugin_id, meta in existing_snapshot.items():
        meta_config_path = _resolve_meta_config_path(meta, read_cache=read_cache)
        if meta_config_path is not None and meta_config_path == resolved_config_path:
            return plugin_id
    return None


def _declared_id_taken_by_another_plugin(
    declared_plugin_id: str,
    config_path: Path,
    *,
    read_cache: PathResolutionCache | None = None,
) -> bool:
    """Whether some *other* plugin is live under ``declared_plugin_id`` right now.

    Reads the registry rather than the refresh's opening snapshot. That snapshot
    is taken once per round and never updated, so two plugins declaring the same
    id and first seen in the same round both looked unclaimed — the second one's
    gate move would then take the first one's record and hand an unapproved
    plugin its autostart back (coderabbit).

    "Other" is by config path: a plugin re-registering under its own id is not
    competing with itself.
    """
    if not declared_plugin_id:
        return False
    resolved = _resolve_config_path(config_path, read_cache=read_cache)
    with state.acquire_plugins_read_lock():
        meta = state.plugins.get(declared_plugin_id)
        if not isinstance(meta, dict):
            return False
        owner = _resolve_meta_config_path(meta, read_cache=read_cache)
    return owner is not None and owner != resolved


def _collect_catalog_manifest_paths_sync(
    roots: tuple[Path, ...],
    *,
    read_cache: PathResolutionCache | None = None,
) -> dict[Path, str]:
    """Return distinct managed manifests and their declared IDs in catalog order."""
    catalog = _catalog_for_roots(roots, read_cache=read_cache)
    candidates = catalog.list_all_candidates(include_projects=False)
    ordered_paths: dict[Path, str] = {}
    for candidate in candidates:
        manifest = candidate.manifest_path
        if read_cache is not None and manifest.is_absolute():
            read_cache.paths.setdefault((manifest, False), manifest)
        ordered_paths.setdefault(manifest, candidate.plugin_id)

    # Preserve extra custom roots if caller passed >2 non-builtin roots.
    builtin_root = _resolve_config_path(BUILTIN_PLUGIN_CONFIG_ROOT, read_cache=read_cache)
    covered_roots = {
        _resolve_config_path(catalog.user_exec_root, read_cache=read_cache),
        _resolve_config_path(catalog.builtin_root, read_cache=read_cache),
    }
    for root in roots:
        resolved_root = _resolve_config_path(root, read_cache=read_cache)
        if resolved_root in covered_roots or not resolved_root.exists():
            continue
        extra_catalog = PluginCodeCatalog(
            user_exec_root=resolved_root,
            builtin_root=builtin_root if resolved_root == builtin_root else resolved_root / ".__no_builtin__",
        )
        for candidate in extra_catalog.list_all_candidates(include_projects=False):
            manifest = candidate.manifest_path
            if read_cache is not None and manifest.is_absolute():
                read_cache.paths.setdefault((manifest, False), manifest)
            ordered_paths.setdefault(manifest, candidate.plugin_id)
    return ordered_paths


def _conflicting_manifests(
    manifests: Mapping[Path, str], *, read_cache: PathResolutionCache | None = None,
) -> set[Path]:
    # Match _select_effective_records: a canonical user install shadows a
    # builtin, but two canonical user roots remain separate effective plugins.
    counts = Counter(manifests.values())
    conflicts = set()
    canonical_users: dict[str, list[Path]] = {}
    for path, pid in manifests.items():
        if counts[pid] == 1:
            continue
        if path.parent.name != pid:
            conflicts.add(path)
        elif _source_for_config_path(path, read_cache=read_cache) == "user":
            canonical_users.setdefault(pid, []).append(path)
    for paths in canonical_users.values():
        if len(paths) > 1:
            conflicts.update(paths)
    return conflicts


def _prepare_conflicting_preferences(
    manifests: Mapping[Path, str], conflicts: set[Path], *,
    refresh_id: str | None, read_cache: PathResolutionCache | None = None,
) -> tuple[dict[str, PluginDiscoveryFailure], set[str]]:
    # Dependency ordering is read-only. A single-plugin refresh publishes
    # only its own record and must leave other registrations' keys usable.
    blocked: dict[str, PluginDiscoveryFailure] = {}
    unassigned: set[str] = set()
    if conflicts:
        previous = _get_registered_plugin_snapshot_sync()
        # A single refresh names a runtime registration (possibly demo_1).
        # Match its actual manifest, never infer a declared ID from a suffix.
        declared_id = refresh_id
        if refresh_id is not None:
            target = _resolve_meta_config_path(previous.get(refresh_id), read_cache=read_cache)
            if target is not None:
                declared_id = manifests.get(target, refresh_id)
        by_id: dict[str, list[Path]] = {}
        for path, pid in manifests.items():
            if path in conflicts and (declared_id is None or pid == declared_id):
                by_id.setdefault(pid, []).append(path)
        for pid, paths in by_id.items():
            sources = {runtime_override_key(pid, path, conflicting=True) for path in paths}
            meta = previous.get(pid, {})
            prior = _resolve_meta_config_path(meta, read_cache=read_cache)
            owner = None
            if prior is not None and meta.get("runtime_override_key") == pid:
                owner = runtime_override_key(pid, prior, conflicting=True)
            try:
                if separate_conflicting_preferences(pid, sources, registered_source=owner):
                    unassigned.add(pid)
            except RuntimeOverridePersistenceError as exc:
                # Neither copy can safely use the bare preference until it
                # moves. Leave existing registrations intact and retry later.
                logger.warning("Plugin {} preference migration failed: {}", pid, exc)
                blocked[pid] = PluginDiscoveryFailure(
                    refresh_id or pid, prior if prior in paths else paths[0], str(exc),
                    error_code="PLUGIN_RUNTIME_PREFERENCE_PERSIST_FAILED",
                )
                continue
            if owner in sources:
                # A later metadata scan can fail. Keep even a retained
                # registration pointing at its migrated preference.
                def _apply_migrated_override_key(
                    live: dict[str, Any] | None,
                    _pid: str = pid,
                    _expected_path: object = meta.get("config_path"),
                    _owner: str = owner,
                ) -> dict[str, Any] | None:
                    if (
                        not isinstance(live, dict)
                        or live.get("runtime_override_key") != _pid
                        or live.get("config_path") != _expected_path
                    ):
                        return None
                    live["runtime_override_key"] = _owner
                    return live

                state.runtime_registry.update_plugin_meta(pid, _apply_migrated_override_key)
    return blocked, unassigned


def _collect_plugin_contexts_from_roots_sync(
    roots: tuple[Path, ...],
    *,
    read_cache: PathResolutionCache | None = None,
) -> tuple[list[PluginContext], dict[str, PluginContext]]:
    # Dependency ordering must use the same effective source as registration,
    # discovering active .g/<8hex>/<id> generations, flat user plugins, and builtins
    # via PluginCodeCatalog.
    candidates: dict[str, list[tuple[PluginContext, str, bool]]] = {}
    pid_to_context: dict[str, PluginContext] = {}
    context_order: list[str] = []
    processed_paths: set[Path] = set()

    manifests = _collect_catalog_manifest_paths_sync(roots, read_cache=read_cache)
    conflicts = _conflicting_manifests(manifests, read_cache=read_cache)
    for config_path in manifests:
        try:
            ctx = _parse_single_plugin_config(
                config_path,
                processed_paths,
                logger,
                materialize_runtime_config=False,
                conflicting=config_path in conflicts,
                read_cache=read_cache,
            )
        except Exception as exc:
            logger.debug(
                "plugin context collection skipped failed config {}: err_type={}, err={}",
                config_path,
                type(exc).__name__,
                str(exc),
            )
            continue

        if ctx is None:
            continue
        if ctx.pid not in candidates:
            context_order.append(ctx.pid)
        candidates.setdefault(ctx.pid, []).append(
            (
                ctx,
                _source_for_config_path(config_path, read_cache=read_cache),
                config_path.parent.name == ctx.pid,
            )
        )

    for plugin_id in context_order:
        group = candidates[plugin_id]
        canonical_user = next(
            (ctx for ctx, source, canonical in group if canonical and source == "user"),
            None,
        )
        canonical_builtin = next(
            (ctx for ctx, source, canonical in group if canonical and source == "builtin"),
            None,
        )
        if canonical_user is not None and canonical_builtin is not None:
            winner = canonical_user
        else:
            winner = next(
                (ctx for ctx, source, _canonical in group if source == "builtin"),
                group[0][0],
            )
        pid_to_context[plugin_id] = winner
        for ctx, _source, _canonical in group:
            if ctx is winner:
                continue
            logger.debug(
                "duplicate plugin id '{}' ignored while building runtime plan",
                plugin_id,
            )

    plugin_contexts = [pid_to_context[plugin_id] for plugin_id in context_order]
    return plugin_contexts, pid_to_context


def _build_ordered_plugin_ids_sync(
    candidate_plugin_ids: set[str] | None = None,
    *,
    read_cache: PathResolutionCache | None = None,
) -> list[str]:
    # An explicit empty selection has nothing to order. In particular, zero
    # autostart must not read and resolve every manifest a second time.
    if candidate_plugin_ids is not None and not candidate_plugin_ids:
        return []
    roots = tuple(PLUGIN_CONFIG_ROOTS)
    plugin_contexts, pid_to_context = _collect_plugin_contexts_from_roots_sync(
        roots, read_cache=read_cache
    )
    registered_snapshot = _get_registered_plugin_snapshot_sync()
    if not registered_snapshot:
        return []

    target_ids = set(candidate_plugin_ids) if candidate_plugin_ids is not None else set(registered_snapshot.keys())
    if not target_ids:
        return []

    config_path_to_plugin_id: dict[Path, str] = {}
    for plugin_id, meta in registered_snapshot.items():
        resolved_config_path = _resolve_meta_config_path(meta, read_cache=read_cache)
        if resolved_config_path is not None:
            config_path_to_plugin_id[resolved_config_path] = plugin_id

    ordered: list[str] = []
    seen: set[str] = set()
    if plugin_contexts:
        for declared_plugin_id in _topological_sort_plugins(plugin_contexts, pid_to_context, logger):
            ctx = pid_to_context.get(declared_plugin_id)
            if ctx is None:
                continue

            try:
                ctx_config_path = canonical_read_path(ctx.toml_path, cache=read_cache)
            except Exception:
                ctx_config_path = ctx.toml_path
            runtime_plugin_id = config_path_to_plugin_id.get(ctx_config_path, declared_plugin_id)
            if runtime_plugin_id not in target_ids or runtime_plugin_id in seen:
                continue
            if runtime_plugin_id not in registered_snapshot:
                continue
            ordered.append(runtime_plugin_id)
            seen.add(runtime_plugin_id)

    for plugin_id in sorted(target_ids):
        if plugin_id in seen or plugin_id not in registered_snapshot:
            continue
        ordered.append(plugin_id)
        seen.add(plugin_id)

    return ordered


# Registry-refresh mutex.
#
# Previously a ticket-order scheme issued IDs before work and checked them before publication, discarding old rounds, plus
# per-plugin tickets, two cache-blind-spot tables, and a transaction barrier: seven globals. Its sole purpose
# was overlapping refreshes completing unpredictably, made common by asymmetric cached
# refreshes at 0.14 s versus cold scans at 3.3 s, letting later starts finish earlier.
#
# Refreshes now import no plugins, reading only plugin.meta.json files in milliseconds,
# removing that asymmetry. Return to a simple whole-refresh mutex. Ticket-derived defects,
# including empty force refreshes retaining priority, carry-forward using prework snapshots,
# force refusing completed normal refreshes, and single-plugin targets receiving no scan budget, all disappear
# because they arose from overlapping refreshes rather than independent bugs.
#
# Reentrant: refresh_plugin and refresh_registry both run under this lock, and install transactions
# call both in sequence.
_REGISTRY_REFRESH_LOCK = threading.RLock()


def _build_discovery_record_safely(
    config_path: Path,
    ctx: PluginContext,
) -> tuple[PluginDiscoveryRecord | None, PluginDiscoveryFailure | None]:
    """Build one record, turning any failure into a value.

    Returned rather than raised because discovery order is load-bearing
    downstream: ``_select_effective_records`` builds its group ordering from
    first appearance, so one bad plugin must not shift the others.
    """
    try:
        return _build_discovery_record_from_context(ctx), None
    except Exception as exc:  # noqa: BLE001 - one bad plugin must not stop discovery
        logger.warning(
            "plugin discovery payload failed for {}: err_type={}, err={}",
            config_path,
            type(exc).__name__,
            str(exc),
        )
        return None, PluginDiscoveryFailure(
            plugin_id=ctx.pid or config_path.parent.name or None,
            config_path=config_path,
            error=str(exc),
        )


def _discover_registry_snapshot_sync(
    roots: tuple[Path, ...],
    *,
    read_cache: PathResolutionCache | None = None,
    refresh_id: str | None = None,
) -> PluginDiscoverySnapshot:
    processed_paths: set[Path] = set()
    pending: list[tuple[Path, PluginContext]] = []
    records: list[PluginDiscoveryRecord] = []
    failures: list[PluginDiscoveryFailure] = []
    config_paths: set[Path] = set()

    found_toml_files = _collect_catalog_manifest_paths_sync(roots, read_cache=read_cache)
    conflicts = _conflicting_manifests(found_toml_files, read_cache=read_cache)
    blocked, unassigned = _prepare_conflicting_preferences(
        found_toml_files, conflicts, refresh_id=refresh_id, read_cache=read_cache,
    )
    failures.extend(blocked.values())
    logger.info(
        "Found {} plugin.toml files across configured catalog roots",
        len(found_toml_files),
    )
    logger.debug(
        "plugin.toml files discovered via catalog: {}",
        [str(path) for path in found_toml_files],
    )

    for config_path, pid in found_toml_files.items():
        if pid in blocked:
            continue
        config_paths.add(canonical_read_path(config_path, cache=read_cache))
        try:
            ctx = _parse_single_plugin_config(
                config_path,
                processed_paths,
                logger,
                materialize_runtime_config=False,
                conflicting=config_path in conflicts,
                read_cache=read_cache,
            )
        except Exception as exc:
            logger.warning(
                "plugin discovery failed for {}: err_type={}, err={}",
                config_path,
                type(exc).__name__,
                str(exc),
            )
            failures.append(
                PluginDiscoveryFailure(
                    plugin_id=config_path.parent.name or None,
                    config_path=config_path,
                    error=str(exc),
                )
            )
            continue

        if ctx is None:
            failures.append(
                PluginDiscoveryFailure(
                    plugin_id=config_path.parent.name or None,
                    config_path=config_path,
                    error="plugin config could not be parsed or validated",
                )
            )
            continue

        pending.append((config_path, ctx))

    # Previously a thread pool launched an import subprocess per plugin. Each item now merely reads
    # JSON, so process serially; parallel file reads add no value while thread pools require
    # overall budgets, per-item timeouts, and rules distinguishing exhausted budgets from broken plugins.
    for config_path, ctx in pending:
        record, failure = _build_discovery_record_safely(config_path, ctx)
        if record is not None:
            records.append(record)
        elif failure is not None:
            failures.append(failure)

    effective_records, shadowed = _select_effective_records(
        records, roots, read_cache=read_cache
    )
    installed_ids = {item.plugin_id for item in effective_records}
    if unassigned:
        # A canonical installation can still use the bare ID. Check after
        # source selection so a shadowed builtin doesn't suppress the warning.
        for record in effective_records:
            if record.meta_payload.get("runtime_override_key") == record.plugin_id:
                unassigned.discard(record.plugin_id)
        for pid in sorted(unassigned & installed_ids):
            logger.warning(
                "Plugin {} has unassigned legacy preferences. The saved switches are preserved "
                "but inactive. Set the switches on the intended installation in Plugin Manager.",
                pid,
            )
    installed_ids.update(blocked)
    try:
        project_sources, project_failures = list_project_sources_sync()
    except ServerDomainError as exc:
        # An unreadable workbench store hides projects, never managed plugins.
        from plugin.server.infrastructure.authoring_project_store import store_path

        failures.append(PluginDiscoveryFailure(None, store_path(), exc.message))
        project_sources, project_failures = [], []
    for failure in project_failures:
        failures.append(
            PluginDiscoveryFailure(None, failure.source_dir / "plugin.toml", failure.error)
        )
    for source in project_sources:
        if source.plugin_id in installed_ids:
            # Never rename or replace another source to make a project fit.
            failures.append(PluginDiscoveryFailure(source.plugin_id,
                source.source_dir / "plugin.toml", "Project plugin ID conflicts with an installed plugin"))
            continue
        record = _project_discovery_record_sync(source, read_cache=read_cache)
        if record is None:
            failures.append(PluginDiscoveryFailure(source.plugin_id,
                source.source_dir / "plugin.toml", "plugin config could not be parsed or validated"))
            continue
        effective_records.append(record)
    return PluginDiscoverySnapshot(
        records=effective_records,
        failures=failures,
        config_paths={
            _resolve_config_path(record.config_path, read_cache=read_cache)
            for record in effective_records
        },
        shadowed=shadowed,
    )


def _project_discovery_record_sync(
    source: ProjectSource, *, read_cache: PathResolutionCache | None = None
) -> PluginDiscoveryRecord | None:
    ctx = _parse_single_plugin_config(
        source.source_dir / "plugin.toml",
        set(),
        logger,
        materialize_runtime_config=False,
        # Workbench directories may have arbitrary names, but their IDs
        # cannot be renamed to admit a duplicate.
        allow_conflict_rename=False,
        read_cache=read_cache,
    )
    if ctx is None or ctx.pid != source.plugin_id:
        return None
    record, _failure = _build_discovery_record_safely(source.source_dir / "plugin.toml", ctx)
    if record is None:
        return None
    # Project sources are started only on request, like an unapproved plugin.
    record.auto_start = False
    record.meta_payload.update(
        source=PROJECT_SOURCE,
        effective_source=PROJECT_SOURCE,
        source_dir=str(source.source_dir),
        project_id=source.project_id,
        runtime_auto_start=False,
    )
    return record


def _project_source_for_plugin_sync(
    plugin_id: str, *, read_cache: PathResolutionCache | None = None
) -> PluginDiscoveryRecord | None:
    try:
        sources, _failures = list_project_sources_sync()
    except ServerDomainError:
        return None
    source = next((item for item in sources if item.plugin_id == plugin_id), None)
    return None if source is None else _project_discovery_record_sync(source, read_cache=read_cache)


def _normalize_entry_input_schema(entry: Mapping[str, object]) -> dict[str, object]:
    """Make "we do not know the parameters" explicit instead of an empty dict.

    ⚠️ The placeholder must not carry a ``properties`` key, not even an empty
    one. The plugin manager decides whether to render a generated form with
    ``!!(schema?.properties && typeof schema.properties === 'object')`` and
    ``!!{}`` is true in JavaScript, so an empty ``properties`` renders a form
    with zero fields, submits ``{}``, and takes away the raw-JSON box the user
    would otherwise get. An entry that really takes no parameters keeps the
    ``properties: {}`` the packager derived and renders that empty form
    correctly — the two cases must stay distinguishable.
    """
    result = dict(entry)
    schema = result.get("input_schema")
    if isinstance(schema, Mapping) and "properties" in schema:
        return result
    result["input_schema"] = dict(PLACEHOLDER_INPUT_SCHEMA)
    return result


def config_overrides_packaged_entries(
    conf: object, pdata: object, packaged: PackagedPluginMetadata
) -> bool:
    """Whether this machine's configuration changed the plugin's entry table.

    Packaging reads the staged ``plugin.toml``; it cannot see the user's runtime
    configuration or the profile they activated. When those change ``entries``,
    the packaged list describes a different plugin than the one this machine
    would run (codex).

    The comparison is against what the package was built from, not against the
    mere presence of a table. Presence was wrong in both directions: a plugin
    that declares ``entries`` in its own manifest looked permanently overridden
    and lost its build-time schemas, and an overlay setting ``entries = []`` to
    remove them looked like no overlay at all (codex).

    Lives here rather than in the lifecycle service because both the discovery
    preview and the start path need it, and the import only goes one way.
    """
    return entries_config_digest(conf, pdata) != packaged.entries_config_sha256


def _enrich_entries_from_packaged_handlers(
    entries: list[dict[str, object]],
    handlers: Mapping[str, Mapping[str, object]],
) -> list[dict[str, object]]:
    """Backfill quick-action metadata from packaged ``handlers`` into entry previews.

    Existing shipped ``plugin.meta.json`` files record ``quick_action`` and
    ``quick_action_config`` on each handler entry rather than ``entries``.
    Merging them here keeps toolbar discovery accurate for stopped plugins
    without importing plugin code or regenerating packaged snapshots.
    """
    if not handlers:
        return entries
    by_event_key: dict[str, Mapping[str, object]] = {}
    by_id: dict[str, Mapping[str, object]] = {}
    for event_key, handler in handlers.items():
        if not isinstance(handler, Mapping):
            continue
        by_event_key[event_key] = handler
        hid = handler.get("id")
        if isinstance(hid, str) and hid and hid not in by_id:
            by_id[hid] = handler
    enriched: list[dict[str, object]] = []
    for entry in entries:
        if "quick_action" in entry:
            enriched.append(entry)
            continue
        matched = None
        event_key = entry.get("event_key")
        if isinstance(event_key, str) and event_key in by_event_key:
            matched = by_event_key[event_key]
        else:
            eid = entry.get("id")
            if isinstance(eid, str) and eid in by_id:
                matched = by_id[eid]
        if matched is not None and bool(matched.get("quick_action")):
            updated = dict(entry)
            updated["quick_action"] = True
            qa_cfg = matched.get("quick_action_config")
            if isinstance(qa_cfg, Mapping):
                updated["quick_action_config"] = dict(qa_cfg)
            enriched.append(updated)
        else:
            enriched.append(entry)
    return enriched


def _packaged_entries_preview(
    ctx: PluginContext, plugin_id: str
) -> list[dict[str, object]]:
    """One plugin's entry previews, read off disk — never by importing it.

    Preference order: the schema derived on the author's machine at packaging
    time, then whatever the manifest declares statically, then a placeholder
    that says "unknown" rather than "none".
    """
    packaged = read_packaged_metadata(ctx.toml_path.parent)
    if (
        packaged is not None
        and packaged.entries
        and not config_overrides_packaged_entries(ctx.conf, ctx.pdata, packaged)
    ):
        entries = _enrich_entries_from_packaged_handlers(
            [
                _normalize_entry_input_schema(entry)
                for entry in _overlay_entry_declaration(packaged.entries, ctx.conf, ctx.pdata)
            ],
            packaged.handlers,
        )
        return entries
    # Without build-time metadata, statically declared manifest entries remain a complete path,
    # merely lacking signature-inferred input_schema details. This path has always existed,
    # including for disabled plugins.
    declared = _extract_entries_preview(
        plugin_id,
        cls=type("UnscannedPluginStub", (), {}),
        conf=ctx.conf,
        pdata=ctx.pdata,
    )
    return [_normalize_entry_input_schema(entry) for entry in declared]


def _effective_python_requirement_paths(
    ctx: PluginContext,
    *,
    plugin_id: str,
) -> list[Path]:
    """Include bound external ``.v/<vendor_key>/`` alongside bundled ``vendor/``."""
    paths = list(ctx.python_requirement_paths)
    effective_vendor = resolve_effective_vendor_dir(
        ctx.toml_path.parent,
        plugin_id=plugin_id,
    )
    if effective_vendor is not None and effective_vendor not in paths:
        paths.insert(0, effective_vendor)
    return paths


def _build_discovery_payload(
    ctx: PluginContext,
    *,
    plugin_id: str,
) -> dict[str, object]:
    plugin_type = str(ctx.pdata.get("type", "plugin") or "plugin")
    error_type: str | None = None
    error_message: str | None = None
    error_phase: str | None = None

    if not ctx.enabled:
        entries_preview = _extract_entries_preview(
            plugin_id,
            cls=type("DisabledPluginStub", (), {}),
            conf=ctx.conf,
            pdata=ctx.pdata,
        )
    else:
        entries_preview: list[dict[str, object]]
        entry_mismatch = describe_plugin_entry_directory_mismatch(
            ctx.entry,
            config_path=ctx.toml_path,
        )
        if entry_mismatch:
            error_type = "PluginEntryDirectoryMismatch"
            error_message = entry_mismatch
            error_phase = "entry_validation"
            entries_preview = _extract_entries_preview(
                plugin_id,
                cls=type("FailedPluginStub", (), {}),
                conf=ctx.conf,
                pdata=ctx.pdata,
            )
        else:
            dependency_errors: list[str] = []
            lazy_service = None
            for dep in ctx.dependencies:
                satisfied, dep_error = _check_plugin_dependency(dep, logger, plugin_id)
                if not satisfied:
                    if lazy_service is None:
                        from plugin.server.application.runtime.lazy_activation_service import (
                            get_lazy_activation_service,
                        )

                        lazy_service = get_lazy_activation_service()
                    if lazy_service.is_dependency_satisfiable_by_standby_sync(plugin_id, dep):
                        continue
                    dependency_errors.append(str(dep_error or "dependency check failed"))
                    break
            if dependency_errors:
                error_type = "DependencyCheckFailed"
                error_message = dependency_errors[0]
                error_phase = "dependency_check"
                entries_preview = _extract_entries_preview(
                    plugin_id,
                    cls=type("FailedPluginStub", (), {}),
                    conf=ctx.conf,
                    pdata=ctx.pdata,
                )
            else:
                effective_req_paths = _effective_python_requirement_paths(
                    ctx,
                    plugin_id=plugin_id,
                )
                missing_requirements = _find_missing_python_requirements(
                    ctx.python_requirements,
                    search_paths=effective_req_paths,
                )
                pending_lock = (
                    not is_builtin_plugin_dir(ctx.toml_path.parent)
                    and lock_dependencies_pending(
                        ctx.toml_path.parent,
                        plugin_id=plugin_id,
                    )
                )
                stale = not missing_requirements and pending_lock
                if missing_requirements or stale:
                    error_type = missing_dependencies_error_type(ctx.toml_path.parent)
                    error_message = (
                        f"Unsatisfied Python dependencies: {missing_requirements}" if missing_requirements
                        else "Python dependencies need installing again: vendor/ was made for another uv.lock or Python"
                    )
                    error_phase = "python_requirements"
                    entries_preview = _extract_entries_preview(
                        plugin_id,
                        cls=type("FailedPluginStub", (), {}),
                        conf=ctx.conf,
                        pdata=ctx.pdata,
                    )
                else:
                    entries_preview = _packaged_entries_preview(ctx, plugin_id)

    plugin_meta = _build_plugin_meta(
        plugin_id,
        ctx.pdata,
        sdk_supported_str=ctx.sdk_supported_str,
        sdk_recommended_str=ctx.sdk_recommended_str,
        sdk_untested_str=ctx.sdk_untested_str,
        sdk_conflicts_list=ctx.sdk_conflicts_list,
        dependencies=ctx.dependencies,
        plugin_ui=_extract_plugin_ui_config(ctx.conf, plugin_id=plugin_id, logger=logger),
        service_config=_extract_plugin_service_config(ctx.conf, ctx.pdata),
    )
    payload = plugin_meta.model_dump(mode="python")
    payload["config_path"] = str(ctx.toml_path)
    payload["entry_point"] = ctx.entry
    payload["runtime_enabled"] = bool(ctx.enabled)
    payload["runtime_override_key"] = ctx.runtime_override_key
    payload["runtime_override_conflicting"] = ctx.runtime_override_conflicting
    payload["runtime_auto_start"] = bool(ctx.auto_start)
    payload["runtime_activation"] = str(getattr(ctx, "activation", "always") or "always")
    payload["runtime_idle_freeze_seconds"] = getattr(ctx, "idle_freeze_seconds", None)
    payload["runtime_timeout"] = getattr(ctx, "runtime_timeout", None)
    payload["entries_preview"] = entries_preview
    payload["plugin_type"] = plugin_type
    if plugin_type == "adapter":
        adapter_conf = ctx.conf.get("adapter")
        if isinstance(adapter_conf, dict):
            payload["adapter_mode"] = str(adapter_conf.get("mode", "hybrid") or "hybrid")

    # Previously transient scan failures avoided failed state after timeouts/budget exhaustion and carried
    # prior entries forward as runtime_scan_deferred. Refresh no longer scans, removing both
    # conditions: JSON reads neither time out nor exhaust scan budgets. Remaining failures concern dependencies,
    # entry directories, or missing Python packages and genuinely belong to the plugin's failed state.
    if error_type and error_message and error_phase:
        payload["runtime_load_state"] = "failed"
        payload["runtime_load_error_type"] = error_type
        payload["runtime_load_error_message"] = error_message
        payload["runtime_load_error_phase"] = error_phase
    else:
        payload.pop("runtime_load_state", None)
        payload.pop("runtime_load_error_type", None)
        payload.pop("runtime_load_error_message", None)
        payload.pop("runtime_load_error_phase", None)

    payload.pop("runtime_source_missing", None)
    return payload


def _build_discovery_record_from_context(
    ctx: PluginContext,
) -> PluginDiscoveryRecord:
    payload = _build_discovery_payload(ctx, plugin_id=ctx.pid)
    return PluginDiscoveryRecord(
        plugin_id=ctx.pid,
        original_plugin_id=ctx.pid,
        config_path=ctx.toml_path,
        entry_point=ctx.entry,
        plugin_type=str(ctx.pdata.get("type", "plugin") or "plugin"),
        enabled=bool(ctx.enabled),
        auto_start=bool(ctx.auto_start),
        meta_payload=payload,
    )


def _validate_plugin_runtime_source_sync(
    plugin_id: str, config_path: Path, *, read_cache: PathResolutionCache | None = None
) -> None:
    """Validate one selected source even when its manifest disables runtime loading.

    This one *does* import the plugin, in the isolated worker, exactly once.
    That is deliberate and is not the thing discovery gave up: the caller is a
    user switching a plugin's source, for that one plugin, and the whole point
    of the step is to find out whether the promoted copy actually loads before
    committing to it. Rolling back on a broken source is only possible if
    something tried it (see the builtin-override rollback path).

    Discovery, by contrast, runs for every plugin on the machine whenever
    anything refreshes, which is why it reads packaged metadata instead.
    """
    from plugin.server.application.plugins.metadata_scanner import (
        PluginMetadataScanError,
        scan_plugin_metadata_isolated,
    )

    resolved_config_path = _resolve_config_path(config_path, read_cache=read_cache)
    ctx = _parse_single_plugin_config(
        resolved_config_path, set(), logger, read_cache=read_cache
    )
    if ctx is None or ctx.pid != plugin_id:
        raise RuntimeError("promoted plugin configuration could not be validated")

    payload = _build_discovery_payload(
        replace(ctx, enabled=True),
        plugin_id=plugin_id,
    )
    dependencies_pending = payload.get("runtime_load_error_type") == "PythonDependenciesPending"
    if payload.get("runtime_load_state") == "failed" and not dependencies_pending:
        error_type = str(payload.get("runtime_load_error_type") or "unknown")
        error_phase = str(payload.get("runtime_load_error_phase") or "unknown")
        raise RuntimeError(
            "promoted plugin runtime validation failed "
            f"({error_type} during {error_phase})"
        )

    entry = str(ctx.entry or "")
    if ":" not in entry:
        raise RuntimeError(
            "promoted plugin runtime validation failed "
            f"(malformed entry point {entry!r} during entry_validation)"
        )
    module_path, class_name = entry.split(":", 1)
    if dependencies_pending:
        # Its dependencies install from uv.lock on first start; importing it
        # before that can only fail on them. Only the manifest and the entry
        # string's form ("module:Class") are checked; the module and class
        # are first loaded, and checked, when it starts.
        return
    try:
        scan_plugin_metadata_isolated(
            plugin_id=plugin_id,
            module_path=module_path,
            class_name=class_name,
            config_path=resolved_config_path,
            conf=ctx.conf,
            pdata=ctx.pdata,
            python_requirement_paths=_effective_python_requirement_paths(
                ctx,
                plugin_id=plugin_id,
            ),
        )
    except PluginMetadataScanError as exc:
        phase = "import_class" if exc.error_type == "AttributeError" else "import_module"
        raise RuntimeError(
            "promoted plugin runtime validation failed "
            f"({exc.error_type} during {phase})"
        ) from exc


def _apply_discovery_record_sync(
    record: PluginDiscoveryRecord,
    *,
    existing_snapshot: dict[str, dict[str, object]] | None = None,
    preferred_runtime_plugin_id: str | None = None,
    read_cache: PathResolutionCache | None = None,
) -> tuple[str, dict[str, object]]:
    target_plugin_id = preferred_runtime_plugin_id
    if target_plugin_id is None and existing_snapshot is not None:
        target_plugin_id = _find_existing_runtime_plugin_id_by_config_path(
            record.config_path,
            existing_snapshot,
            read_cache=read_cache,
        )
    if target_plugin_id is None:
        target_plugin_id = record.plugin_id

    existing_target_meta = (existing_snapshot or {}).get(target_plugin_id)
    existing_target_path = _resolve_meta_config_path(
        existing_target_meta, read_cache=read_cache
    )
    resolved_record_path = _resolve_config_path(record.config_path, read_cache=read_cache)
    catalog = _catalog_for_roots(tuple(PLUGIN_CONFIG_ROOTS), read_cache=read_cache)
    existing_kind = (
        catalog.classify_path(existing_target_path.parent)
        if existing_target_path is not None
        else "outside"
    )
    record_kind = catalog.classify_path(resolved_record_path.parent)
    generation_switch = (
        target_plugin_id == record.plugin_id
        and existing_target_path is not None
        and existing_target_path != resolved_record_path
        and (
            (
                record_kind == "user_gen"
                and existing_kind in {"user_gen", "user_legacy_flat", "builtin"}
            )
            or (
                existing_kind == "user_gen"
                and record_kind in {"user_legacy_flat", "builtin"}
            )
        )
    )
    source_replacement = (
        target_plugin_id == record.plugin_id
        and existing_target_path is not None
        and existing_target_path != resolved_record_path
        and (
            generation_switch
            or bool(record.meta_payload.get("shadowed_builtin_path"))
            or not existing_target_path.exists()
        )
    )

    if record.meta_payload.get("source") == PROJECT_SOURCE:
        if (
            existing_target_path is not None
            and existing_target_path
            != _resolve_config_path(record.config_path, read_cache=read_cache)
        ):
            # A project keeps its ID when its directory is replaced in the
            # workbench, but never takes over another plugin's ID.
            if (
                not isinstance(existing_target_meta, dict)
                or existing_target_meta.get("source") != PROJECT_SOURCE
            ):
                raise ServerDomainError(
                    code="PLUGIN_REGISTRY_CONFLICT",
                    message="Plugin ID belongs to another source",
                    status_code=409,
                )
            source_replacement = True
    runtime_plugin_id = (
        target_plugin_id
        if source_replacement
        else _resolve_plugin_id_conflict(
            target_plugin_id,
            logger,
            config_path=record.config_path,
            entry_point=record.entry_point,
            plugin_data=record.meta_payload,
            purpose="register",
            enable_rename=record.meta_payload.get("source") != PROJECT_SOURCE,
            read_cache=read_cache,
        )
    )
    if runtime_plugin_id is None:
        raise ServerDomainError(
            code="PLUGIN_REGISTRY_CONFLICT",
            message=f"Plugin '{record.plugin_id}' could not be registered due to an ID conflict",
            status_code=409,
            details={"plugin_id": record.plugin_id},
        )

    _move_autostart_gate_to_runtime_id(
        record.plugin_id,
        runtime_plugin_id,
        declared_id_is_taken=_declared_id_taken_by_another_plugin(
            record.plugin_id, record.config_path, read_cache=read_cache
        ),
    )

    plugin_meta = _build_plugin_meta(
        runtime_plugin_id,
        {
            "name": record.meta_payload.get("name", runtime_plugin_id),
            "type": record.meta_payload.get("type", record.plugin_type),
            "description": record.meta_payload.get("description", ""),
            "short_description": record.meta_payload.get("short_description", ""),
            "keywords": record.meta_payload.get("keywords", []),
            "passive": record.meta_payload.get("passive", False),
            "version": record.meta_payload.get("version", "0.1.0"),
            "author": record.meta_payload.get("author"),
            "toolbar": record.meta_payload.get("toolbar"),
        },
        sdk_supported_str=record.meta_payload.get("sdk_supported") if isinstance(record.meta_payload.get("sdk_supported"), str) else None,
        sdk_recommended_str=record.meta_payload.get("sdk_recommended") if isinstance(record.meta_payload.get("sdk_recommended"), str) else None,
        sdk_untested_str=record.meta_payload.get("sdk_untested") if isinstance(record.meta_payload.get("sdk_untested"), str) else None,
        sdk_conflicts_list=record.meta_payload.get("sdk_conflicts") if isinstance(record.meta_payload.get("sdk_conflicts"), list) else None,
        dependencies=record.meta_payload.get("dependencies") if isinstance(record.meta_payload.get("dependencies"), list) else None,
        plugin_ui=record.meta_payload.get("plugin_ui") if isinstance(record.meta_payload.get("plugin_ui"), dict) else None,
        service_config=record.meta_payload.get("service") if isinstance(record.meta_payload.get("service"), dict) else None,
    )
    is_project_source = record.meta_payload.get("source") == PROJECT_SOURCE
    project_id = record.meta_payload.get("project_id")
    if is_project_source and isinstance(project_id, str) and project_id:
        from plugin.server.infrastructure import authoring_project_store

        if not any(
            item.project_id == project_id
            for item in authoring_project_store.list_records()
        ):
            raise ServerDomainError(
                code="PLUGIN_CONFIG_NOT_FOUND",
                message=f"Plugin '{record.plugin_id}' configuration not found",
                status_code=404,
                details={"plugin_id": record.plugin_id},
            )
    prior_meta: dict[str, object] | None = None
    if source_replacement:
        resolved_id = runtime_plugin_id
        replacement_dump = plugin_meta.model_dump(mode="python")
        replacement_dump["config_path"] = str(record.config_path)
        replacement_dump["entry_point"] = record.entry_point

        def _apply_source_replacement(existing_live: dict[str, Any] | None) -> dict[str, Any]:
            nonlocal prior_meta
            if isinstance(existing_live, dict):
                prior_meta = dict(existing_live)
            elif isinstance((existing_snapshot or {}).get(resolved_id), dict):
                prior_meta = dict((existing_snapshot or {})[resolved_id])
            return replacement_dump

        state.runtime_registry.update_plugin_meta(
            resolved_id,
            _apply_source_replacement,
            always_invalidate=True,
        )
    else:
        pre_register_snapshot = (
            existing_snapshot
            if existing_snapshot is not None
            else state.get_plugins_snapshot()
        )
        resolved_id = register_plugin(
            plugin_meta,
            logger,
            config_path=record.config_path,
            entry_point=record.entry_point,
            read_cache=read_cache,
        )
        if resolved_id is not None:
            prior_entry = pre_register_snapshot.get(resolved_id)
            if isinstance(prior_entry, dict):
                prior_meta = dict(prior_entry)
    if resolved_id is None:
        raise ServerDomainError(
            code="PLUGIN_REGISTRY_CONFLICT",
            message=f"Plugin '{record.plugin_id}' could not be registered due to an ID conflict",
            status_code=409,
            details={"plugin_id": record.plugin_id},
        )

    payload = dict(record.meta_payload)
    if resolved_id != record.plugin_id:
        payload["id"] = resolved_id
        preview_obj = payload.get("entries_preview")
        if isinstance(preview_obj, list):
            payload["entries_preview"] = _remap_entries_preview_plugin_id(
                [item for item in preview_obj if isinstance(item, dict)],
                plugin_id=resolved_id,
            )

    removed_project_concurrently = False
    read_error: Exception | None = None

    def _merge_registered_meta(current_meta: dict[str, Any] | None) -> dict[str, Any] | None:
        nonlocal removed_project_concurrently, read_error
        if is_project_source and isinstance(project_id, str) and project_id:
            from plugin.server.infrastructure import authoring_project_store

            try:
                records = authoring_project_store.list_records()
            except Exception as exc:
                read_error = exc
                if isinstance(prior_meta, dict):
                    return dict(prior_meta)
                return None
            if not any(item.project_id == project_id for item in records):
                removed_project_concurrently = True
                if isinstance(prior_meta, dict) and prior_meta.get("source") != PROJECT_SOURCE:
                    return dict(prior_meta)
                return None

        merged = dict(current_meta) if isinstance(current_meta, dict) else {}
        if (
            is_project_source
            and isinstance(existing_target_meta, dict)
            and existing_target_meta.get("project_id") == project_id
        ):
            for runtime_key in ("runtime_startup_state", "runtime_startup_error"):
                if runtime_key in existing_target_meta:
                    merged[runtime_key] = existing_target_meta[runtime_key]
        for key in _MANAGED_META_KEYS:
            if key in payload:
                merged[key] = payload[key]
            else:
                merged.pop(key, None)
        return merged

    state.runtime_registry.update_plugin_meta(
        resolved_id,
        _merge_registered_meta,
        remove_if_none=True,
        always_invalidate=True,
    )
    if read_error is not None:
        raise read_error
    if removed_project_concurrently:
        raise ServerDomainError(
            code="PLUGIN_CONFIG_NOT_FOUND",
            message=f"Plugin '{record.plugin_id}' configuration not found",
            status_code=404,
            details={"plugin_id": record.plugin_id},
        )
    return resolved_id, payload


def _remove_config_path_aliases_sync(
    config_path: Path,
    *,
    keep_plugin_id: str,
    read_cache: PathResolutionCache | None = None,
) -> list[str]:
    resolved_path = _resolve_config_path(config_path, read_cache=read_cache)
    running_ids = _list_running_plugin_ids_sync()

    def _prune_aliases(plugins_map: dict[str, dict[str, Any]]) -> tuple[list[str], list[str]]:
        removed_ids: list[str] = []
        kept_ids: list[str] = []
        for plugin_id, raw_meta in list(plugins_map.items()):
            if plugin_id == keep_plugin_id or not isinstance(raw_meta, dict):
                continue
            if _resolve_meta_config_path(raw_meta, read_cache=read_cache) != resolved_path:
                continue
            if plugin_id in running_ids:
                preserved = dict(raw_meta)
                preserved["runtime_source_missing"] = True
                plugins_map[plugin_id] = preserved
                kept_ids.append(plugin_id)
                continue
            plugins_map.pop(plugin_id, None)
            removed_ids.append(plugin_id)
        return kept_ids, removed_ids

    _kept_running, removed = state.runtime_registry.update_plugins_batch(_prune_aliases)
    return removed


def _remove_stale_plugin_metadata_sync(
    stale_ids: set[str],
    *,
    running_ids: set[str],
) -> tuple[list[str], list[str]]:
    def _prune_stale(plugins_map: dict[str, dict[str, Any]]) -> tuple[list[str], list[str]]:
        removed_ids: list[str] = []
        kept_ids: list[str] = []
        for plugin_id in sorted(stale_ids):
            raw_meta = plugins_map.get(plugin_id)
            if not isinstance(raw_meta, dict):
                continue
            if plugin_id in running_ids:
                raw_meta["runtime_source_missing"] = True
                plugins_map[plugin_id] = raw_meta
                kept_ids.append(plugin_id)
                continue
            plugins_map.pop(plugin_id, None)
            removed_ids.append(plugin_id)
        return kept_ids, removed_ids

    kept_running, removed = state.runtime_registry.update_plugins_batch(_prune_stale)
    return removed, kept_running


def _collect_missing_plugin_ids_sync(
    existing_snapshot: dict[str, dict[str, object]],
    *,
    roots: tuple[Path, ...] | None = None,
    read_cache: PathResolutionCache | None = None,
) -> set[str]:
    """Detect registered plugins whose active catalog entry is gone.

    Checks against active :class:`PluginCodeCatalog` entries rather than solely
    ``not config_path.exists()``, because a superseded or uninstalled ``.g/``
    generation may briefly remain on disk pending asynchronous GC.
    """
    resolved_roots = tuple(PLUGIN_CONFIG_ROOTS) if roots is None else roots
    catalog = _catalog_for_roots(resolved_roots, read_cache=read_cache)
    active_paths = set(
        _collect_catalog_manifest_paths_sync(
            resolved_roots,
            read_cache=read_cache,
        )
    )
    missing_ids: set[str] = set()
    for plugin_id, meta in existing_snapshot.items():
        config_path_obj = meta.get("config_path")
        if not isinstance(config_path_obj, str) or not config_path_obj:
            continue
        raw_path = Path(config_path_obj)
        if raw_path in active_paths and raw_path.exists():
            continue
        config_path = _resolve_config_path(raw_path, read_cache=read_cache)
        if not config_path.exists():
            missing_ids.add(plugin_id)
            continue
        if (
            meta.get("source") != PROJECT_SOURCE
            and catalog.is_managed_code_path(config_path.parent)
            and config_path not in active_paths
        ):
            missing_ids.add(plugin_id)
    return missing_ids


def _move_autostart_gate_to_runtime_id(
    declared_plugin_id: str,
    runtime_plugin_id: str,
    *,
    declared_id_is_taken: bool = False,
) -> None:
    """Re-key a pending approval when the registry renames a plugin.

    The install gate can only write the id the manifest declares; the runtime id
    is decided here, and a second plugin declaring an id that is already taken
    gets a suffix (``demo`` -> ``demo_1``). The autostart check asks about the
    runtime id, so the record written at install time missed it entirely and the
    freshly installed code was free to start itself (codex).

    Moving rather than copying: the store is keyed by id, so a copy would leave
    a record under ``demo`` that belongs to nobody — it would hold back whichever
    plugin owns that id (one it may have earned long ago), and approving it through
    that plugin's auto-start switch would silently approve this one. After the
    move each record belongs to exactly one runtime plugin.
    """
    if not declared_plugin_id or declared_plugin_id == runtime_plugin_id:
        return
    if is_autostart_approved(declared_plugin_id):
        return
    if not mark_autostart_pending(runtime_plugin_id):
        # If recording fails, do not publish this renamed entry. Retaining only the declared ID fails to block:
        # registration/autostart selection use runtime IDs, where missing records imply approval. Newly installed,
        # unapproved code would autostart next launch (coderabbit). Raise and fail registration for this plugin
        # this round; per-record refresh recovery leaves other plugins unaffected.
        logger.error(
            "could not move the pending approval from {} to its runtime id {}; "
            "refusing to register the renamed plugin",
            declared_plugin_id,
            runtime_plugin_id,
        )
        raise ServerDomainError(
            code="PLUGIN_AUTOSTART_GATE_UNAVAILABLE",
            message=(
                "cannot record the renamed plugin as awaiting approval; refusing "
                "to register code that would autostart unapproved"
            ),
            status_code=500,
            details={
                "plugin_id": declared_plugin_id,
                "runtime_plugin_id": runtime_plugin_id,
            },
        )
    if declared_id_is_taken:
        # The declared ID may already be another plugin's runtime ID, and its record may belong to that
        # plugin, also potentially unapproved (codex). Moving it would approve that plugin. Copy instead:
        # retain blocking records for both, clearing only the one whose independent autostart switch is approved.
        return
    if not clear_autostart_pending(declared_plugin_id):
        logger.error(
            "pending approval moved to {} but the record under {} could not be "
            "cleared; the plugin holding that id may need explicit auto-start approval",
            runtime_plugin_id,
            declared_plugin_id,
        )


def _dependency_field(dep_obj: object, name: str) -> object:
    """Read a field from either a dependency mapping or a ``PluginDependency`` object."""
    return dep_obj.get(name) if isinstance(dep_obj, Mapping) else getattr(dep_obj, name, None)


def _get_autostart_plugin_ids_sync() -> list[str]:
    from plugin.server.application.runtime.lazy_activation_service import (
        get_lazy_activation_service,
    )
    from plugin.server.infrastructure.tenant_policy import get_tenant_policy_store

    lazy_service = get_lazy_activation_service()
    try:
        policy_snapshot = get_tenant_policy_store().policy_snapshot()
    except Exception:
        policy_snapshot = None

    all_eligible: dict[str, dict[str, Any]] = {}
    deferred_ids: set[str] = set()
    with state.acquire_plugins_read_lock():
        for plugin_id, raw_meta in state.plugins.items():
            if not isinstance(plugin_id, str) or not isinstance(raw_meta, dict):
                continue
            if raw_meta.get("source") == PROJECT_SOURCE:
                continue
            if raw_meta.get("runtime_enabled") is False:
                continue
            if raw_meta.get("runtime_auto_start") is not True:
                continue
            if raw_meta.get("runtime_load_state") == "failed":
                continue
            if raw_meta.get("runtime_source_missing") is True:
                continue
            if not is_autostart_approved(plugin_id):
                # Only plugins with explicit autostart enabled are candidates.
                # Newly installed plugins must also be approved before autostart;
                # existing enabled plugins without a pending record remain approved.
                continue
            all_eligible[plugin_id] = dict(raw_meta)
            if lazy_service.should_defer_autostart_sync(
                plugin_id,
                raw_meta,
                policy_snapshot=policy_snapshot,
            ):
                deferred_ids.add(plugin_id)

    candidates = set(all_eligible) - deferred_ids
    # Keep any on-demand dependency provider in eager autostart when an eager
    # plugin depends on it (by id, providers, entry, or custom_event), so
    # dependency checks never fail during startup.
    if deferred_ids and candidates:
        deferred_by_entry: dict[str, set[str]] = {}
        deferred_by_event_key: dict[str, set[str]] = {}
        for dpid in deferred_ids:
            preview = all_eligible.get(dpid, {}).get("entries_preview")
            if not isinstance(preview, list):
                continue
            for item in preview:
                if not isinstance(item, Mapping):
                    continue
                eid = item.get("id")
                if isinstance(eid, str) and eid.strip():
                    eid_s = eid.strip()
                    deferred_by_entry.setdefault(eid_s, set()).add(dpid)
                    deferred_by_entry.setdefault(f"{dpid}:{eid_s}", set()).add(dpid)
                    deferred_by_entry.setdefault(f"{dpid}.{eid_s}", set()).add(dpid)
                ekey = item.get("event_key")
                if isinstance(ekey, str) and ekey.strip():
                    deferred_by_event_key.setdefault(ekey.strip(), set()).add(dpid)

        frontier = list(candidates)
        while frontier and deferred_ids:
            cur_id = frontier.pop()
            deps = all_eligible.get(cur_id, {}).get("dependencies")
            if not isinstance(deps, list):
                continue
            matched: set[str] = set()
            for dep in deps:
                if _dependency_field(dep, "conflicts") is True:
                    continue
                dep_id = _dependency_field(dep, "id")
                if isinstance(dep_id, str) and dep_id in deferred_ids:
                    matched.add(dep_id)
                dep_providers = _dependency_field(dep, "providers")
                if isinstance(dep_providers, list):
                    for prov in dep_providers:
                        if isinstance(prov, str) and prov in deferred_ids:
                            matched.add(prov)
                dep_entry = _dependency_field(dep, "entry")
                if isinstance(dep_entry, str) and dep_entry.strip():
                    entry_ref = dep_entry.strip()
                    matched.update(deferred_by_entry.get(entry_ref, ()))
                    matched.update(deferred_by_event_key.get(entry_ref, ()))
                    if ":" in entry_ref:
                        owner_id = entry_ref.split(":", 1)[0].strip()
                        if owner_id in deferred_ids:
                            matched.add(owner_id)
                dep_custom = _dependency_field(dep, "custom_event")
                if isinstance(dep_custom, str) and dep_custom.strip():
                    parts = dep_custom.strip().split(":")
                    if len(parts) >= 3 and parts[0] in deferred_ids:
                        matched.add(parts[0])
                    elif len(parts) == 2:
                        # Plugins with @custom_event handlers are already kept out
                        # of standby by push-capability detection; only pull a
                        # deferred plugin if its metadata explicitly declares a
                        # matching custom event.
                        target_etype, target_eid = parts[0].strip(), parts[1].strip()
                        for dpid in deferred_ids:
                            dmeta = all_eligible.get(dpid, {})
                            declared = dmeta.get("custom_events")
                            if isinstance(declared, list):
                                for ce in declared:
                                    if isinstance(ce, str) and ce.strip() == f"{target_etype}:{target_eid}":
                                        matched.add(dpid)
                                    elif (
                                        isinstance(ce, Mapping)
                                        and str(ce.get("event_type") or "").strip() == target_etype
                                        and str(ce.get("id") or "").strip() == target_eid
                                    ):
                                        matched.add(dpid)
            for mpid in matched:
                if mpid in deferred_ids:
                    deferred_ids.remove(mpid)
                    candidates.add(mpid)
                    frontier.append(mpid)

    reg = getattr(state, "runtime_registry", None)
    mark_standby = getattr(reg, "mark_standby_plugins", None) if reg is not None else None
    if callable(mark_standby):
        mark_standby(deferred_ids, demote_ids=candidates)

    return _build_ordered_plugin_ids_sync(candidates)


def _dependency_declaring_runtime_plugin_ids() -> set[str]:
    """Plugins declaring dependencies, mapped to runtime IDs.

    Concurrent autostart must ask this first: dependency checks in ``core/dependency.py``
    (``_check_plugin_dependency`` / ``_find_plugins_by_entry``) read
    state.event_handlers, requiring dependency providers to have started and registered handlers,
    not merely exist in the registry. ``_get_autostart_plugin_ids_sync`` already returns
    topological order through ``_build_ordered_plugin_ids_sync``, naturally putting providers first serially.
    Concurrent startup can check dependents before same-batch providers register, producing
    new PLUGIN_DEPENDENCY_CHECK_FAILED failures absent from serial execution.

    Thus only plugins without declared dependencies enter the concurrent group.
    Keep dependent plugins in a second group, starting serially in existing topological order to preserve semantics.
    """
    # Discovery retains every registered source under its runtime ID, including
    # renamed copies of a duplicate manifest ID. The ordering contexts instead
    # keep only one source per declared ID, so using them here loses a renamed
    # copy's own dependency declarations.
    registered_snapshot = _get_registered_plugin_snapshot_sync()
    return {
        plugin_id
        for plugin_id, meta in registered_snapshot.items()
        if meta.get("dependencies")
    }


def _get_autostart_plugin_groups_sync() -> tuple[list[str], list[str]]:
    """Split autostart into concurrent and ordered groups, each preserving existing topological order.

    Their union equals ``_get_autostart_plugin_ids_sync()``. The ordered group's relative
    order is unchanged, and it follows the entire concurrent group. If no plugin declares dependencies
    (as with all 12 built-ins), the second group is empty and all start concurrently.
    """
    ordered = _get_autostart_plugin_ids_sync()
    if len(ordered) < 2:
        # With 0 or 1 item, concurrency is pointless and extra context collection unnecessary.
        return list(ordered), []
    declaring = _dependency_declaring_runtime_plugin_ids()
    if not declaring:
        return list(ordered), []
    independent = [plugin_id for plugin_id in ordered if plugin_id not in declaring]
    dependent = [plugin_id for plugin_id in ordered if plugin_id in declaring]
    return independent, dependent


def _reconcile_standby_states_sync(plugin_ids: Sequence[str] | None = None) -> None:
    """Best-effort sync of ``STANDBY`` / ``REGISTERED`` states using effective activation config."""
    try:
        from plugin.server.application.runtime.lazy_activation_service import (
            get_lazy_activation_service,
        )

        get_lazy_activation_service().reconcile_standby_states_sync(plugin_ids)
    except Exception:
        # Best-effort standby reconciliation; never fail metadata refresh.
        pass


class PluginRegistryService:
    @serialized_plugin_operation
    async def refresh_registry(self) -> dict[str, object]:
        """Rebuild the registry from what is on disk.

        There is no ``force`` any more because there is no cache to bypass: a
        refresh reads each plugin's manifest and packaged metadata every time.
        The flag used to mean "re-import the plugins instead of trusting the
        memoised scan", and refreshing never imports anything now.
        """
        return await asyncio.to_thread(self._refresh_registry_sync)

    @serialized_plugin_operation
    async def refresh_plugin(self, plugin_id: str) -> dict[str, object]:
        """Rebuild one plugin's registry entry from what is on disk."""
        return await asyncio.to_thread(self._refresh_plugin_sync, plugin_id)

    async def refresh_plugin_under_lock(
        self,
        plugin_id: str,
        *,
        operation_scope: _HeldPluginOperationLock | None = None,
    ) -> dict[str, object]:
        """Rebuild one plugin's registry entry within an active operation lock scope."""
        if operation_scope is not None:
            operation_scope.require_active()
        elif not _operation_lock_is_held_by_current_task():
            return await self.refresh_plugin(plugin_id)
        return await asyncio.to_thread(self._refresh_plugin_sync, plugin_id)

    async def validate_plugin_runtime_source(
        self,
        *,
        plugin_id: str,
        config_path: Path,
    ) -> None:
        await asyncio.to_thread(
            _validate_plugin_runtime_source_sync,
            plugin_id,
            config_path,
        )

    async def list_autostart_plugin_ids(self) -> list[str]:
        return await asyncio.to_thread(_get_autostart_plugin_ids_sync)

    async def list_autostart_plugin_groups(self) -> tuple[list[str], list[str]]:
        """Concurrent and ordered groups; see ``_get_autostart_plugin_groups_sync``.

        For autostart batches: the first group's independent subprocesses can start together without GIL constraints;
        the second starts serially only after all first-group handlers register.
        """
        return await asyncio.to_thread(_get_autostart_plugin_groups_sync)

    async def order_plugin_ids(self, plugin_ids: list[str]) -> list[str]:
        return await asyncio.to_thread(self._order_plugin_ids_sync, plugin_ids)

    def _refresh_registry_sync(self) -> dict[str, object]:
        read_cache = PathResolutionCache()
        roots = tuple(PLUGIN_CONFIG_ROOTS)
        _prepare_plugin_import_roots(roots, logger)

        added: list[str] = []
        updated: list[str] = []
        unchanged: list[str] = []
        refreshed_ids: set[str] = set()
        # Lock disk reads, existing snapshots, and publication together. Locking only publication lets overlapping
        # refreshes read the same old snapshot outside the lock, then reconcile serially using
        # stale existing_snapshot and delete the previous refresh's new records as extras
        # (codex). Disk reads now take milliseconds, so locking them costs little.
        with _REGISTRY_REFRESH_LOCK:
            existing_snapshot = _get_registered_plugin_snapshot_sync()
            running_ids = _list_running_plugin_ids_sync()
            snapshot = _discover_registry_snapshot_sync(roots, read_cache=read_cache)
            failed = [
                {
                    "plugin_id": item.plugin_id or "",
                    "config_path": str(item.config_path),
                    "error": item.error,
                }
                for item in snapshot.failures
            ]

            for record in snapshot.records:
                try:
                    previous_runtime_plugin_id = (
                        _find_existing_runtime_plugin_id_by_config_path(
                            record.config_path,
                            existing_snapshot,
                            read_cache=read_cache,
                        )
                    )
                    if record.meta_payload.get("shadowed_builtin_path"):
                        # A valid user override always owns the declared ID. Clean
                        # up aliases left by the legacy conflict renamer instead of
                        # perpetuating ``study_companion_1``.
                        previous_runtime_plugin_id = record.plugin_id
                    previous_plugin_id = previous_runtime_plugin_id or record.plugin_id
                    previous_managed = _select_managed_fields(existing_snapshot.get(previous_plugin_id, {}))
                    resolved_id, payload = _apply_discovery_record_sync(
                        record,
                        existing_snapshot=existing_snapshot,
                        preferred_runtime_plugin_id=previous_runtime_plugin_id,
                        read_cache=read_cache,
                    )
                    if record.meta_payload.get("shadowed_builtin_path"):
                        _remove_config_path_aliases_sync(
                            record.config_path,
                            keep_plugin_id=resolved_id,
                            read_cache=read_cache,
                        )
                    refreshed_ids.add(resolved_id)
                    current_managed = _select_managed_fields(payload)
                    if resolved_id not in existing_snapshot:
                        added.append(resolved_id)
                    elif previous_managed == current_managed:
                        unchanged.append(resolved_id)
                    else:
                        updated.append(resolved_id)
                except ServerDomainError as exc:
                    if (
                        record.meta_payload.get("source") == PROJECT_SOURCE
                        and exc.code == "PLUGIN_CONFIG_NOT_FOUND"
                    ):
                        continue
                    failed.append(
                        {
                            "plugin_id": record.plugin_id,
                            "config_path": str(record.config_path),
                            "error": exc.message,
                        }
                    )
                except Exception as exc:
                    logger.warning(
                        "refresh_registry failed for plugin {}: err_type={}, err={}",
                        record.plugin_id,
                        type(exc).__name__,
                        str(exc),
                    )
                    failed.append(
                        {
                            "plugin_id": record.plugin_id,
                            "config_path": str(record.config_path),
                            "error": str(exc),
                        }
                    )

            from plugin.server.infrastructure import authoring_project_store

            try:
                active_project_ids = {
                    rec.project_id for rec in authoring_project_store.list_records()
                }
            except ServerDomainError:
                active_project_ids = None

            missing_ids = _collect_missing_plugin_ids_sync(existing_snapshot)
            if active_project_ids is not None:
                for plugin_id, meta in existing_snapshot.items():
                    if meta.get("source") != PROJECT_SOURCE:
                        continue
                    project_id = meta.get("project_id")
                    if (
                        isinstance(project_id, str)
                        and project_id
                        and project_id not in active_project_ids
                    ):
                        missing_ids.add(plugin_id)
            missing_ids -= refreshed_ids
            removed, removed_running = _remove_stale_plugin_metadata_sync(missing_ids, running_ids=running_ids)
            _reconcile_standby_states_sync(tuple(refreshed_ids))
            return {
                "success": not failed,
                "added": added,
                "updated": updated,
                "removed": removed,
                "removed_running": removed_running,
                "unchanged": unchanged,
                "failed": failed,
                "shadowed": [
                    {
                        "plugin_id": record.plugin_id,
                        "config_path": str(record.config_path),
                        "source": _source_for_config_path(
                            record.config_path, read_cache=read_cache
                        ),
                    }
                    for record in snapshot.shadowed
                ],
                "scanned_count": len(snapshot.records) + len(snapshot.failures),
            }

    def _refresh_plugin_sync(self, plugin_id: str) -> dict[str, object]:
        read_cache = PathResolutionCache()
        normalized_plugin_id = plugin_id.strip()
        if not is_valid_plugin_id(normalized_plugin_id):
            raise ServerDomainError(
                code="PLUGIN_INVALID_ID",
                message="Invalid plugin id",
                status_code=400,
                details={"plugin_id": plugin_id},
            )

        # Hold one lock across disk reads, existing snapshot reads, and publication. Single-plugin refresh previously
        # locked only publication, reading existing_snapshot outside to determine previous_runtime_
        # plugin_id, previous_managed, and source_replacement. Any intervening full refresh
        # invalidated that snapshot (coderabbit / codex), and concurrent
        # start_plugin -> refresh_plugin versus reload_all_plugins -> refresh_registry
        # is not unusual.
        with _REGISTRY_REFRESH_LOCK:
            roots = tuple(PLUGIN_CONFIG_ROOTS)
            existing_snapshot = _get_registered_plugin_snapshot_sync()
            _prepare_plugin_import_roots(roots, logger)
            existing_config_path = _resolve_meta_config_path(
                existing_snapshot.get(normalized_plugin_id), read_cache=read_cache
            )
            record = _project_source_for_plugin_sync(
                normalized_plugin_id, read_cache=read_cache
            )
            # A project that no longer loads must not fall back to being
            # parsed as an ordinary external plugin.
            was_project = (
                project_source_dir(existing_snapshot.get(normalized_plugin_id)) is not None
            )
            if record is None and not was_project and (
                existing_config_path is not None
                and existing_config_path.exists()
                and not _config_path_belongs_to_roots(
                    existing_config_path, roots, read_cache=read_cache
                )
            ):
                ctx = _parse_single_plugin_config(
                    existing_config_path,
                    set(),
                    logger,
                    materialize_runtime_config=False,
                    read_cache=read_cache,
                )
                if ctx is not None:
                    record = _build_discovery_record_from_context(ctx)
            elif record is None and not was_project:
                discovery = _discover_registry_snapshot_sync(
                    roots, read_cache=read_cache, refresh_id=normalized_plugin_id,
                )
                for failure in discovery.failures:
                    if failure.error_code and failure.plugin_id == normalized_plugin_id:
                        raise ServerDomainError(
                            code=failure.error_code,
                            message=failure.error_code,
                            status_code=500,
                            details={"plugin_id": normalized_plugin_id},
                        )
                record = next(
                    (
                        item
                        for item in discovery.records
                        if existing_config_path is not None
                        and _resolve_config_path(
                            item.config_path, read_cache=read_cache
                        )
                        == existing_config_path
                    ),
                    None,
                )
                if record is None:
                    record = next(
                        (item for item in discovery.records if item.plugin_id == normalized_plugin_id),
                        None,
                    )
            config_path = record.config_path if record is not None else None
            if config_path is None:
                raise ServerDomainError(
                    code="PLUGIN_CONFIG_NOT_FOUND",
                    message=f"Plugin '{normalized_plugin_id}' configuration not found",
                    status_code=404,
                    details={"plugin_id": normalized_plugin_id},
                )

            previous_runtime_plugin_id = (
                _find_existing_runtime_plugin_id_by_config_path(
                    config_path,
                    existing_snapshot,
                    read_cache=read_cache,
                )
            )
            if record.meta_payload.get("shadowed_builtin_path"):
                previous_runtime_plugin_id = record.plugin_id
            previous_plugin_id = previous_runtime_plugin_id or normalized_plugin_id
            previous_managed = _select_managed_fields(existing_snapshot.get(previous_plugin_id, {}))
            resolved_id, payload = _apply_discovery_record_sync(
                record,
                existing_snapshot=existing_snapshot,
                preferred_runtime_plugin_id=previous_runtime_plugin_id,
                read_cache=read_cache,
            )
            if record.meta_payload.get("shadowed_builtin_path"):
                _remove_config_path_aliases_sync(
                    config_path, keep_plugin_id=resolved_id, read_cache=read_cache
                )
            current_managed = _select_managed_fields(payload)
            status = "added"
            if previous_plugin_id in existing_snapshot:
                status = "unchanged" if previous_managed == current_managed else "updated"
            _reconcile_standby_states_sync((resolved_id,))

            return {
                "success": True,
                "plugin_id": resolved_id,
                "original_plugin_id": normalized_plugin_id,
                "status": status,
                "config_path": str(config_path),
            }

    def _order_plugin_ids_sync(
        self, plugin_ids: list[str], *, read_cache: PathResolutionCache | None = None
    ) -> list[str]:
        return _build_ordered_plugin_ids_sync(
            {plugin_id for plugin_id in plugin_ids if isinstance(plugin_id, str)},
            read_cache=read_cache,
        )
