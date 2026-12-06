"""Install an installed plugin's locked Python dependencies into external ``.v/<vendor_key>/``.

A plugin package may ship ``pyproject.toml`` + ``uv.lock`` instead of a
bundled ``vendor/``. Starting such a plugin is refused with
``PLUGIN_PYTHON_DEPENDENCIES_PENDING``; the plugin manager then asks this
module for the install plan (package names, versions and sizes), shows it to
the user and, once confirmed, has it installed:

1. ``ensure_tool_runtime`` provides uv and the Python the plugin runs on.
2. ``uv export`` turns the lock into a hashed requirements list and
   ``uv pip install --dry-run`` says what this Python needs from it.
3. ``uv pip install`` installs into a staging directory under
   ``<USER_PLUGIN_EXEC_ROOT>/.v/.staging-<hex>``, which is promoted to the
   content-addressed shared directory ``<USER_PLUGIN_EXEC_ROOT>/.v/<cpXY>-<lock_sha256[:12]>/``
   using Windows long-path helpers (``replace_long`` / ``rmtree_long``) and
   bound to ``HostStateStore.installs[<install_key>].vendor_key`` +
   ``HostStateStore.vendor_refs[vendor_key]`` under the plugin operation lock
   — without ever mutating ``installed_dir``.

Pre-packaged archives that ship their own ``installed_dir/vendor/`` continue to
work unchanged without triggering lock installs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import threading
import time
import tomllib
from typing import Any, Literal

from plugin.core.python_dependencies import (
    collect_project_python_requirements,
    find_missing_python_requirements,
    load_pyproject_toml,
    split_host_provided_requirements,
)
from plugin.logging_config import get_logger
from plugin.neko_plugin_cli.core.uv_lock_install import (
    DEFAULT_PYPI_INDEX_URL,
    LOCK_FILE_NAME,
    VENDOR_DIR_NAME,
    LockedPackage,
    _read_marker,
    lock_install_applies,
    lock_install_env,
    lock_sha256,
    lock_vendor_stale,
    locked_wheel_sizes,
    parse_install_plan,
    read_lock,
    runtime_python_tag,
    unpinned_lock_sources,
    unpinned_requirements,
    uv_export_command,
    uv_install_command,
    vendor_absent,
    vendor_installed_from_lock,
    write_lock_marker,
)
from plugin.server.application.plugins.code_catalog import (
    VENDORS_DIR_NAME,
    PluginCodeCatalog,
    is_valid_vendor_key,
    normalize_rel_key,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    find_install_by_rel_path_in_doc,
    get_host_state_store,
    get_install_record_in_doc,
    iter_installs_in_doc,
    make_install_key,
)
from plugin.server.infrastructure.plugin_tool_runtime import (
    ProgressEvent,
    ToolRuntime,
    ToolRuntimeError,
    ensure_tool_runtime,
    run_tool_command,
)
from plugin.utils.long_path import replace_long, rmtree_long, to_long_path

logger = get_logger("server.application.plugin_lock_dependencies")

TaskState = Literal["planning", "awaiting_confirmation", "installing", "completed", "failed"]
ErrorCode = Literal[
    "not_applicable", "tools_failed", "lock_invalid", "network", "not_on_index", "no_wheel",
    "hash_mismatch", "unpinned_source", "lock_changed", "lock_mismatch", "install_failed",
    "canceled", "busy", "plugin_running", "internal_error",
]

_PLAN_TIMEOUT_SECONDS = 30 * 60.0
_INSTALL_TIMEOUT_SECONDS = 60 * 60.0
_DETAIL_LIMIT = 600
_CREDENTIALS_RE = re.compile(r"(://)[^/\s:@]+:[^/\s@]+@")
_EXTERNAL_VENDOR_STAGING_PREFIX = ".staging-"
_EXTERNAL_VENDOR_BACKUP_PREFIX = ".backup-"


def make_vendor_key(lock_digest: str, *, python_short_tag: str | None = None) -> str:
    """Build compact content-addressed vendor key ``<cpXY>-<lock_sha256[:12]>``."""
    short = python_short_tag or f"cp{sys.version_info.major}{sys.version_info.minor}"
    normalized_digest = str(lock_digest or "").strip().lower()
    if len(normalized_digest) < 12 or any(c not in "0123456789abcdef" for c in normalized_digest[:12]):
        raise ValueError(f"Invalid lock_sha256 for vendor key: {lock_digest!r}")
    key = f"{short}-{normalized_digest[:12]}"
    if not is_valid_vendor_key(key):
        raise ValueError(f"Invalid generated vendor key: {key!r}")
    return key


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _infer_plugin_id_from_dir(plugin_dir: Path) -> str | None:
    manifest = plugin_dir / "plugin.toml"
    try:
        with open(to_long_path(manifest), "rb") as handle:
            data = tomllib.load(handle)
        plugin_table = data.get("plugin")
        if isinstance(plugin_table, Mapping):
            raw = plugin_table.get("id")
            if isinstance(raw, str) and raw.strip():
                return raw.strip()
    except (OSError, ValueError):
        pass
    return plugin_dir.name or None


def _lookup_bound_vendor_key(
    plugin_dir: Path,
    *,
    plugin_id: str | None = None,
    store: HostStateStore | None = None,
    user_exec_root: Path | None = None,
) -> str | None:
    _ = plugin_id
    resolved_store = store if store is not None else get_host_state_store()
    try:
        resolved_store.refresh_if_changed()
        if resolved_store.corrupt_locked:
            return None
        snap = resolved_store.snapshot()
    except Exception:
        return None

    catalog = PluginCodeCatalog(
        user_exec_root=user_exec_root,
        host_state_store=resolved_store,
    )
    resolved_dir = plugin_dir.resolve(strict=False)

    def _extract_valid_vendor(inst: Any) -> str | None:
        if not isinstance(inst, Mapping) or bool(inst.get("removed", False)):
            return None
        if inst.get("root_id") != "user":
            return None
        v_key = inst.get("vendor_key")
        if not isinstance(v_key, str) or not is_valid_vendor_key(v_key):
            return None
        return v_key

    try:
        root_id, rel_code = catalog.rel_code_path_for(resolved_dir)
    except (AttributeError, ValueError):
        root_id, rel_code = None, None

    if root_id == "user" and rel_code is not None:
        found = find_install_by_rel_path_in_doc(
            snap, "user", rel_code, include_removed=False
        )
        if found is not None:
            matched = _extract_valid_vendor(found[1])
            if matched is not None:
                return matched

    for _install_key, inst in iter_installs_in_doc(
        snap, root_id="user", include_removed=False
    ):
        rel = inst.get("rel_code_path")
        if not isinstance(rel, str) or not rel:
            continue
        try:
            inst_dir = catalog.resolve_rel_code_path(rel, root_id="user")
        except ValueError:
            continue
        if inst_dir == resolved_dir:
            matched = _extract_valid_vendor(inst)
            if matched is not None:
                return matched
    return None


def _external_vendor_matches(vendor_dir: Path, lock_digest: str) -> bool:
    """Verify an external ``.v/<vendor_key>`` dir matches ``lock_digest`` and current Python."""
    if not vendor_dir.is_dir():
        return False
    marker = _read_marker(vendor_dir)
    if marker is None:
        return False
    if marker.get("python") != runtime_python_tag():
        return False
    return marker.get("lock_sha256") == lock_digest


def resolve_reusable_vendor_key(
    plugin_dir: Path,
    *,
    store: HostStateStore | None = None,
    user_exec_root: Path | None = None,
) -> str | None:
    """Return an existing ``vendor_key`` under ``.v/`` if it already satisfies ``plugin_dir``."""
    try:
        if not lock_install_applies(plugin_dir):
            return None
        digest = lock_sha256(plugin_dir)
        vendor_key = make_vendor_key(digest)
        catalog = PluginCodeCatalog(
            user_exec_root=user_exec_root,
            host_state_store=store,
        )
        vendor_dir = catalog.resolve_vendor_dir(vendor_key)
        if not _external_vendor_matches(vendor_dir, digest):
            return None
        if missing_requirements(plugin_dir, vendor_dir):
            return None
        return vendor_key
    except (OSError, ValueError):
        return None


def resolve_effective_vendor_dir(
    plugin_dir: Path,
    *,
    plugin_id: str | None = None,
    vendor_key: str | None = None,
    store: HostStateStore | None = None,
    user_exec_root: Path | None = None,
) -> Path | None:
    """Return the active vendor directory for ``plugin_dir`` (bundled or external ``.v/``)."""
    # 1. Pre-packaged bundled vendor/ shipped inside the archive takes priority.
    bundled_vendor = plugin_dir / VENDOR_DIR_NAME
    if not vendor_absent(plugin_dir) and not vendor_installed_from_lock(plugin_dir):
        if bundled_vendor.is_dir():
            return bundled_vendor

    # 2. Content-addressed external vendor in <exec_root>/.v/<vendor_key>/
    resolved_key = vendor_key or _lookup_bound_vendor_key(
        plugin_dir,
        plugin_id=plugin_id,
        store=store,
        user_exec_root=user_exec_root,
    )
    if resolved_key and is_valid_vendor_key(resolved_key):
        catalog = PluginCodeCatalog(
            user_exec_root=user_exec_root,
            host_state_store=store,
        )
        try:
            ext_dir = catalog.resolve_vendor_dir(resolved_key)
            if ext_dir.is_dir():
                return ext_dir
        except ValueError:
            pass

    # 3. Legacy lock-installed vendor/ inside installed_dir (lazy convergence).
    if bundled_vendor.is_dir():
        return bundled_vendor
    return None


async def plugin_dependency_index_url() -> str:
    """The package index locked dependencies are downloaded from: the user's PyPI choice."""
    from plugin.server.infrastructure.package_sources import select_pypi_index_url

    try:
        return await select_pypi_index_url()
    except Exception as exc:  # CancelledError is not an Exception and still propagates.
        logger.warning("PyPI index choice failed, using the official index: {!r}", exc)
        return DEFAULT_PYPI_INDEX_URL


