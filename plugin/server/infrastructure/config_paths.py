from __future__ import annotations

import re
import tomllib
from pathlib import Path

from plugin.server.infrastructure.error_mapping import http_exception

from plugin.core.plugin_layout import PluginLayout, resolve_plugin_layout
from plugin.logging_config import get_logger
from plugin.server.infrastructure.config_access import get_config_access
from plugin.server.infrastructure.config_locking import get_plugin_update_lock
from plugin.server.infrastructure.config_protected import strip_manifest_only_sections
from plugin.server.infrastructure.config_storage import atomic_write_bytes
from plugin.server.infrastructure.config_toml import dump_toml_bytes

logger = get_logger("server.infrastructure.config_paths")


def _get_state():
    bound = globals().get("state")
    if bound is not None:
        return bound
    from plugin.core.state import state as _state

    globals()["state"] = _state
    return _state


def _get_plugin_config_roots():
    bound = globals().get("PLUGIN_CONFIG_ROOTS")
    if bound is not None:
        return bound
    from plugin.settings import PLUGIN_CONFIG_ROOTS as _roots

    globals()["PLUGIN_CONFIG_ROOTS"] = _roots
    return _roots


def __getattr__(name: str):
    if name == "state":
        return _get_state()
    if name == "PLUGIN_CONFIG_ROOTS":
        return _get_plugin_config_roots()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _registered_plugin_config_candidates(plugin_id: str) -> tuple[object, ...]:
    """The config paths the registry holds for ``plugin_id``, unresolved.

    Raises ``TimeoutError`` when the registry is busy.
    """
    candidates: list[object] = []

    current_state = _get_state()
    with current_state.acquire_plugins_read_lock():
        meta = current_state.plugins.get(plugin_id)
        if isinstance(meta, dict):
            candidates.append(meta.get("config_path"))
        elif meta is not None:
            candidates.append(getattr(meta, "config_path", None))

    with current_state.acquire_plugin_hosts_read_lock():
        host = current_state.plugin_hosts.get(plugin_id)
        if host is not None:
            candidates.append(getattr(host, "config_path", None))
    return tuple(candidates)


def _resolve_registered_plugin_config_path(
    plugin_id: str, candidates: tuple[object, ...] | None = None
) -> Path | None:
    if candidates is None:
        candidates = _registered_plugin_config_candidates(plugin_id)

    for candidate in candidates:
        if candidate is None:
            continue
        try:
            path = Path(candidate).resolve()
        except (TypeError, ValueError, OSError, RuntimeError) as exc:
            logger.warning(
                "Plugin config registered path ignored: plugin_id={}, candidate_type={}, err_type={}, err={}",
                plugin_id,
                type(candidate).__name__,
                type(exc).__name__,
                str(exc),
            )
            continue
        if path.is_file() and path.name == "plugin.toml":
            logger.debug(
                "Plugin config path resolved from registered metadata: plugin_id={}, config_path={}",
                plugin_id,
                path,
            )
            return path
        logger.warning(
            "Plugin config registered path ignored: plugin_id={}, config_path={}, exists={}, is_file={}, name={}",
            plugin_id,
            path,
            path.exists(),
            path.is_file(),
            path.name,
        )

    return None


def _catalogs_for_configured_roots() -> list:
    from plugin import settings as _settings
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog

    configured = tuple(Path(root).resolve(strict=False) for root in _get_plugin_config_roots())
    if not configured:
        return []
    builtin_default = Path(_settings.BUILTIN_PLUGIN_CONFIG_ROOT).resolve(strict=False)
    default_roots = (
        _settings.get_user_plugin_exec_root().resolve(strict=False),
        builtin_default,
    )
    if configured == default_roots:
        return [PluginCodeCatalog()]
    if len(configured) == 2:
        return [
            PluginCodeCatalog(
                user_exec_root=configured[0],
                builtin_root=configured[1],
            )
        ]
    if len(configured) == 1:
        root = configured[0]
        if root == builtin_default:
            return [PluginCodeCatalog(user_exec_root=root, builtin_root=root)]
        return [
            PluginCodeCatalog(
                user_exec_root=root,
                builtin_root=root / ".__no_builtin__",
            )
        ]
    return [
        PluginCodeCatalog(
            user_exec_root=root,
            builtin_root=root / ".__no_builtin__",
        )
        for root in configured
    ]


