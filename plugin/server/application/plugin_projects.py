"""Authoring workbench projects: scaffold creation and the persistent project list.

Registered projects are the external plugin sources of the runtime: discovery
loads them like source plugins but never starts them automatically. Listed
attributes are read from each project's ``plugin.toml`` on demand; only
identities are persisted. Every failure leaves this module as a
``ServerDomainError`` with a ``ProjectErrorCode``.
"""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
import json
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import tomli_w

from utils.file_utils import atomic_write_text

from plugin.neko_plugin_cli.core.project import (
    ProjectCreationError,
    create_project,
    prepare_project,
)
from plugin.neko_plugin_cli.core.toml_utils import load_toml
from plugin.neko_plugin_cli.templates.agent_kit import AgentKitUnavailableError
from plugin import settings
from plugin.core.entry_points import plugin_package_matches_directory
from plugin.core.state import state
from plugin.logging_config import get_logger
from plugin.server.application.plugin_project_commands import project_operation, run_cli
from plugin.server.application.plugin_tool_environment import (
    ToolEnvironmentError,
    tool_environment,
)
from plugin.server.application.plugins._env_budgets import env_seconds
from plugin.server.application.plugins.code_catalog import (
    PluginCodeCatalog,
    _normalize_rel_key,
    is_symlink_or_reparse_point,
)
from plugin.server.application.plugins.operation_lock import (
    PluginOperationBusy,
    serialized_plugin_operation,
)
from plugin.server.application.plugins.project_sources import (
    inspect_source_directory,
    project_source_dir,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.domain.plugin_project_errors import ProjectErrorCode as Code
from plugin.server.domain.plugin_project_errors import project_error
from plugin.server.infrastructure import authoring_project_store as store
from plugin.server.infrastructure.host_state_store import HostStateStore
from utils import native_directory

logger = get_logger("server.application.plugin_projects")

PluginType = Literal["plugin", "adapter"]
ProjectStatus = Literal["ok", "missing", "invalid"]
# Whether the project directory is its familiar project's directory
# (``familiar_workdir``) or a directory right below it; None when no familiar
# project is set. An ``invalid`` binding is only reported; the record is never
# changed or removed because of it.
FamiliarBinding = Literal["valid", "invalid"]
# A familiar project: its name and its directory, always set together.
Familiar = tuple[str, Path]
# What keeps a readable project from working. Not loaded: its plugin ID belongs
# to another plugin, the directory fails the project-source rules, the runtime
# refuses its manifest, the plugin system is not running (an embedded server
# before user plugins are switched on), or it is running but has not picked the
# project up. Loaded: the registry marked its code unloadable (missing
# dependency, entry or syntax error), the last automatic reload stopped it and
# could not start it again, or it runs with a failed startup hook.
ProjectProblem = Literal[
    "id_taken",
    "source_rejected",
    "config_rejected",
    "runtime_inactive",
    "not_registered",
    "load_failed",
    "reload_failed",
    "startup_degraded",
]


@dataclass(frozen=True)
class ProjectIdentity:
    plugin_id: str
    name: str
    description: str
    author: str
    plugin_type: PluginType


@dataclass(frozen=True)
class ProjectMetadata:
    name: str
    version: str
    author: str
    description: str


@dataclass(frozen=True)
class ProjectPreview:
    plugin_id: str
    name: str
    description: str
    author: str
    plugin_type: PluginType
    version: str
    entry: str
    project_dir: str
    files: list[str]


@dataclass(frozen=True)
class CreatedProject(ProjectPreview):
    project_id: str


@dataclass(frozen=True)
class AuthoringProject:
    project_id: str
    source_dir: str
    added_at: str
    status: ProjectStatus
    # English diagnostic for ``invalid`` and for a ``problem``, when one is
    # known; the UI localizes by ``status`` and ``problem``.
    error: str | None
    plugin_id: str | None
    name: str | None
    description: str | None
    author: str | None
    plugin_type: str | None
    version: str | None
    entry: str | None
    # Whether the runtime currently provides the plugin from this project.
    loaded: bool
    running: bool
    # Set only for a readable (``ok``) project.
    problem: ProjectProblem | None
    # Workbench-only settings (``authoring_project_store``), never written
    # into the plugin itself.
    familiar_project: str | None
    familiar_workdir: str | None
    binding: FamiliarBinding | None
    in_development: bool


def source_repo_root() -> Path | None:
    # Frozen executables are not Python interpreters or source checkouts.
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        return None
    root = Path(__file__).resolve().parents[3]
    return root if (root / "pyproject.toml").is_file() else None


def _familiar_error(message: str) -> ServerDomainError:
    return project_error(Code.INVALID_FAMILIAR_PROJECT, message, 400)


def validate_familiar(name: str | None, workdir: str | None) -> Familiar | None:
    """Check a familiar project given as a name and its directory; both or neither.

    The rules are the store's (``check_familiar``), so what is written can be
    read back; a refusal is a 400 ``INVALID_FAMILIAR_PROJECT``. Surrounding
    whitespace is dropped first, the same through every entry point.
    """
    if isinstance(name, str):
        name = name.strip()
    if isinstance(workdir, str):
        workdir = workdir.strip()
    try:
        return store.check_familiar(name, workdir)
    except ValueError as exc:
        raise _familiar_error(str(exc)) from exc


def _initial_development(familiar: Familiar | None, in_development: bool | None) -> bool:
    # A project a familiar writes starts in development, one a person adds does not.
    return familiar is not None if in_development is None else in_development


def _is_same_or_child(path: Path, directory: Path) -> bool:
    return path == directory or path.parent == directory


def familiar_binding(record: store.ProjectRecord) -> FamiliarBinding | None:
    """Whether the project directory is its familiar project's directory or one right below it."""
    if record.familiar_workdir is None:
        return None
    # Directory identity as the workbench compares it elsewhere: Path equality
    # (case-insensitive on Windows) of resolved paths. The project directory is
    # stored resolved and the familiar's directory as given, so only resolved
    # paths compare a data root reached through a link; a project directory
    # that leads somewhere else resolves there and does not bind.
    try:
        source = record.source_dir.resolve()
        workdir = record.familiar_workdir.resolve()
    except (OSError, RuntimeError, ValueError):
        return "invalid"
    return "valid" if _is_same_or_child(source, workdir) else "invalid"


def _creation_error(exc: ProjectCreationError) -> ServerDomainError:
    status = 409 if exc.code == Code.PROJECT_EXISTS else 400
    return project_error(Code(exc.code), str(exc), status)


def _agent_kit_error(exc: AgentKitUnavailableError) -> ServerDomainError:
    # Missing install data, not a user input problem; the message names the fix.
    return project_error(Code.PROJECT_IO_FAILED, str(exc), 500)


def _busy_error(exc: PluginOperationBusy) -> ServerDomainError:
    return project_error(
        Code.PLUGIN_OPERATION_BUSY, f"Another plugin operation is in progress: {exc}", 409
    )


def _existing_directory(path: str, code: Code, label: str) -> Path:
    directory = Path(path).expanduser()
    if not directory.is_absolute():
        raise project_error(code, f"Select an absolute {label} on this machine", 400)
    try:
        directory = directory.resolve(strict=True)
    except OSError as exc:
        raise project_error(code, f"The {label} is unavailable", 400) from exc
    if not directory.is_dir():
        raise project_error(code, f"The {label} must be a directory", 400)
    return directory


def _spec(identity: ProjectIdentity):
    from plugin.neko_plugin_cli.templates.generator import PluginSpec

    return PluginSpec(
        plugin_id=identity.plugin_id,
        name=identity.name,
        description=identity.description,
        author_name=identity.author,
        plugin_type=identity.plugin_type,
        quick_start=True,
        features=["entry_point"],
        create_github_actions=True,
    )


def _target(parent_dir: str, identity: ProjectIdentity):
    parent = _existing_directory(parent_dir, Code.INVALID_PARENT, "parent directory")
    spec = _spec(identity)
    # The caller supplies a parent, never an executable entry or output filename.
    return spec, parent / spec.plugin_id


def _preview(spec, target: Path, files) -> ProjectPreview:
    return ProjectPreview(
        plugin_id=spec.plugin_id,
        name=spec.name,
        description=spec.description,
        author=spec.author_name,
        plugin_type=spec.plugin_type,
        version=spec.version,
        entry=spec.entry_point,
        project_dir=str(target),
        files=[Path(path).as_posix() for path in files] + [".git/"],
    )


def preview_project(parent_dir: str, identity: ProjectIdentity) -> ProjectPreview:
    spec, target = _target(parent_dir, identity)
    _require_available_plugin_id(spec.plugin_id, target)
    try:
        files = prepare_project(spec, target, repo_root=source_repo_root())
    except ProjectCreationError as exc:
        raise _creation_error(exc) from exc
    except AgentKitUnavailableError as exc:
        raise _agent_kit_error(exc) from exc
    return _preview(spec, target, files)


def _create_files(parent_dir: str, identity: ProjectIdentity) -> ProjectPreview:
    spec, target = _target(parent_dir, identity)
    _require_available_plugin_id(spec.plugin_id, target)
    try:
        written = create_project(spec, target, repo_root=source_repo_root())
    except ProjectCreationError as exc:
        raise _creation_error(exc) from exc
    except AgentKitUnavailableError as exc:
        raise _agent_kit_error(exc) from exc
    except FileExistsError as exc:
        raise project_error(Code.PROJECT_EXISTS, str(exc), 409) from exc
    except OSError as exc:
        raise project_error(Code.PROJECT_IO_FAILED, str(exc), 400) from exc
    return _preview(spec, target, [path.relative_to(target) for path in written])


async def create_and_register_project(
    parent_dir: str,
    identity: ProjectIdentity,
    *,
    familiar_project: str | None = None,
    familiar_workdir: str | None = None,
    in_development: bool | None = None,
) -> CreatedProject:
    familiar = validate_familiar(familiar_project, familiar_workdir)
    created = await asyncio.to_thread(_create_files, parent_dir, identity)
    try:
        project = await _register_locked(
            created.project_dir,
            familiar=familiar,
            in_development=_initial_development(familiar, in_development),
        )
    except (ServerDomainError, PluginOperationBusy) as exc:
        # The project stays on disk; the user decides how to proceed.
        raise project_error(
            Code.PROJECT_REGISTER_FAILED,
            f"Project was created at {created.project_dir} but could not be added "
            f"to the workbench: {exc}",
            500,
        ) from exc
    return CreatedProject(**asdict(created), project_id=project.project_id)


@dataclass(frozen=True)
class _RuntimeState:
    loaded: bool
    running: bool
    problem: ProjectProblem | None = None
    error: str | None = None


def _loaded_state(plugin_id: str, meta: dict) -> _RuntimeState:
    """The runtime facts the plugin pages also show, read from the same registry entry."""
    from plugin.server.application.plugins.lifecycle_service import (
        plugin_is_running_sync,
        plugin_needs_hot_reload_recovery,
    )

    running = plugin_is_running_sync(plugin_id)
    if meta.get("runtime_load_state") == "failed":
        return _RuntimeState(
            loaded=True,
            running=running,
            problem="load_failed",
            error=_optional_string(meta.get("runtime_load_error_message")),
        )
    if not running and plugin_needs_hot_reload_recovery(plugin_id):
        # The watcher keeps no reason; the plugin log has it.
        return _RuntimeState(loaded=True, running=False, problem="reload_failed")
    if running and meta.get("runtime_startup_state") == "degraded":
        return _RuntimeState(
            loaded=True,
            running=True,
            problem="startup_degraded",
            error=_optional_string(meta.get("runtime_startup_error")),
        )
    return _RuntimeState(loaded=True, running=running)


def _runtime_state(record: store.ProjectRecord, plugin_id: str) -> _RuntimeState:
    with state.acquire_plugins_read_lock():
        meta = state.plugins.get(plugin_id)
    if (
        project_source_dir(meta) == record.source_dir
        and isinstance(meta, dict)
        and meta.get("project_id") == record.project_id
    ):
        return _loaded_state(plugin_id, meta)
    # Discovery skips a project for one of these reasons, in this order
    # (``registry_service._discover_registry_snapshot_sync``).
    if isinstance(meta, dict):
        owner = project_source_dir(meta) or meta.get("config_path") or "another plugin"
        return _RuntimeState(
            loaded=False,
            running=False,
            problem="id_taken",
            error=f"Plugin ID '{plugin_id}' is provided by {owner}",
        )
    try:
        inspect_source_directory(record.source_dir)
    except ValueError as exc:
        return _RuntimeState(loaded=False, running=False, problem="source_rejected", error=str(exc))
    manifest_error = _manifest_error(record.source_dir, plugin_id)
    if manifest_error is not None:
        return _RuntimeState(
            loaded=False, running=False, problem="config_rejected", error=manifest_error
        )
    # The manifest is valid, so only an absent registry explains it: an
    # embedded plugin server answers HTTP before its plugin system starts
    # (agent_server starts it when user plugins are switched on).
    from plugin.server.lifecycle import lifecycle_running

    if not lifecycle_running():
        return _RuntimeState(loaded=False, running=False, problem="runtime_inactive")
    return _RuntimeState(loaded=False, running=False, problem="not_registered")


class _CapturingLogger:
    """Collects what the runtime's manifest parser reports, instead of logging it."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def _keep(self, message: object, *args: object, **_kwargs: object) -> None:
        try:
            self.messages.append(str(message).format(*args))
        except (IndexError, KeyError, ValueError):
            self.messages.append(" ".join(str(item) for item in (message, *args)))

    error = warning = _keep

    def _drop(self, *_args: object, **_kwargs: object) -> None:
        return None

    debug = info = exception = _drop

    def __getattr__(self, _name: str):
        # Any other logging call the parser makes is dropped, never an AttributeError.
        return self._drop


def _manifest_error(source_dir: Path, plugin_id: str) -> str | None:
    """Why the runtime would refuse ``plugin.toml``, with its own words; None when it accepts it."""
    from plugin.core.registry import _parse_single_plugin_config
    from plugin.server.application.plugins.registry_service import (
        _build_discovery_record_from_context,
    )

    captured = _CapturingLogger()
    try:
        ctx = _parse_single_plugin_config(
            source_dir / "plugin.toml", set(), captured, materialize_runtime_config=False
        )
        if ctx is not None and ctx.pid == plugin_id:
            _build_discovery_record_from_context(ctx)
    except Exception as exc:  # noqa: BLE001 - any refusal is reported, never raised
        return f"{type(exc).__name__}: {exc}"
    if ctx is None:
        return "; ".join(captured.messages) or "plugin.toml could not be parsed or validated"
    if ctx.pid != plugin_id:
        return f"plugin.toml declares id '{ctx.pid}', expected '{plugin_id}'"
    return None


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _view(record: store.ProjectRecord) -> AuthoringProject:
    from plugin.neko_plugin_cli.core.plugin_source import load_plugin_source

    common = {
        "project_id": record.project_id,
        "source_dir": str(record.source_dir),
        "added_at": record.added_at,
        "familiar_project": record.familiar_project,
        "familiar_workdir": (
            str(record.familiar_workdir) if record.familiar_workdir is not None else None
        ),
        "binding": familiar_binding(record),
        "in_development": record.in_development,
    }
    empty = {
        **dict.fromkeys(
            ("plugin_id", "name", "description", "author", "plugin_type", "version", "entry")
        ),
        "loaded": False,
        "running": False,
        "problem": None,
    }
    if not record.source_dir.is_dir():
        return AuthoringProject(**common, **empty, status="missing", error=None)
    try:
        source = load_plugin_source(record.source_dir)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return AuthoringProject(**common, **empty, status="invalid", error=str(exc))
    table = source.plugin_toml.get("plugin")
    table = table if isinstance(table, dict) else {}
    author = table.get("author")
    runtime = _runtime_state(record, source.plugin_id)
    return AuthoringProject(
        **common,
        loaded=runtime.loaded,
        running=runtime.running,
        problem=runtime.problem,
        status="ok",
        error=runtime.error,
        plugin_id=source.plugin_id,
        name=source.name,
        description=_optional_string(table.get("description")),
        author=_optional_string(author.get("name") if isinstance(author, dict) else author),
        plugin_type=source.package_type,
        version=source.version,
        entry=_optional_string(table.get("entry")),
    )


def list_projects_sync() -> list[AuthoringProject]:
    return [_view(record) for record in store.list_records()]


def _update_metadata_sync(
    project_id: str, metadata: ProjectMetadata
) -> tuple[store.ProjectRecord, str]:
    from plugin.neko_plugin_cli.core.plugin_source import load_plugin_source

    record = next((item for item in store.list_records() if item.project_id == project_id), None)
    if record is None:
        raise project_error(Code.PROJECT_NOT_FOUND, "Project is not in the workbench", 404)
    try:
        source = load_plugin_source(record.source_dir)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise project_error(Code.INVALID_PROJECT_DIRECTORY, str(exc), 400) from exc
    table = source.plugin_toml["plugin"]
    table.update(name=metadata.name, version=metadata.version, description=metadata.description)
    # Keep contact fields when the manifest uses an author table.
    if isinstance(table.get("author"), dict):
        table["author"]["name"] = metadata.author
    else:
        table["author"] = metadata.author
    try:
        atomic_write_text(source.plugin_toml_path, tomli_w.dumps(source.plugin_toml))
    except OSError as exc:
        raise project_error(Code.PROJECT_IO_FAILED, f"Cannot save plugin.toml: {exc}", 500) from exc
    return record, source.plugin_id


@serialized_plugin_operation
async def _update_metadata_locked(project_id: str, metadata: ProjectMetadata) -> AuthoringProject:
    record, plugin_id = await asyncio.to_thread(_update_metadata_sync, project_id, metadata)
    from plugin.server.application.plugins.registry_service import PluginRegistryService

    try:
        await PluginRegistryService().refresh_plugin(plugin_id)
    except ServerDomainError as exc:
        logger.warning("project metadata saved but registry refresh failed: {}", exc.message)
    return await asyncio.to_thread(_view, record)


async def update_project_metadata(project_id: str, metadata: ProjectMetadata) -> AuthoringProject:
    try:
        return await _update_metadata_locked(project_id, metadata)
    except PluginOperationBusy as exc:
        raise _busy_error(exc) from exc


def _installed_directory_owns_id(candidate: Path, plugin_id: str) -> bool:
    """Whether an installed plugin directory already belongs to ``plugin_id``.

    The directory name is matched with the same rule the loader uses (a kebab-case
    directory may stand for a snake-case package, and the spelling can mix both,
    e.g. ``foo-bar_baz``). The manifest decides: a directory that merely shares the
    spelling but declares another id belongs to that other plugin, so it does not
    reserve this one. An unreadable manifest fails closed and counts as an owner.
    """
    if not plugin_package_matches_directory(plugin_id, candidate.name):
        return False
    manifest = candidate / "plugin.toml"
    if not manifest.is_file():
        return False
    try:
        data = load_toml(manifest)
    except (OSError, ValueError):
        return True
    section = data.get("plugin")
    declared = section.get("id") if isinstance(section, dict) else None
    if not isinstance(declared, str) or not declared.strip():
        return True
    return declared.strip() == plugin_id


def _resolve_host_state_store() -> HostStateStore | None:
    try:
        from plugin.server.application.install_source import get_install_source_manager

        mgr = get_install_source_manager()
        host_store = getattr(mgr, "host_state_store", None) if mgr is not None else None
        if isinstance(host_store, HostStateStore):
            return host_store
    except Exception:
        pass
    return None


def _installed_root_owns_id(
    root: Path,
    plugin_id: str,
    *,
    host_state_store: HostStateStore | None = None,
) -> bool:
    """Check one installed-plugin root for ``plugin_id`` across ``.g/<8hex>/<id>`` and flat dirs."""
    resolved_root = Path(root).expanduser().resolve(strict=False)
    catalog = PluginCodeCatalog(
        user_exec_root=resolved_root,
        builtin_root=resolved_root,
        host_state_store=host_state_store or _resolve_host_state_store(),
    )
    snap = catalog.healthy_snapshot()
    pending_gc_keys = catalog.pending_gc_rel_keys(snap)

    # 1. Tracked active user installations under ``root`` (``.g/<8hex>/<id>`` and legacy flat).
    for pid, inst in catalog.active_user_install_records(snap):
        rel_raw = inst.get("rel_code_path")
        if not isinstance(rel_raw, str) or not rel_raw:
            continue
        if _normalize_rel_key(rel_raw) in pending_gc_keys:
            continue
        try:
            abs_dir = catalog.resolve_rel_code_path(rel_raw, root_id="user")
        except ValueError:
            continue
        if not abs_dir.is_dir() or is_symlink_or_reparse_point(abs_dir):
            continue
        if pid == plugin_id or _installed_directory_owns_id(abs_dir, plugin_id):
            return True

    # 2. Immediate non-dot subdirectories under ``root`` (builtin or unmanaged legacy flat).
    try:
        children = list(resolved_root.iterdir())
    except OSError:
        return False
    for child in children:
        name = child.name
        if name.startswith(".") or name.startswith("_") or is_symlink_or_reparse_point(child):
            continue
        if _normalize_rel_key(name) in pending_gc_keys:
            continue
        if child.is_dir() and _installed_directory_owns_id(child, plugin_id):
            return True
    return False


def _require_available_plugin_id(plugin_id: str, source_dir: Path) -> None:
    """A plugin ID has one owner: an installed/built-in plugin or one project."""
    resolved_store = _resolve_host_state_store()
    # Check active catalog candidates first (covers .g/<8hex>/<id>, legacy flat, and builtin).
    catalog = PluginCodeCatalog(
        user_exec_root=Path(settings.USER_PLUGIN_CONFIG_ROOT).expanduser().resolve(strict=False),
        builtin_root=Path(settings.BUILTIN_PLUGIN_CONFIG_ROOT).expanduser().resolve(strict=False),
        host_state_store=resolved_store,
    )
    if catalog.resolve_all_candidates(plugin_id, include_projects=False):
        raise project_error(
            Code.PROJECT_PLUGIN_ID_CONFLICT,
            f"Plugin ID '{plugin_id}' is already used by an installed plugin",
            409,
        )
    # Scan the physical directories instead of guessing spellings: a cloned plugin
    # may sit in `foo-bar_baz/` while its id is `foo_bar_baz` (#3724).
    for root in settings.PLUGIN_CONFIG_ROOTS:
        if _installed_root_owns_id(Path(root), plugin_id, host_state_store=resolved_store):
            raise project_error(
                Code.PROJECT_PLUGIN_ID_CONFLICT,
                f"Plugin ID '{plugin_id}' is already used by an installed plugin",
                409,
            )
    with state.acquire_plugins_read_lock():
        meta = state.plugins.get(plugin_id)
    if meta is not None and project_source_dir(meta) is None:
        raise project_error(
            Code.PROJECT_PLUGIN_ID_CONFLICT,
            f"Plugin ID '{plugin_id}' is already used by an installed plugin",
            409,
        )
    # Directory names are compared through the same rule the loader uses, so the
    # same ID cannot be registered twice via `foo-bar/` and `foo_bar/` (#3724).
    owner = next(
        (item for item in store.list_records()
         if item.source_dir != source_dir
         and plugin_package_matches_directory(plugin_id, item.source_dir.name)),
        None,
    )
    if owner is not None:
        raise project_error(
            Code.PROJECT_PLUGIN_ID_CONFLICT,
            f"Plugin ID '{plugin_id}' is already provided by {owner.source_dir}",
            409,
        )


def _add_sync(
    source_dir: str, familiar: Familiar | None = None, in_development: bool = False
) -> tuple[store.ProjectRecord, str]:
    directory = _existing_directory(
        source_dir, Code.INVALID_PROJECT_DIRECTORY, "project directory"
    )
    try:
        metadata = inspect_source_directory(directory)
    except ValueError as exc:
        raise project_error(Code.INVALID_PROJECT_DIRECTORY, str(exc), 400) from exc
    _require_available_plugin_id(metadata.plugin_id, directory)
    name, workdir = familiar if familiar is not None else (None, None)
    record = store.add_record(
        directory, familiar_project=name, familiar_workdir=workdir, in_development=in_development
    )
    return record, metadata.plugin_id


@serialized_plugin_operation
async def _register_locked(
    source_dir: str, *, familiar: Familiar | None, in_development: bool
) -> AuthoringProject:
    from plugin.server.application.plugins.registry_service import PluginRegistryService

    record, plugin_id = await asyncio.to_thread(
        _add_sync, source_dir, familiar, in_development
    )
    try:
        await PluginRegistryService().refresh_plugin(plugin_id)
    except ServerDomainError as exc:
        # The project is registered; its listed state shows that it did not load.
        logger.warning("registered project did not load: plugin_id={}, error={}", plugin_id, exc.message)
    return await asyncio.to_thread(_view, record)


def _loaded_plugin_id(project_id: str) -> str | None:
    """Runtime ID loaded from the project; the caller holds a plugins lock."""
    return next(
        (
            plugin_id
            for plugin_id, meta in state.plugins.items()
            if isinstance(meta, dict) and meta.get("project_id") == project_id
        ),
        None,
    )


def _project_plugin_id_sync(project_id: str) -> str | None:
    with state.acquire_plugins_read_lock():
        return _loaded_plugin_id(project_id)


def _remove_project_entry_sync(project_id: str) -> str | None:
    """Remove an authoring project record and its loaded runtime metadata atomically.

    Follows global lock order ``1 (plugins_write) -> 2 (plugin_hosts_read)`` and
    acquires the ``plugin_hosts`` read lock (when the project currently has a
    loaded plugin) *before* calling ``store.remove_record()`` so a lock timeout
    aborts cleanly without leaving a non-retryable half-committed deletion on
    disk; ``pop_plugin_meta_locked()`` then acquires ``5 (_lifecycle_lock)`` on
    demand after ``store.remove_record()`` succeeds.

    ``store.remove_record()`` runs inside the ``plugin_hosts`` read-lock window,
    acquires its leaf project-store ``RLock`` (which never acquires registry
    locks), and reads plus atomically rewrites the local project manifest JSON
    (``fsync`` + ``os.replace``, with Windows busy-file retry backoff starting
    at 5ms). Keep this local persistence as small and fast as possible (with
    sub-millisecond latency as an optimization target rather than a current
    guarantee); never introduce heavy I/O, network calls, or nested registry
    lock acquisitions on this path.
    """
    failure: ServerDomainError | None = None
    plugin_id: str | None = None
    with state.acquire_plugins_write_lock():
        loaded_plugin_id = _loaded_plugin_id(project_id)
        with (
            state.acquire_plugin_hosts_read_lock()
            if loaded_plugin_id is not None
            else nullcontext()
        ):
            try:
                record = store.remove_record(project_id)
            except ServerDomainError as exc:
                # The generator-based state lock cannot rethrow frozen domain errors.
                failure = exc
            else:
                plugin_id = _loaded_plugin_id(record.project_id)
                if plugin_id is not None:
                    state.runtime_registry.pop_plugin_meta_locked(
                        plugin_id,
                        hosts_lock_held=loaded_plugin_id is not None,
                    )
    if failure is not None:
        raise failure
    state.invalidate_snapshot_cache("plugins")
    return plugin_id


@serialized_plugin_operation
async def _remove_locked(project_id: str) -> None:
    from plugin.server.application.plugins.lifecycle_service import (
        PluginLifecycleService,
        plugin_is_running_sync,
        revoke_hot_reload_recovery,
    )

    plugin_id = await asyncio.to_thread(_project_plugin_id_sync, project_id)
    if plugin_id is not None and await asyncio.to_thread(plugin_is_running_sync, plugin_id):
        try:
            result = await PluginLifecycleService().stop_plugin(plugin_id)
        except ServerDomainError as exc:
            raise project_error(Code.PROJECT_STOP_FAILED, exc.message, 409) from exc
        if not result.get("success"):
            raise project_error(
                Code.PROJECT_STOP_FAILED, f"Plugin '{plugin_id}' did not stop", 409
            )
    forgotten = await asyncio.to_thread(_remove_project_entry_sync, project_id)
    if forgotten is not None:
        revoke_hot_reload_recovery(forgotten)


async def register_project(
    source_dir: str,
    *,
    familiar_project: str | None = None,
    familiar_workdir: str | None = None,
    in_development: bool | None = None,
) -> AuthoringProject:
    familiar = validate_familiar(familiar_project, familiar_workdir)
    try:
        return await _register_locked(
            source_dir,
            familiar=familiar,
            in_development=_initial_development(familiar, in_development),
        )
    except PluginOperationBusy as exc:
        raise _busy_error(exc) from exc


@serialized_plugin_operation
async def _set_development_locked(project_id: str, in_development: bool) -> AuthoringProject:
    from plugin.server.application.plugins.lifecycle_service import (
        PluginLifecycleService,
        plugin_is_running_sync,
    )
    from plugin.server.application.plugin_project_commands import require_project_available

    current = next(
        (item for item in await asyncio.to_thread(store.list_records) if item.project_id == project_id),
        None,
    )
    if current is not None and current.in_development != in_development:
        running_id = await asyncio.to_thread(_project_plugin_id_sync, project_id)
        if running_id is not None and await asyncio.to_thread(plugin_is_running_sync, running_id):
            # A build, check or dependency task holds the project: the reload
            # below would be refused. Refuse the switch before saving it, so the
            # running plugin is neither stopped nor left on the old state.
            await asyncio.to_thread(require_project_available, project_id)

    before, after = await asyncio.to_thread(
        store.update_record, project_id, in_development=in_development
    )
    if before.in_development != after.in_development:
        plugin_id = await asyncio.to_thread(_project_plugin_id_sync, project_id)
        if plugin_id is not None and await asyncio.to_thread(plugin_is_running_sync, plugin_id):
            # The main dialogue's tools are registered at start and the task
            # brain reads the plugin list again on lifecycle events: a reload
            # applies the new state to a running plugin at once.
            lifecycle = PluginLifecycleService()
            try:
                await lifecycle.reload_plugin(plugin_id, only_if_running=True)
            except Exception as exc:  # noqa: BLE001 - every failed reload takes the same recovery
                if isinstance(exc, ServerDomainError) and exc.code == Code.PLUGIN_OPERATION_BUSY:
                    # The project was taken after the check above (another
                    # process): the running instance is healthy, so keep it and
                    # put the record back; the caller retries once it is free.
                    await asyncio.to_thread(
                        store.update_record, project_id, in_development=before.in_development
                    )
                    raise
                # Not only domain errors: a preflight can raise others (a .py
                # link that loops raises RuntimeError on Python 3.11). A
                # cancellation is no Exception and still propagates.
                logger.warning(
                    "development state saved but reload failed, stopping the plugin: "
                    "plugin_id={}, error={}",
                    plugin_id,
                    getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}",
                )
                # A reload refused before stopping (a source that does not
                # compile, the usual state of a plugin being written) keeps the
                # old instance and the tools it registered with the main
                # dialogue. Stop it instead: the stopped plugin tells the caller
                # the reload did not happen, and it starts with the saved state.
                try:
                    await _stop_after_failed_reload(lifecycle, plugin_id)
                except Exception:  # noqa: BLE001 - any stop failure: the old instance may still run
                    # Still running as before: put the record back so it says
                    # what runs, and a retry changes the state and reloads again.
                    await asyncio.to_thread(
                        store.update_record, project_id, in_development=before.in_development
                    )
                    raise
    return await asyncio.to_thread(_view, after)


async def _stop_after_failed_reload(lifecycle, plugin_id: str) -> None:
    from plugin.server.application.plugins.lifecycle_service import plugin_is_running_sync

    if not await asyncio.to_thread(plugin_is_running_sync, plugin_id):
        return
    try:
        result = await lifecycle.stop_plugin(plugin_id)
    except ServerDomainError as exc:
        raise project_error(Code.PROJECT_STOP_FAILED, exc.message, 409) from exc
    if not result.get("success"):
        raise project_error(Code.PROJECT_STOP_FAILED, f"Plugin '{plugin_id}' did not stop", 409)


async def set_project_development(project_id: str, in_development: bool) -> AuthoringProject:
    """Turn the development state on or off; a running plugin is reloaded once."""
    try:
        return await _set_development_locked(project_id, in_development)
    except PluginOperationBusy as exc:
        raise _busy_error(exc) from exc


@serialized_plugin_operation
async def _set_familiar_project_locked(
    project_id: str, familiar: Familiar | None
) -> AuthoringProject:
    _before, after = await asyncio.to_thread(store.update_record, project_id, familiar=familiar)
    return await asyncio.to_thread(_view, after)


async def set_project_familiar_project(
    project_id: str, familiar_project: str | None, familiar_workdir: str | None
) -> AuthoringProject:
    """Set or clear the familiar project; the development state is left as it is."""
    familiar = validate_familiar(familiar_project, familiar_workdir)
    try:
        return await _set_familiar_project_locked(project_id, familiar)
    except PluginOperationBusy as exc:
        raise _busy_error(exc) from exc


async def remove_project(project_id: str) -> None:
    """Stop and unload the project's plugin, then forget it. Files are kept."""
    try:
        async with project_operation(project_id, "remove"):
            await _remove_locked(project_id)
    except PluginOperationBusy as exc:
        raise _busy_error(exc) from exc
    except TimeoutError as exc:
        raise project_error(Code.PLUGIN_OPERATION_BUSY, str(exc), 409) from exc


def pick_project_directory(start_path: str, title: str) -> str | None:
    """Return the selected absolute directory, or None when the user cancels."""
    try:
        return native_directory.pick_directory(start_path=start_path, title=title)
    except native_directory.DirectoryPickerCancelled:
        return None
    except native_directory.NativeDirectoryError as exc:
        raise project_error(Code(exc.code), str(exc), 400) from exc


def open_project_directory(path: str) -> None:
    try:
        native_directory.open_directory(path)
    except native_directory.NativeDirectoryError as exc:
        raise project_error(Code(exc.code), str(exc), 400) from exc


async def precheck_project(project_id: str) -> dict[str, object]:
    """Run the Market CI gates against a registered project's source.

    The gates live in the CLI (``neko-plugin precheck``); this only locates
    the project, runs the CLI from the source checkout and returns its JSON
    report verbatim, so the workbench can never drift from CI.
    """
    budget = env_seconds("NEKO_PLUGIN_PRECHECK_BUDGET", 600.0)
    # ``sync --clean`` rewrites vendor/; never alongside a publish or create-repo.
    async with project_operation(project_id, "precheck"):
        records = await asyncio.to_thread(store.list_records)
        record = next((item for item in records if item.project_id == project_id), None)
        if record is None:
            raise project_error(Code.PROJECT_NOT_FOUND, f"unknown project: {project_id}", 404)
        try:
            # Reads a few files: off the loop, as the publish gate does.
            environment = await asyncio.to_thread(tool_environment)
        except ToolEnvironmentError as exc:
            raise project_error(Code.PRECHECK_UNAVAILABLE, str(exc), 503) from exc
        argv = environment.command("precheck", str(record.source_dir), "--json")
        try:
            completed = await run_cli(
                argv, cwd=environment.cwd, timeout=budget, env=environment.env, replace_env=True
            )
        except subprocess.TimeoutExpired as exc:
            raise project_error(
                Code.PRECHECK_FAILED_TO_RUN, f"precheck timed out after {budget:.0f} seconds", 504
            ) from exc
        except OSError as exc:
            raise project_error(
                Code.PRECHECK_FAILED_TO_RUN, f"precheck could not run: {exc}", 500
            ) from exc
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    if not lines:
        tail = completed.stderr.strip()[-500:]
        raise project_error(
            Code.PRECHECK_FAILED_TO_RUN, f"precheck produced no report: {tail}", 500
        )
    try:
        report = json.loads(lines[-1])
    except ValueError as exc:
        raise project_error(
            Code.PRECHECK_FAILED_TO_RUN, f"precheck report is not valid JSON: {exc}", 500
        ) from exc
    if not isinstance(report, dict):
        raise project_error(Code.PRECHECK_FAILED_TO_RUN, "precheck report is not an object", 500)
    return report


async def update_project_workflows(project_id: str, *, apply: bool) -> list[dict[str, str]]:
    """Preview or apply the standard GitHub Actions files the CLI would write."""
    from plugin.neko_plugin_cli.core.plugin_source import load_plugin_source
    from plugin.neko_plugin_cli.repo_action_migration import migrate_github_actions
    from plugin.neko_plugin_cli.templates.generator import PluginSpec

    def update() -> list[dict[str, str]]:
        record = next((item for item in store.list_records() if item.project_id == project_id), None)
        if record is None:
            raise project_error(Code.PROJECT_NOT_FOUND, f"unknown project: {project_id}", 404)
        try:
            # What `neko-plugin setup-repo --upgrade-github-actions` reads, so
            # every project the precheck sends here can be updated.
            source = load_plugin_source(record.source_dir)
            changes = migrate_github_actions(
                PluginSpec(plugin_id=source.plugin_id),
                record.source_dir,
                dry_run=not apply,
            )
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise project_error(Code.PROJECT_IO_FAILED, str(exc), 400) from exc
        return [
            {"path": change.relative_path.as_posix(), "status": change.status.value}
            for change in changes
        ]

    if not apply:
        # A preview only reads .github/: no lease, so it works during a precheck.
        return await asyncio.to_thread(update)
    async with project_operation(project_id, "update-workflows"):
        return await asyncio.to_thread(update)