@dataclass
class _Task:
    plugin_id: str
    plugin_dir: Path
    state: TaskState = "planning"
    phase: str | None = None
    plan: tuple[str | None, tuple[LockedPackage, ...]] = (None, ())
    error_code: ErrorCode | None = None
    error_detail: str | None = None
    download: tuple[int | None, int | None] | None = None
    cancel: threading.Event = field(default_factory=threading.Event)
    runner: asyncio.Task | None = None
    confirmed_lock_sha256: str | None = None
    staging_token: str | None = None
    index_url: str = DEFAULT_PYPI_INDEX_URL

    @property
    def lock_sha256(self) -> str | None:
        return self.plan[0]

    @property
    def packages(self) -> tuple[LockedPackage, ...]:
        return self.plan[1]

    def as_dict(self) -> dict[str, object]:
        state, phase = self.state, self.phase
        lock_digest, packages = self.plan
        sizes = [package.size for package in packages]
        known = [size for size in sizes if size is not None]
        return {
            "plugin_id": self.plugin_id,
            "state": state,
            "phase": phase,
            "lock_sha256": lock_digest,
            "packages": [
                {"name": package.name, "version": package.version, "size": package.size}
                for package in packages
            ],
            "total_size": sum(known),
            "size_complete": len(known) == len(sizes),
            "error_code": self.error_code,
            "error_detail": self.error_detail,
        }


