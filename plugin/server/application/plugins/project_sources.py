"""Workbench projects as external plugin sources.

A project is a plugin source directory outside the managed plugin roots. Its
identity lives in the workbench store; everything else is read from the source
itself whenever it is needed. Discovery, lifecycle, hot reload and builds treat
these sources like the source plugins under ``plugin/plugins``, except that they
never start automatically and they are imported from their own directory.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from plugin import settings
from plugin.core.entry_points import (
    describe_plugin_entry_directory_mismatch,
    normalize_plugin_entry_point,
    plugin_package_matches_directory,
)
from plugin.server.domain.normalization import is_valid_plugin_id
from plugin.utils.source_paths import iter_plugin_python_files

PROJECT_SOURCE = "project"


def same_source_directory(left: str | Path, right: str | Path) -> bool:
    """Compare existing source directories, including symlink and case aliases.

    Missing paths carry no filesystem identity: a moved directory cannot be
    recovered from an old pathname alone.
    """
    try:
        return Path(left).samefile(right)
    except OSError:
        return False


@dataclass(frozen=True)
class SourceMetadata:
    plugin_id: str
    name: str
    version: str
    entry: str


@dataclass(frozen=True)
class ProjectSource:
    project_id: str
    plugin_id: str
    source_dir: Path


@dataclass(frozen=True)
class ProjectSourceFailure:
    project_id: str
    source_dir: Path
    error: str


def _load_plugin_source(source_dir: Path):
    from plugin.neko_plugin_cli.core.plugin_source import load_plugin_source

    return load_plugin_source(source_dir)


def managed_roots() -> tuple[Path, ...]:
    return tuple(
        Path(root).resolve()
        for root in (*settings.PLUGIN_CONFIG_ROOTS, settings.get_plugin_state_root())
    )


def inspect_source_directory(source_dir: Path) -> SourceMetadata:
    """Validate a resolved project directory without importing it.

    Raises ``ValueError`` with an English diagnostic when the directory cannot
    be loaded as an external source plugin.
    """
    if not source_dir.is_dir():
        raise ValueError("Project directory does not exist or is not accessible")
    for root in managed_roots():
        if source_dir.is_relative_to(root) or root.is_relative_to(source_dir):
            raise ValueError(f"Project directory overlaps a managed plugin directory: {root}")
    try:
        source = _load_plugin_source(source_dir)
    except (OSError, TypeError, KeyError) as exc:
        raise ValueError(str(exc)) from exc
    if not is_valid_plugin_id(source.plugin_id):
        raise ValueError(f"Invalid plugin ID: {source.plugin_id!r}")
    # A plugin ID doubles as the Python package name (cache eviction, CLI paths and
    # module keys all build ``plugins.<id>`` from it), so it must be an identifier
    # and may not carry a dash (#3724). Only the *directory* may be kebab-case.
    if not source.plugin_id.isidentifier():
        raise ValueError(
            f"Plugin ID must be a snake_case Python identifier without '-': "
            f"{source.plugin_id!r}"
        )
    if not plugin_package_matches_directory(source.plugin_id, source_dir.name):
        raise ValueError(
            f"Project directory must be named after its plugin ID '{source.plugin_id}' "
            f"(a '-' in the directory may stand for '_'), not '{source_dir.name}'"
        )
    entry = source.plugin_toml.get("plugin", {}).get("entry", "")
    if not isinstance(entry, str) or ":" not in entry:
        raise ValueError("plugin.entry must name a module and class")
    manifest = source_dir / "plugin.toml"
    entry = normalize_plugin_entry_point(
        entry, config_path=manifest, builtin_plugin_root=settings.BUILTIN_PLUGIN_CONFIG_ROOT
    )
    mismatch = describe_plugin_entry_directory_mismatch(entry, config_path=manifest)
    if mismatch:
        raise ValueError(mismatch)
    module, class_name = entry.split(":", 1)
    parts = module.split(".")
    if (
        parts[0] != "plugins"
        or len(parts) < 2
        or parts[1] != source.plugin_id
        or not all(part.isidentifier() for part in parts[2:])
        or not class_name.isidentifier()
    ):
        raise ValueError(
            "Entry must use plugins.<plugin.id>[.<module>]:<class> with a package "
            "identical to plugin.id"
        )
    module_dir = source_dir.joinpath(*parts[2:])
    candidates = [module_dir / "__init__.py"]
    if len(parts) > 2:
        candidates.append(module_dir.with_suffix(".py"))
    if not any(path.is_file() and path.resolve().is_relative_to(source_dir) for path in candidates):
        raise ValueError(f"Entry Python source not found for {entry}")
    return SourceMetadata(source.plugin_id, source.name, source.version, entry)


def preflight_source(source_dir: Path, plugin_id: str) -> None:
    """Check a source tree before replacing a healthy process; never imports it.

    Raises ``ValueError`` when the manifest, entry, dependencies or any
    plugin-owned ``.py`` file would fail to load.
    """
    from dataclasses import replace

    from plugin.core.registry import _parse_single_plugin_config
    from plugin.server.application.plugins.registry_service import (
        _build_discovery_payload,
        logger,
    )

    ctx = _parse_single_plugin_config(source_dir / "plugin.toml", set(), logger)
    if ctx is None or ctx.pid != plugin_id:
        raise ValueError("Plugin manifest could not be validated")
    payload = _build_discovery_payload(replace(ctx, enabled=True), plugin_id=ctx.pid)
    if payload.get("runtime_load_state") == "failed":
        raise ValueError(str(payload.get("runtime_load_error_message")))

    try:
        for path in iter_plugin_python_files(source_dir):
            relative = path.relative_to(source_dir)
            if not path.resolve().is_relative_to(source_dir):
                raise ValueError(f"Python source escapes the project directory: {relative}")
            compile(path.read_bytes(), str(path), "exec")
    except (SyntaxError, OSError) as exc:
        raise ValueError(str(exc)) from exc


def list_project_sources_sync() -> tuple[list[ProjectSource], list[ProjectSourceFailure]]:
    """Return loadable project sources; a plugin ID is owned by its first project.

    Raises the store's ``ServerDomainError`` when the workbench store itself
    cannot be read.
    """
    from plugin.server.infrastructure import authoring_project_store as store

    sources: list[ProjectSource] = []
    failures: list[ProjectSourceFailure] = []
    owners: dict[str, Path] = {}
    for record in store.list_records():
        try:
            metadata = inspect_source_directory(record.source_dir)
        except ValueError as exc:
            failures.append(ProjectSourceFailure(record.project_id, record.source_dir, str(exc)))
            continue
        owner = owners.get(metadata.plugin_id)
        if owner is not None:
            failures.append(
                ProjectSourceFailure(
                    record.project_id,
                    record.source_dir,
                    f"Plugin ID '{metadata.plugin_id}' is already provided by {owner}",
                )
            )
            continue
        owners[metadata.plugin_id] = record.source_dir
        sources.append(ProjectSource(record.project_id, metadata.plugin_id, record.source_dir))
    return sources, failures


def project_source_dir(meta: object) -> Path | None:
    """Source directory of a registry entry that comes from a workbench project."""
    if not isinstance(meta, dict) or meta.get("source") != PROJECT_SOURCE:
        return None
    raw = meta.get("source_dir")
    return Path(raw) if isinstance(raw, str) and raw else None


def development_project_ids() -> dict[str, bool] | None:
    """Development state of every workbench project by ID; None when unknown.

    In development, a project's plugin is kept away from the task brain, the
    main dialogue and automatic hot reload (familiars still call it through
    the gateway). The state lives in the workbench store, read on every call
    so a change applies without a registry refresh. None means the store
    cannot be read: callers then treat every project plugin as in
    development, the side that keeps an unfinished plugin out of reach.
    """
    from plugin.server.domain.errors import ServerDomainError
    from plugin.server.infrastructure import authoring_project_store as store

    try:
        records = store.list_records()
    except ServerDomainError:
        return None
    return {record.project_id: record.in_development for record in records}


def _below_plugin_dev(source_dir: Path) -> bool:
    """Whether ``source_dir`` lies below the directory familiars write plugins to.

    Undecidable paths count as below it, again the side that keeps an
    unfinished plugin out of reach.
    """
    from utils.config_manager import get_plugin_dev_directory

    try:
        return source_dir.resolve().is_relative_to(get_plugin_dev_directory().resolve())
    except Exception:  # noqa: BLE001 - any failure to decide is the safe default
        return True


def meta_in_development(meta: object, development: Mapping[str, bool] | None) -> bool:
    """Whether a registry entry is a workbench project plugin in development.

    A project plugin without a record of its own (the store file is gone, or
    no longer lists it) defaults to in development when its source lies in
    ``plugin_dev``; any other project plugin without a record does not.
    """
    source_dir = project_source_dir(meta)
    if source_dir is None:
        return False
    if development is None:
        return True
    project_id = meta.get("project_id")  # type: ignore[union-attr]
    if isinstance(project_id, str) and project_id in development:
        return development[project_id]
    return _below_plugin_dev(source_dir)


def plugin_in_development(plugin_id: str) -> bool:
    """Whether the registered plugin ``plugin_id`` comes from a project in development."""
    from plugin.core.state import state

    with state.acquire_plugins_read_lock():
        meta = state.plugins.get(plugin_id)
        meta = dict(meta) if isinstance(meta, dict) else None
    if project_source_dir(meta) is None:
        return False
    return meta_in_development(meta, development_project_ids())