def get_plugin_config_path(plugin_id: str) -> Path:
    snapshot = get_config_access(plugin_id)
    if snapshot is not None:
        return snapshot.manifest_path
    if not re.match(r"^[a-zA-Z0-9_-]+$", plugin_id):
        raise http_exception(
            status_code=400,
            detail=(
                f"Invalid plugin_id: '{plugin_id}'. Only alphanumeric characters, "
                "underscores, and hyphens are allowed."
            ),
        )

    registered_path = _resolve_registered_plugin_config_path(plugin_id)
    if registered_path is not None:
        return registered_path

    # Resolve active manifest via PluginCodeCatalog (HostStateStore active
    # rel_code_path first, then flat user fallback, then builtin).
    for catalog in _catalogs_for_configured_roots():
        try:
            active_dir = catalog.resolve_active_dir(plugin_id, include_projects=False)
        except (OSError, RuntimeError, ValueError) as exc:
            raise http_exception(
                status_code=400,
                detail=f"Invalid plugin_id: '{plugin_id}'. {str(exc)}",
            ) from exc
        if active_dir is not None:
            config_file = (active_dir / "plugin.toml").resolve(strict=False)
            if config_file.is_file():
                logger.debug(
                    "Plugin config path resolved from code catalog: plugin_id={}, config_path={}",
                    plugin_id,
                    config_file,
                )
                return config_file

    # Directory-name fallback for manifests whose [plugin].id differs from directory name.
    for root in _get_plugin_config_roots():
        config_file = root / plugin_id / "plugin.toml"
        try:
            resolved_path = config_file.resolve()
            root_resolved = root.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise http_exception(
                status_code=400,
                detail=f"Invalid plugin_id: '{plugin_id}'. {str(exc)}",
            ) from exc

        if hasattr(resolved_path, "is_relative_to"):
            if not resolved_path.is_relative_to(root_resolved):  # type: ignore[attr-defined]
                continue
        else:
            resolved_str = str(resolved_path)
            root_str = str(root_resolved)
            if not resolved_str.startswith(root_str):
                continue

        if config_file.exists():
            logger.debug(
                "Plugin config path resolved from config root: plugin_id={}, root={}, config_path={}",
                plugin_id,
                root,
                config_file,
            )
            return config_file

    raise http_exception(
        status_code=404,
        detail=f"Plugin '{plugin_id}' configuration not found",
    )


def get_plugin_manifest_path(plugin_id: str) -> Path:
    """Return the installed payload manifest.

    ``get_plugin_config_path`` remains the compatibility name while callers are
    migrated away from treating the manifest as writable runtime config.
    """

    return get_plugin_config_path(plugin_id)


def _runtime_layout(
    plugin_id: str,
    manifest_path: Path | None,
) -> PluginLayout:
    if manifest_path is None:
        manifest_path = get_plugin_manifest_path(plugin_id)
    return resolve_plugin_layout(plugin_id, manifest_path.parent)


def get_plugin_runtime_config_path(
    plugin_id: str,
    *,
    manifest_path: Path | None = None,
) -> Path:
    """Return the runtime path using current installation and storage paths."""
    return _runtime_layout(plugin_id, manifest_path).config_path


def ensure_plugin_runtime_config(
    plugin_id: str,
    *,
    manifest_path: Path | None = None,
) -> Path:
    """Initialize runtime config using current installation and storage paths."""
    layout = _runtime_layout(plugin_id, manifest_path)
    return ensure_plugin_layout_runtime_config(layout)


def ensure_plugin_layout_runtime_config(layout: PluginLayout) -> Path:
    target = layout.config_path
    with get_plugin_update_lock(layout.plugin_id):
        if target.exists():
            if target.is_file():
                return target
            raise http_exception(
                status_code=500,
                detail=f"Plugin '{layout.plugin_id}' runtime config path is not a file: {target}",
            )

        example_source = layout.installed_dir / "config.example.toml"
        seed_source = example_source if example_source.is_file() else layout.manifest_path
        try:
            raw_bytes = seed_source.read_bytes()
            try:
                seed_data = tomllib.loads(raw_bytes.decode("utf-8"))
            except (tomllib.TOMLDecodeError, UnicodeDecodeError):
                payload = raw_bytes
            else:
                if seed_source == example_source and not any(
                    section in seed_data for section in ("plugin", "permissions")
                ):
                    payload = raw_bytes
                else:
                    purified = strip_manifest_only_sections(seed_data)
                    payload = dump_toml_bytes(purified)
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(
                target=target,
                payload=payload,
                prefix=".plugin_config_init_",
            )
        except OSError as exc:
            raise http_exception(
                status_code=500,
                detail=f"Failed to initialize runtime config for plugin '{layout.plugin_id}': {exc}",
            ) from exc
        return target


__all__ = [
    "get_plugin_config_path",
    "get_plugin_manifest_path",
    "get_plugin_runtime_config_path",
    "ensure_plugin_layout_runtime_config",
    "ensure_plugin_runtime_config",
]