class _Failure(Exception):
    def __init__(self, code: ErrorCode, detail: str) -> None:
        super().__init__(detail)
        self.code: ErrorCode = code
        self.detail = detail


_STAGING_TOKEN_NAME = ".neko-staging-id"

_tasks: dict[str, _Task] = {}
_tasks_lock = threading.Lock()


def _plugin_running(plugin_id: str) -> bool:
    from plugin.core.state import state

    with state.acquire_plugin_hosts_read_lock():
        return plugin_id in state.plugin_hosts


def _find_running_plugin_using_vendor_key(
    vendor_key: str,
    *,
    exclude_plugin_id: str,
    snap: Mapping[str, Any],
) -> str | None:
    """Return another running plugin ID that currently uses ``vendor_key``, if any."""
    from plugin.core.state import state

    with state.acquire_plugin_hosts_read_lock():
        running_hosts = list(state.plugin_hosts.items())

    for pid, host_obj in running_hosts:
        if pid == exclude_plugin_id:
            continue
        is_alive = getattr(host_obj, "is_alive", None)
        if callable(is_alive) and not is_alive():
            continue
        startup_opts = getattr(host_obj, "_startup_options", None)
        opts_vk = (
            str(startup_opts.get("vendor_key") or "").strip()
            if isinstance(startup_opts, Mapping)
            else ""
        )
        if opts_vk:
            if opts_vk == vendor_key:
                return pid
            continue
        for _install_key, inst in iter_installs_in_doc(
            snap, root_id="user", include_removed=False, plugin_id=pid
        ):
            inst_vk = inst.get("vendor_key")
            if isinstance(inst_vk, str) and inst_vk.strip() == vendor_key:
                return pid
    return None


# ---------------------------------------------------------------------------
# Plugin lookup and the dependency check


def _plugin_dir(plugin_id: str) -> Path | None:
    """The installed plugin's directory; None for a built-in plugin, which never installs here."""
    from plugin.server.application.plugins.lifecycle_service import (
        _get_plugin_meta_sync,
        _resolve_plugin_config_path_sync,
    )
    from plugin.settings import BUILTIN_PLUGIN_CONFIG_ROOT

    catalog = PluginCodeCatalog()
    active_dir = catalog.resolve_active_dir(plugin_id, include_projects=False)
    if active_dir is not None:
        kind = catalog.classify_path(active_dir)
        if kind == "builtin":
            return None
        return active_dir

    config_path = _resolve_plugin_config_path_sync(plugin_id, _get_plugin_meta_sync(plugin_id))
    if config_path is None:
        raise ServerDomainError(
            code="PLUGIN_CONFIG_NOT_FOUND",
            message=f"Plugin '{plugin_id}' configuration not found",
            status_code=404,
            details={"plugin_id": plugin_id},
        )
    plugin_dir = config_path.parent
    try:
        builtin = plugin_dir.resolve().is_relative_to(Path(BUILTIN_PLUGIN_CONFIG_ROOT).resolve())
    except OSError:
        builtin = False
    return None if builtin else plugin_dir


def missing_requirements(plugin_dir: Path, vendor_dir: Path | None = None) -> list[str]:
    """Declared third-party requirements that vendor/ (or ``vendor_dir``) does not satisfy."""
    requirements = collect_project_python_requirements(load_pyproject_toml(plugin_dir))
    external, _host = split_host_provided_requirements(requirements)
    vendor_dir = plugin_dir / VENDOR_DIR_NAME if vendor_dir is None else vendor_dir
    return find_missing_python_requirements(
        external,
        search_paths=[vendor_dir] if vendor_dir.is_dir() else [],
    )


def dependencies_pending(
    plugin_dir: Path,
    *,
    plugin_id: str | None = None,
    vendor_key: str | None = None,
    store: HostStateStore | None = None,
    user_exec_root: Path | None = None,
) -> bool:
    """Whether this plugin's dependencies need installing from its ``uv.lock``.

    Checks bound external ``.v/<vendor_key>/`` first, then legacy in-dir
    lock-installed ``vendor/``. Pre-packaged bundled ``vendor/`` never triggers
    lock installation.
    """
    try:
        if not lock_install_applies(plugin_dir):
            return False
        digest = lock_sha256(plugin_dir)

        resolved_key = vendor_key or _lookup_bound_vendor_key(
            plugin_dir,
            plugin_id=plugin_id,
            store=store,
            user_exec_root=user_exec_root,
        )
        if resolved_key and is_valid_vendor_key(resolved_key):
            catalog = PluginCodeCatalog(
                user_exec_root=user_exec_root,
                host_state_store=store,
            )
            try:
                ext_dir = catalog.resolve_vendor_dir(resolved_key)
                if _external_vendor_matches(ext_dir, digest) and not missing_requirements(
                    plugin_dir, ext_dir
                ):
                    return False
                return True
            except ValueError:
                return True

        # Legacy fallback: lock-installed vendor/ inside installed_dir
        if vendor_installed_from_lock(plugin_dir):
            return lock_vendor_stale(plugin_dir) or bool(missing_requirements(plugin_dir))

        return bool(missing_requirements(plugin_dir))
    except (OSError, ValueError):
        return False


# ---------------------------------------------------------------------------
# uv


def _redact(text: str) -> str:
    return _CREDENTIALS_RE.sub(r"\1***@", text)


def _detail(result) -> str:
    lines = [line.strip() for line in ((result.stderr or "") + "\n" + (result.stdout or "")).splitlines()]
    text = " ".join(line for line in lines if line)
    return _redact(text)[-_DETAIL_LIMIT:]


def _classify(output: str) -> ErrorCode:
    lowered = output.lower()
    if "must have a hash" in lowered or "direct url" in lowered or "editable" in lowered:
        return "unpinned_source"
    if "hash mismatch" in lowered or "hashes do not match" in lowered:
        return "hash_mismatch"
    if "no usable wheels" in lowered or "building from source is disabled" in lowered or (
        "wheel" in lowered and "platform" in lowered and "no solution" in lowered
    ):
        return "no_wheel"
    if "not found in the package registry" in lowered or "was not found in the" in lowered:
        return "not_on_index"
    if any(
        term in lowered
        for term in (
            "failed to fetch",
            "dns error",
            "error sending request",
            "connection refused",
            "connection reset",
            "connection closed",
            "operation timed out",
            "request timed out",
            "network is unreachable",
            "tls handshake",
            "certificate verify failed",
            "invalid peer certificate",
        )
    ):
        return "network"
    if "no solution found" in lowered:
        return "not_on_index"
    return "install_failed"


def _run(task: _Task, runtime: ToolRuntime, command: list[str], label: str, deadline: float):
    env = lock_install_env(runtime.env, task.index_url)
    try:
        return run_tool_command(command, label=label, env=env, cancel=task.cancel, deadline=deadline)
    except ToolRuntimeError as exc:
        raise _Failure("canceled" if exc.code == "canceled" else "install_failed", exc.detail) from exc
    except OSError as exc:
        raise _Failure("tools_failed", f"Could not run uv: {exc}") from exc


async def _prepare_runtime(task: _Task, timeout: float) -> ToolRuntime:
    def progress(event: ProgressEvent) -> None:
        task.phase = f"tools_{event.phase}"
        task.download = (event.downloaded_bytes, event.total_bytes)

    try:
        return await ensure_tool_runtime(timeout=timeout, progress=progress)
    except ToolRuntimeError as exc:
        raise _Failure("canceled" if exc.code == "canceled" else "tools_failed", _redact(exc.detail)) from exc


def _require_declaration(plugin_dir: Path) -> None:
    try:
        declaration = load_pyproject_toml(plugin_dir)
    except (OSError, ValueError) as exc:
        raise _Failure("lock_invalid", f"pyproject.toml cannot be read: {exc}") from exc
    if declaration is None:
        raise _Failure("lock_invalid", "pyproject.toml is missing")


def unreadable_declaration(plugin_dir: Path) -> str | None:
    try:
        if not lock_install_applies(plugin_dir):
            return None
        _require_declaration(plugin_dir)
    except _Failure as exc:
        return exc.detail
    except OSError:
        return None
    return None


def _declaration_failure(plugin_id: str, plugin_dir: Path) -> dict[str, object] | None:
    detail = unreadable_declaration(plugin_dir)
    if detail is None:
        return None
    return {
        "plugin_id": plugin_id,
        "state": "failed",
        "pending": True,
        "error_code": "lock_invalid",
        "error_detail": detail,
    }


def _precheck(task: _Task) -> None:
    if not lock_install_applies(task.plugin_dir):
        raise _Failure("not_applicable", "The plugin has no uv.lock, or ships its own vendor/")
    _checked_lock(task.plugin_dir)


def _snapshot(plugin_dir: Path, work_dir: Path) -> tuple[Path, str]:
    project = work_dir / "project"
    project.mkdir()
    try:
        lock_bytes = (plugin_dir / LOCK_FILE_NAME).read_bytes()
        (project / "pyproject.toml").write_bytes((plugin_dir / "pyproject.toml").read_bytes())
    except OSError as exc:
        raise _Failure("lock_invalid", f"{LOCK_FILE_NAME} or pyproject.toml cannot be read: {exc}") from exc
    (project / LOCK_FILE_NAME).write_bytes(lock_bytes)
    return project, hashlib.sha256(lock_bytes).hexdigest()


def _export(task: _Task, runtime: ToolRuntime, project: Path, work_dir: Path, deadline: float) -> Path:
    task.phase = "resolving"
    requirements = work_dir / "requirements.txt"
    result = _run(task, runtime, uv_export_command(runtime.uv, project, requirements), "uv export", deadline)
    if result.returncode:
        raise _Failure("lock_invalid", _detail(result))
    try:
        exported = requirements.read_text(encoding="utf-8")
    except OSError as exc:
        raise _Failure("lock_invalid", f"uv export wrote no requirements: {exc}") from exc
    offending = unpinned_requirements(exported)
    if offending:
        raise _Failure(
            "unpinned_source",
            _redact("Not from the package index: " + ", ".join(offending))[:_DETAIL_LIMIT],
        )
    return requirements


def _checked_lock(project: Path) -> dict[str, object]:
    try:
        lock_data = read_lock(project)
    except (OSError, ValueError) as exc:
        raise _Failure("lock_invalid", f"{LOCK_FILE_NAME} cannot be read: {exc}") from exc
    offending = unpinned_lock_sources(lock_data)
    if offending:
        raise _Failure(
            "unpinned_source",
            _redact("Not from the package index: " + ", ".join(offending))[:_DETAIL_LIMIT],
        )
    return lock_data


def _plan_sync(task: _Task, runtime: ToolRuntime, deadline: float) -> None:
    with tempfile.TemporaryDirectory(prefix="neko-lock-plan-") as temporary:
        work_dir = Path(temporary)
        project, digest = _snapshot(task.plugin_dir, work_dir)
        lock_data = _checked_lock(project)
        requirements = _export(task, runtime, project, work_dir, deadline)
        result = _run(
            task,
            runtime,
            uv_install_command(runtime.uv, runtime.python, requirements, work_dir / "target", dry_run=True),
            "uv pip install --dry-run",
            deadline,
        )
    output = (result.stderr or "") + "\n" + (result.stdout or "")
    if result.returncode:
        raise _Failure(_classify(output), _detail(result))
    task.plan = (digest, tuple(locked_wheel_sizes(lock_data, parse_install_plan(output))))


def _swap_in_external_vendor(
    vendor_root: Path,
    vendor_key: str,
    staging: Path,
    digest: str,
    plugin_dir: Path | None = None,
) -> Path:
    """Atomically promote ``staging`` into ``<vendor_root>/<vendor_key>`` using long-path helpers."""
    target = vendor_root / vendor_key
    if _external_vendor_matches(target, digest) and (
        plugin_dir is None or not missing_requirements(plugin_dir, target)
    ):
        # Identical content-addressed vendor already populated by another plugin.
        rmtree_long(staging, ignore_errors=True)
        return target

    backup: Path | None = None
    if os.path.lexists(to_long_path(target)):
        backup = vendor_root / f"{_EXTERNAL_VENDOR_BACKUP_PREFIX}{secrets.token_hex(4)}"
        replace_long(target, backup)
    try:
        replace_long(staging, target)
    except BaseException:
        if backup is not None and os.path.lexists(to_long_path(backup)):
            replace_long(backup, target)
        raise
    if backup is not None:
        rmtree_long(backup, ignore_errors=True)
    return target


def _install_sync(task: _Task, runtime: ToolRuntime, deadline: float) -> Path:
    """Install locked wheels into ``<USER_PLUGIN_EXEC_ROOT>/.v/.staging-<hex>`` without mutating ``installed_dir``."""
    catalog = PluginCodeCatalog()
    vendor_root = catalog.vendor_root
    os.makedirs(to_long_path(vendor_root), exist_ok=True)
    staging = vendor_root / f"{_EXTERNAL_VENDOR_STAGING_PREFIX}{secrets.token_hex(4)}"
    try:
        task.staging_token = secrets.token_hex(16)
        os.makedirs(to_long_path(staging), exist_ok=False)
        (staging / _STAGING_TOKEN_NAME).write_text(task.staging_token, encoding="utf-8")
        with tempfile.TemporaryDirectory(prefix="neko-lock-install-") as temporary:
            work_dir = Path(temporary)
            project, digest = _snapshot(task.plugin_dir, work_dir)
            if digest != task.lock_sha256:
                raise _Failure("lock_changed", "uv.lock changed after the user confirmed it")
            _checked_lock(project)
            requirements = _export(task, runtime, project, work_dir, deadline)
            task.phase = "installing"
            result = _run(
                task,
                runtime,
                uv_install_command(runtime.uv, runtime.python, requirements, staging),
                "uv pip install",
                deadline,
            )
            if result.returncode:
                raise _Failure(
                    _classify((result.stderr or "") + "\n" + (result.stdout or "")),
                    _detail(result),
                )
            os.makedirs(to_long_path(staging), exist_ok=True)
            still_missing = missing_requirements(project, staging)
        if still_missing:
            raise _Failure(
                "lock_mismatch",
                f"uv.lock does not provide what pyproject.toml declares: {', '.join(still_missing)}",
            )
        write_lock_marker(staging, digest, python=runtime_python_tag())
        return staging
    except BaseException:
        _discard_staging(staging)
        raise


def _discard_staging(staging: Path) -> None:
    """Remove an external vendor staging directory safely with long-path support."""
    rmtree_long(staging, ignore_errors=True)


def _is_rel_pending_gc_in_doc(doc: Mapping[str, Any], rel_key: str) -> bool:
    for item in doc.get("pending_gc") or ():
        if isinstance(item, Mapping):
            pending_rel = item.get("rel_path")
            if (
                isinstance(pending_rel, str)
                and pending_rel
                and normalize_rel_key(pending_rel) == rel_key
            ):
                return True
    return False


def _bind_vendor_in_host_state(
    *,
    plugin_id: str,
    plugin_dir: Path,
    vendor_key: str,
    lock_digest: str,
    store: HostStateStore | None = None,
    catalog: PluginCodeCatalog | None = None,
) -> bool:
    """Register ``vendor_refs[vendor_key]`` and bind ``installs[<key>].vendor_key`` atomically.

    Returns ``True`` when the vendor binding was written to ``HostStateStore``,
    or ``False`` when ``plugin_dir`` is stale, displaced, or queued in ``pending_gc``.
    """
    resolved_store = store if store is not None else get_host_state_store()
    resolved_catalog = (
        catalog if catalog is not None else PluginCodeCatalog(host_state_store=resolved_store)
    )
    now_iso = _utc_now_iso()
    py_tag = runtime_python_tag()
    rel_vendor_path = f"{VENDORS_DIR_NAME}/{vendor_key}"

    fallback_rel_code: str | None = None
    try:
        root_id, rel_code = resolved_catalog.rel_code_path_for(plugin_dir)
        if root_id == "user":
            fallback_rel_code = rel_code
    except (AttributeError, ValueError):
        fallback_rel_code = None

    if fallback_rel_code is None:
        return False

    target_rel_key = normalize_rel_key(fallback_rel_code)
    path_kind = resolved_catalog.classify_path(plugin_dir)

    def _mutate_vendor_binding(draft: dict[str, Any]) -> bool:
        if _is_rel_pending_gc_in_doc(draft, target_rel_key):
            return False

        installs = draft.setdefault("installs", {})
        found = find_install_by_rel_path_in_doc(
            draft, "user", fallback_rel_code, include_removed=False
        )

        if path_kind == "user_gen":
            if found is None:
                return False
            found_key, found_inst = found
            declared_pid = str(found_inst.get("plugin_id") or plugin_id).strip()
            active_rec = get_install_record_in_doc(draft, declared_pid, root_id="user")
            if active_rec is not None:
                active_rel = active_rec.get("rel_code_path")
                if isinstance(active_rel, str) and normalize_rel_key(active_rel) != target_rel_key:
                    return False
            target = installs.get(found_key)
            if not isinstance(target, dict):
                return False
            draft["vendor_refs"][vendor_key] = {
                "lock_sha256": lock_digest,
                "python_tag": py_tag,
                "rel_vendor_path": rel_vendor_path,
                "created_at": now_iso,
            }
            target["vendor_key"] = vendor_key
            target["updated_at"] = now_iso
            return True

        if found is not None:
            found_key, _inst = found
            target = installs.get(found_key)
            if isinstance(target, dict):
                draft["vendor_refs"][vendor_key] = {
                    "lock_sha256": lock_digest,
                    "python_tag": py_tag,
                    "rel_vendor_path": rel_vendor_path,
                    "created_at": now_iso,
                }
                target["vendor_key"] = vendor_key
                target["updated_at"] = now_iso
                return True

        for install_key, inst in iter_installs_in_doc(
            draft, root_id="user", include_removed=False
        ):
            rel = inst.get("rel_code_path")
            if isinstance(rel, str) and rel and normalize_rel_key(rel) == target_rel_key:
                target = installs.get(install_key)
                if isinstance(target, dict):
                    draft["vendor_refs"][vendor_key] = {
                        "lock_sha256": lock_digest,
                        "python_tag": py_tag,
                        "rel_vendor_path": rel_vendor_path,
                        "created_at": now_iso,
                    }
                    target["vendor_key"] = vendor_key
                    target["updated_at"] = now_iso
                    return True

        # Never synthesize a manual record when another active user install
        # (such as a .g/ generation) already owns this plugin_id.
        if get_install_record_in_doc(draft, plugin_id, root_id="user") is not None:
            return False

        draft["vendor_refs"][vendor_key] = {
            "lock_sha256": lock_digest,
            "python_tag": py_tag,
            "rel_vendor_path": rel_vendor_path,
            "created_at": now_iso,
        }
        install_key = make_install_key("user", fallback_rel_code)
        installs[install_key] = {
            "root_id": "user",
            "rel_code_path": fallback_rel_code,
            "channel": "manual",
            "reason": "user_requested",
            "source_detail": None,
            "vendor_key": vendor_key,
            "installed_at": now_iso,
            "updated_at": now_iso,
            "last_seen_at": now_iso,
            "plugin_id": plugin_id,
            "removed": False,
        }
        return True

    return bool(resolved_store.mutate(_mutate_vendor_binding, skip_if_unchanged=True))


async def _commit(task: _Task, staging: Path) -> None:
    from plugin.server.application.plugins.operation_lock import (
        PluginOperationBusy,
        serialized_plugin_operation,
    )

    @serialized_plugin_operation
    async def commit() -> None:
        def swap() -> None:
            if not task.plugin_dir.is_dir() or not lock_install_applies(task.plugin_dir):
                raise _Failure(
                    "lock_changed",
                    "The plugin changed while its dependencies were installed",
                )
            current_digest = lock_sha256(task.plugin_dir)
            if current_digest != task.lock_sha256:
                raise _Failure(
                    "lock_changed",
                    "uv.lock changed while its dependencies were installed",
                )
            token_file = staging / _STAGING_TOKEN_NAME
            try:
                token = token_file.read_text(encoding="utf-8")
            except OSError:
                token = None
            if token is None or token != task.staging_token:
                raise _Failure(
                    "lock_changed",
                    "The staging directory was replaced while dependencies were installed",
                )
            if _plugin_running(task.plugin_id):
                raise _Failure(
                    "lock_changed",
                    "The plugin was started while its dependencies were installed",
                )
            catalog = PluginCodeCatalog()
            store = catalog.host_state_store
            store.refresh_if_changed()
            if store.corrupt_locked:
                raise _Failure(
                    "lock_changed",
                    "Host state store is unavailable while dependencies were installed",
                )
            snap = store.snapshot()
            if catalog.classify_path(task.plugin_dir) == "project":
                raise _Failure(
                    "lock_changed",
                    "The plugin directory is a workbench project and not managed here",
                )
            try:
                root_id, rel_code = catalog.rel_code_path_for(task.plugin_dir)
            except (AttributeError, ValueError) as exc:
                raise _Failure(
                    "lock_changed",
                    "The plugin directory is no longer managed while its dependencies were installed",
                ) from exc
            if root_id != "user":
                raise _Failure(
                    "lock_changed",
                    "The plugin directory is not a user plugin while its dependencies were installed",
                )
            target_rel_key = normalize_rel_key(rel_code)
            if _is_rel_pending_gc_in_doc(snap, target_rel_key):
                raise _Failure(
                    "lock_changed",
                    "The plugin generation is queued for cleanup while its dependencies were installed",
                )
            path_kind = catalog.classify_path(task.plugin_dir)
            if path_kind == "user_gen":
                found = find_install_by_rel_path_in_doc(
                    snap, "user", rel_code, include_removed=False
                )
                active_rec = get_install_record_in_doc(snap, task.plugin_id, root_id="user")
                active_rel = (
                    normalize_rel_key(str(active_rec.get("rel_code_path") or ""))
                    if isinstance(active_rec, Mapping)
                    else None
                )
                if found is None or (active_rel is not None and active_rel != target_rel_key):
                    raise _Failure(
                        "lock_changed",
                        "The plugin generation changed while its dependencies were installed",
                    )
                active_dir = catalog.resolve_active_dir(task.plugin_id, include_projects=False)
                if active_dir is None or active_dir != task.plugin_dir.resolve(strict=False):
                    raise _Failure(
                        "lock_changed",
                        "The plugin generation is no longer active while its dependencies were installed",
                    )
            else:
                found = find_install_by_rel_path_in_doc(
                    snap, "user", rel_code, include_removed=False
                )
                if (
                    found is None
                    and get_install_record_in_doc(snap, task.plugin_id, root_id="user") is not None
                ):
                    raise _Failure(
                        "lock_changed",
                        "The plugin was replaced by a newer generation while its dependencies were installed",
                    )

            vendor_key = make_vendor_key(current_digest)
            vendor_root = catalog.vendor_root
            target = vendor_root / vendor_key
            if os.path.lexists(to_long_path(target)) and not (
                _external_vendor_matches(target, current_digest)
                and not missing_requirements(task.plugin_dir, target)
            ):
                running_user = _find_running_plugin_using_vendor_key(
                    vendor_key,
                    exclude_plugin_id=task.plugin_id,
                    snap=snap,
                )
                if running_user is not None:
                    raise _Failure(
                        "plugin_running",
                        f"Shared vendor '{vendor_key}' is currently in use by running plugin '{running_user}'",
                    )

            token_file.unlink()
            os.makedirs(to_long_path(vendor_root), exist_ok=True)
            _swap_in_external_vendor(
                vendor_root,
                vendor_key,
                staging,
                current_digest,
                task.plugin_dir,
            )
            bound = _bind_vendor_in_host_state(
                plugin_id=task.plugin_id,
                plugin_dir=task.plugin_dir,
                vendor_key=vendor_key,
                lock_digest=current_digest,
                store=store,
                catalog=catalog,
            )
            if not bound:
                raise _Failure(
                    "lock_changed",
                    "The plugin generation changed while its dependencies were installed",
                )

        await asyncio.to_thread(swap)

    try:
        await commit()
    except PluginOperationBusy as exc:
        raise _Failure("busy", "Another plugin operation held the lock; try again") from exc
    except OSError as exc:
        moved = not task.plugin_dir.is_dir() or not staging.is_dir()
        raise _Failure(
            "lock_changed" if moved else "install_failed",
            f"external vendor could not be committed: {exc}",
        ) from exc
    finally:
        await asyncio.to_thread(_discard_staging, staging)


async def _refresh_registry(plugin_id: str) -> None:
    from plugin.server.application.plugins.registry_service import PluginRegistryService

    try:
        await PluginRegistryService().refresh_plugin(plugin_id)
    except Exception as exc:
        logger.warning(
            "registry refresh after dependency install failed plugin_id={} err_type={}",
            plugin_id,
            type(exc).__name__,
        )


async def _execute(task: _Task, *, install: bool) -> None:
    try:
        if not await asyncio.to_thread(
            dependencies_pending,
            task.plugin_dir,
            plugin_id=task.plugin_id,
        ):
            await asyncio.to_thread(_require_declaration, task.plugin_dir)
            if not await asyncio.to_thread(lock_install_applies, task.plugin_dir):
                raise _Failure("not_applicable", "The plugin has no uv.lock, or ships its own vendor/")
            task.state, task.phase = "completed", None
            return
        if install and task.lock_sha256 is not None:
            try:
                unchanged = await asyncio.to_thread(lock_sha256, task.plugin_dir) == task.lock_sha256
            except OSError:
                unchanged = False
            if not unchanged:
                install = False
        if not install or task.lock_sha256 is None:
            task.state = "planning"
            await asyncio.to_thread(_precheck, task)
            runtime = await _prepare_runtime(task, _PLAN_TIMEOUT_SECONDS)
            task.index_url = await plugin_dependency_index_url()
            await asyncio.to_thread(_plan_sync, task, runtime, time.monotonic() + _PLAN_TIMEOUT_SECONDS)
            if task.confirmed_lock_sha256 != task.lock_sha256:
                task.state, task.phase = "awaiting_confirmation", None
                return
        task.state = "installing"
        task.confirmed_lock_sha256 = task.lock_sha256
        await asyncio.to_thread(_precheck, task)
        runtime = await _prepare_runtime(task, _INSTALL_TIMEOUT_SECONDS)
        task.index_url = await plugin_dependency_index_url()
        staging = await asyncio.to_thread(
            _install_sync,
            task,
            runtime,
            time.monotonic() + _INSTALL_TIMEOUT_SECONDS,
        )
        task.phase = "committing"
        await _commit(task, staging)
        task.phase = "verifying"
        await _refresh_registry(task.plugin_id)
        task.state, task.phase = "completed", None
    except _Failure as exc:
        task.error_code, task.error_detail = exc.code, exc.detail
        task.state, task.phase = "failed", None
        logger.warning("plugin dependency install failed plugin_id={} code={}", task.plugin_id, exc.code)
    except asyncio.CancelledError:
        task.cancel.set()
        task.error_code, task.error_detail = "canceled", None
        task.state, task.phase = "failed", None
        raise
    except Exception as exc:
        task.error_code, task.error_detail = "internal_error", _redact(f"{type(exc).__name__}: {exc}")
        task.state, task.phase = "failed", None
        logger.exception("plugin dependency install failed unexpectedly plugin_id={}", task.plugin_id)


# ---------------------------------------------------------------------------
# Public API (called from the HTTP routes)


def _is_project_plugin_dir(plugin_dir: Path) -> bool:
    return PluginCodeCatalog().classify_path(plugin_dir) == "project"


def _status_for(plugin_id: str, plugin_dir: Path) -> dict[str, object]:
    if _is_project_plugin_dir(plugin_dir):
        return {"plugin_id": plugin_id, "state": None, "pending": False}
    with _tasks_lock:
        task = _tasks.get(plugin_id)
    active = task is not None and task.plugin_dir == plugin_dir
    if not active or task.runner is None or task.runner.done():
        invalid = _declaration_failure(plugin_id, plugin_dir)
        if invalid is not None:
            return invalid
    pending = dependencies_pending(plugin_dir, plugin_id=plugin_id)
    if active:
        assert task is not None
        return {**task.as_dict(), "pending": pending}
    return {"plugin_id": plugin_id, "state": None, "pending": pending}


async def get_dependency_status(plugin_id: str) -> dict[str, object]:
    """Whether the plugin needs its locked dependencies, and the current task if any."""
    plugin_dir = await asyncio.to_thread(_plugin_dir, plugin_id)
    if plugin_dir is None:
        return {"plugin_id": plugin_id, "state": None, "pending": False}
    return await asyncio.to_thread(_status_for, plugin_id, plugin_dir)


async def request_dependency_install(
    plugin_id: str,
    *,
    confirm_lock_sha256: str | None = None,
) -> dict[str, object]:
    """Plan (and, with the confirmed lock digest, install) the plugin's locked dependencies."""
    plugin_dir = await asyncio.to_thread(_plugin_dir, plugin_id)
    if plugin_dir is None:
        raise ServerDomainError(
            code="PLUGIN_DEPENDENCIES_NOT_APPLICABLE",
            message=f"Plugin '{plugin_id}' is built in; its dependencies are not installed here",
            status_code=400,
            details={"plugin_id": plugin_id},
        )
    if await asyncio.to_thread(_is_project_plugin_dir, plugin_dir):
        raise ServerDomainError(
            code="PLUGIN_DEPENDENCIES_NOT_APPLICABLE",
            message=f"Plugin '{plugin_id}' is a workbench project; its dependencies are not installed here",
            status_code=400,
            details={"plugin_id": plugin_id},
        )
    with _tasks_lock:
        task = _tasks.get(plugin_id)
        if task is not None and task.runner is not None and not task.runner.done():
            return task.as_dict()
    pending = await asyncio.to_thread(dependencies_pending, plugin_dir, plugin_id=plugin_id)
    if not pending:
        invalid = await asyncio.to_thread(_declaration_failure, plugin_id, plugin_dir)
        return invalid or {"plugin_id": plugin_id, "state": None, "pending": False}
    if await asyncio.to_thread(_plugin_running, plugin_id):
        return {
            "plugin_id": plugin_id,
            "state": "failed",
            "pending": True,
            "error_code": "plugin_running",
            "error_detail": None,
        }
    with _tasks_lock:
        task = _tasks.get(plugin_id)
        if task is not None and task.runner is not None and not task.runner.done():
            return task.as_dict()
        reuse = (
            task is not None
            and task.plugin_dir == plugin_dir
            and task.state == "awaiting_confirmation"
            and confirm_lock_sha256 is not None
            and confirm_lock_sha256 == task.lock_sha256
        )
        if reuse:
            assert task is not None
            install = True
            task.state = "installing"
            task.error_code = task.error_detail = None
            task.cancel = threading.Event()
        else:
            task = _Task(plugin_id, plugin_dir)
            install = False
        task.confirmed_lock_sha256 = confirm_lock_sha256
        if not install:
            task.plan = (None, ())
        _tasks[plugin_id] = task
        task.runner = asyncio.create_task(
            _execute(task, install=install),
            name=f"plugin-deps-{plugin_id}",
        )
    return task.as_dict()
