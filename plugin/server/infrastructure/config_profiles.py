from __future__ import annotations

import errno
import os
from collections.abc import Mapping
from pathlib import Path

from plugin.core.plugin_layout import resolve_plugin_layout
from plugin.server.infrastructure.error_mapping import http_exception
from plugin.utils.long_path import is_symlink_or_junction
from plugin.utils.path_resolution import PathResolutionCache

from plugin.logging_config import get_logger, info_once
from plugin.server.infrastructure.config_merge import RESERVED_TOP_LEVEL_SECTIONS, deep_merge

logger = get_logger("server.infrastructure.config_profiles")


class ProfileRegistryVanishedError(FileNotFoundError):
    """Raised when a previously discovered ``profiles.toml`` disappears before open."""

    def __init__(self, registry_path: Path, message: str) -> None:
        super().__init__(errno.ENOENT, message, str(registry_path))
        self.registry_path = Path(registry_path)

try:
    import tomllib  # type: ignore[attr-defined]
except ImportError:
    try:
        import tomli as tomllib  # type: ignore[no-redef]
    except ImportError:
        tomllib = None  # type: ignore[assignment]


def _to_string_key_mapping(raw: Mapping[object, object]) -> dict[str, object]:
    normalized: dict[str, object] = {}
    for key_obj, value in raw.items():
        if isinstance(key_obj, str):
            normalized[key_obj] = value
    return normalized


def is_symlink_or_reparse_point(path: Path) -> bool:
    """Return True if *path* is a symlink or a Windows directory junction."""
    return is_symlink_or_junction(path)


def has_symlink_or_reparse_in_chain(target: Path, root: Path) -> bool:
    """Return True if *target* or any component below *root* is a symlink/reparse point."""
    try:
        rel = target.relative_to(root)
    except ValueError:
        return True
    current = root
    if is_symlink_or_reparse_point(current):
        return True
    for part in rel.parts:
        current = current / part
        if is_symlink_or_reparse_point(current):
            return True
    return False


def resolve_profile_path(
    path_str: str,
    base_dir: Path,
    *,
    reject_symlinks: bool = False,
) -> Path | None:
    try:
        expanded = os.path.expandvars(os.path.expanduser(path_str))
        raw_obj = Path(expanded)
        resolved_base = base_dir.resolve()
        if not raw_obj.is_absolute():
            candidate = resolved_base / raw_obj
        else:
            candidate = raw_obj
        if reject_symlinks:
            # Check raw path components before resolve() so symlinks/junctions
            # pointing inside base_dir are rejected too.
            if not raw_obj.is_absolute():
                probe = resolved_base
                for part in raw_obj.parts:
                    if part in ("", "."):
                        continue
                    probe = probe / part
                    if is_symlink_or_reparse_point(probe):
                        logger.warning(
                            "Rejected symlink/reparse profile path: path={}, base_dir={}",
                            probe,
                            resolved_base,
                        )
                        return None
            elif has_symlink_or_reparse_in_chain(candidate, resolved_base):
                logger.warning(
                    "Rejected symlink/reparse absolute profile path: path={}, base_dir={}",
                    candidate,
                    resolved_base,
                )
                return None
        resolved_path = candidate.resolve()
        try:
            resolved_path.relative_to(resolved_base)
        except ValueError:
            logger.warning(
                "Rejected profile path outside base_dir: path={}, base_dir={}",
                resolved_path,
                resolved_base,
            )
            return None
        if reject_symlinks and has_symlink_or_reparse_in_chain(resolved_path, resolved_base):
            logger.warning(
                "Rejected symlink/reparse resolved profile path: path={}, base_dir={}",
                resolved_path,
                resolved_base,
            )
            return None
        return resolved_path
    except (OSError, RuntimeError, ValueError, TypeError):
        logger.warning(
            "Failed to resolve user profile path {!r} for base_dir {}",
            path_str,
            base_dir,
        )
        return None


def _resolve_state_config_dir(
    plugin_id: str,
    config_path: Path,
    *,
    state_config_dir: Path | None = None,
    read_cache: PathResolutionCache | None = None,
) -> Path | None:
    if state_config_dir is not None:
        return state_config_dir
    try:
        return resolve_plugin_layout(
            plugin_id,
            config_path.parent,
            read_cache=read_cache,
        ).config_path.parent
    except ValueError:
        return None


def _path_exists_strict(path: Path) -> bool:
    """Return True if ``path`` exists, propagating permission/I/O errors instead of hiding them."""
    try:
        path.stat()
        return True
    except FileNotFoundError:
        return False


def _load_profiles_cfg_from_dir(
    plugin_id: str,
    profiles_dir: Path,
    *,
    strict: bool = False,
    require_exists: bool = False,
) -> dict[str, object] | None:
    profiles_path = profiles_dir / "profiles.toml"

    if not require_exists:
        exists = _path_exists_strict(profiles_path) if strict else profiles_path.exists()
        if not exists:
            return None

    if tomllib is None:
        logger.warning(
            "Plugin {}: TOML library not available; cannot load profiles.toml",
            plugin_id,
        )
        if strict:
            raise RuntimeError(f"TOML library not available to load {profiles_path}")
        return None

    try:
        with profiles_path.open("rb") as profile_file:
            data = tomllib.load(profile_file)
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        logger.warning(
            "Plugin {}: failed to load profiles.toml from {}: {}; falling back",
            plugin_id,
            profiles_path,
            exc,
        )
        if strict:
            raise
        return None

    if not isinstance(data, Mapping):
        logger.warning(
            "Plugin {}: profiles.toml at {} is not a TOML table at root; got {!r}; falling back",
            plugin_id,
            profiles_path,
            type(data).__name__,
        )
        if strict:
            raise ValueError(f"profiles.toml at {profiles_path} is not a TOML table")
        return None

    profiles_cfg_obj = data.get("config_profiles")
    if not isinstance(profiles_cfg_obj, Mapping):
        logger.warning(
            "Plugin {}: 'config_profiles' table not found or invalid in profiles.toml at {}; falling back",
            plugin_id,
            profiles_path,
        )
        if strict:
            raise ValueError(
                f"profiles.toml at {profiles_path} is missing a valid [config_profiles] table"
            )
        return None

    # Every plugin rescan re-resolves profiles; report each source once per process.
    info_once(
        logger,
        ("config_profiles.using_profiles_toml", str(plugin_id), str(profiles_path)),
        "Plugin {}: using profiles.toml at {} for config_profiles; plugin.toml [plugin.config_profiles] will be ignored",
        plugin_id,
        profiles_path,
    )
    return _to_string_key_mapping(profiles_cfg_obj)


def load_profiles_cfg_from_file(
    plugin_id: str,
    config_path: Path,
) -> dict[str, object] | None:
    return _load_profiles_cfg_from_dir(plugin_id, config_path.parent)


def _extract_profiles_cfg_from_base_config(base_config: Mapping[object, object]) -> dict[str, object] | None:
    plugin_section_obj = base_config.get("plugin")
    if not isinstance(plugin_section_obj, Mapping):
        return None
    plugin_section = _to_string_key_mapping(plugin_section_obj)
    config_profiles_obj = plugin_section.get("config_profiles")
    if not isinstance(config_profiles_obj, Mapping):
        return None
    return _to_string_key_mapping(config_profiles_obj)


def _load_base_config_from_file(config_path: Path) -> dict[str, object] | None:
    if tomllib is None:
        return None
    try:
        with config_path.open("rb") as file_obj:
            base_obj = tomllib.load(file_obj)
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        logger.warning(
            "Failed to load base config {} for profile fallback: err_type={}, err={}",
            config_path,
            type(exc).__name__,
            str(exc),
        )
        return None
    if not isinstance(base_obj, Mapping):
        logger.warning(
            "Base config {} is not a TOML table at root for profile fallback: got {!r}",
            config_path,
            type(base_obj).__name__,
        )
        return None
    return _to_string_key_mapping(base_obj)


def _resolve_profiles_source(
    *,
    plugin_id: str,
    config_path: Path,
    base_config: Mapping[object, object] | None = None,
    state_config_dir: Path | None = None,
    read_cache: PathResolutionCache | None = None,
    strict_profile_read: bool = False,
    required_profiles_dir: Path | None = None,
) -> tuple[dict[str, object] | None, Path, Path, bool]:
    """Read-only dual-root profile lookup:

    1. ``state_dir/config/profiles.toml`` (if present and valid)
    2. ``installed_dir/profiles.toml`` (read-only fallback)
    3. ``manifest [plugin.config_profiles]`` (read-only fallback)

    Returns ``(profiles_cfg, active_base_dir, active_profiles_path, profiles_exists)``.
    Performs zero disk writes.
    """
    installed_dir = config_path.parent
    if required_profiles_dir is not None:
        req_dir = Path(required_profiles_dir)
        req_profiles_path = req_dir / "profiles.toml"
        try:
            req_cfg = _load_profiles_cfg_from_dir(
                plugin_id,
                req_dir,
                strict=True,
                require_exists=True,
            )
        except FileNotFoundError as exc:
            raise ProfileRegistryVanishedError(req_profiles_path, str(exc)) from exc
        except OSError as exc:
            exc.profile_registry_path = req_profiles_path  # type: ignore[attr-defined]
            raise
        if req_cfg is None:
            raise ValueError(
                f"profiles.toml at {req_profiles_path} is missing a valid [config_profiles] table"
            )
        return req_cfg, req_dir, req_profiles_path, True

    resolved_state_dir = _resolve_state_config_dir(
        plugin_id,
        config_path,
        state_config_dir=state_config_dir,
        read_cache=read_cache,
    )

    if resolved_state_dir is not None:
        state_profiles_path = resolved_state_dir / "profiles.toml"
        state_exists = (
            _path_exists_strict(state_profiles_path)
            if strict_profile_read
            else state_profiles_path.exists()
        )
        if state_exists:
            try:
                state_cfg = _load_profiles_cfg_from_dir(
                    plugin_id,
                    resolved_state_dir,
                    strict=strict_profile_read,
                    require_exists=strict_profile_read,
                )
            except FileNotFoundError as exc:
                raise ProfileRegistryVanishedError(state_profiles_path, str(exc)) from exc
            except OSError as exc:
                if strict_profile_read:
                    exc.profile_registry_path = state_profiles_path  # type: ignore[attr-defined]
                raise
            if state_cfg is not None:
                return state_cfg, resolved_state_dir, state_profiles_path, True

    installed_profiles_path = installed_dir / "profiles.toml"
    installed_exists = (
        _path_exists_strict(installed_profiles_path)
        if strict_profile_read
        else installed_profiles_path.exists()
    )
    if installed_exists:
        try:
            installed_cfg = _load_profiles_cfg_from_dir(
                plugin_id,
                installed_dir,
                strict=strict_profile_read,
                require_exists=strict_profile_read,
            )
        except FileNotFoundError as exc:
            raise ProfileRegistryVanishedError(installed_profiles_path, str(exc)) from exc
        except OSError as exc:
            if strict_profile_read:
                exc.profile_registry_path = installed_profiles_path  # type: ignore[attr-defined]
            raise
        if installed_cfg is not None:
            return installed_cfg, installed_dir, installed_profiles_path, True

    candidate_base = base_config if isinstance(base_config, Mapping) else _load_base_config_from_file(config_path)
    manifest_cfg = (
        _extract_profiles_cfg_from_base_config(candidate_base)
        if isinstance(candidate_base, Mapping)
        else None
    )
    canonical_profiles_path = (
        resolved_state_dir / "profiles.toml"
        if resolved_state_dir is not None
        else installed_profiles_path
    )
    if manifest_cfg is not None:
        return manifest_cfg, installed_dir, canonical_profiles_path, canonical_profiles_path.exists()

    return None, (resolved_state_dir or installed_dir), canonical_profiles_path, canonical_profiles_path.exists()


def _resolve_profiles_cfg(
    *,
    plugin_id: str,
    config_path: Path,
    base_config: Mapping[object, object] | None = None,
    state_config_dir: Path | None = None,
    read_cache: PathResolutionCache | None = None,
) -> dict[str, object] | None:
    profiles_cfg, _base_dir, _profiles_path, _exists = _resolve_profiles_source(
        plugin_id=plugin_id,
        config_path=config_path,
        base_config=base_config,
        state_config_dir=state_config_dir,
        read_cache=read_cache,
    )
    return profiles_cfg


def _resolve_active_profile_name(plugin_id: str, profiles_cfg: Mapping[object, object]) -> str | None:
    active_name: str | None = None
    raw_active = profiles_cfg.get("active")
    if isinstance(raw_active, str):
        active_name = raw_active.strip() or None

    env_key = f"NEKO_PLUGIN_{plugin_id.upper()}_PROFILE"
    env_override = os.getenv(env_key)
    if isinstance(env_override, str) and env_override.strip():
        active_name = env_override.strip()
    return active_name


def lookup_registered_profile_path(
    files_map: Mapping[str, str],
    profile_name: str,
) -> tuple[str, str] | None:
    raw_path = files_map.get(profile_name)
    if isinstance(raw_path, str) and raw_path.strip():
        return profile_name, raw_path
    if profile_name.isdigit():
        try:
            numeric_name = str(int(profile_name))
        except ValueError:
            numeric_name = ""
        if numeric_name:
            numeric_raw = files_map.get(numeric_name)
            if isinstance(numeric_raw, str) and numeric_raw.strip():
                return numeric_name, numeric_raw
    return None


def apply_user_config_profiles(
    *,
    plugin_id: str,
    base_config: dict[str, object],
    config_path: Path,
    state_config_dir: Path | None = None,
    read_cache: PathResolutionCache | None = None,
    strict_profile_read: bool = False,
    required_profiles_dir: Path | None = None,
) -> dict[str, object]:
    if not isinstance(base_config, Mapping):
        return base_config

    profiles_cfg, active_base_dir, _profiles_path, _exists = _resolve_profiles_source(
        plugin_id=plugin_id,
        config_path=config_path,
        base_config=base_config,
        state_config_dir=state_config_dir,
        read_cache=read_cache,
        strict_profile_read=strict_profile_read,
        required_profiles_dir=required_profiles_dir,
    )
    if profiles_cfg is None:
        return base_config
    active_name = _resolve_active_profile_name(plugin_id, profiles_cfg)

    if not active_name:
        return base_config

    files_map_obj = profiles_cfg.get("files")
    if not isinstance(files_map_obj, Mapping):
        logger.warning(
            "Plugin {}: [plugin.config_profiles.files] must be a table mapping profile names to paths; got {!r}",
            plugin_id,
            type(files_map_obj).__name__ if files_map_obj is not None else None,
        )
        return base_config
    files_map = _to_string_key_mapping(files_map_obj)

    active_entry = lookup_registered_profile_path(files_map, active_name)
    if active_entry is None:
        logger.warning(
            "Plugin {}: active profile '{}' not found in [plugin.config_profiles.files]",
            plugin_id,
            active_name,
        )
        return base_config
    _, raw_path = active_entry

    profile_path = resolve_profile_path(raw_path, active_base_dir)
    if profile_path is None:
        if strict_profile_read:
            raise ValueError(
                f"Active user profile path '{raw_path}' for plugin '{plugin_id}' could not be resolved"
            )
        return base_config

    try:
        profile_exists = (
            _path_exists_strict(profile_path)
            if strict_profile_read
            else profile_path.exists()
        )
    except OSError as exc:
        if strict_profile_read and _exists:
            exc.profile_registry_path = _profiles_path  # type: ignore[attr-defined]
        raise
    if not profile_exists:
        logger.warning(
            "Plugin {}: user profile file '{}' (resolved: {}) does not exist; using base config only",
            plugin_id,
            raw_path,
            profile_path,
        )
        if strict_profile_read:
            err = FileNotFoundError(
                f"Active user profile '{raw_path}' (resolved: {profile_path}) does not exist"
            )
            if _exists:
                err.profile_registry_path = _profiles_path  # type: ignore[attr-defined]
            raise err
        return base_config

    if tomllib is None:
        logger.warning(
            "Plugin {}: TOML library not available; cannot load user profile {}",
            plugin_id,
            profile_path,
        )
        if strict_profile_read:
            raise RuntimeError(f"TOML library not available to load user profile {profile_path}")
        return base_config

    try:
        with profile_path.open("rb") as profile_file:
            overlay_obj = tomllib.load(profile_file)
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        logger.warning(
            "Plugin {}: failed to load user profile {}: {}; using base config only",
            plugin_id,
            profile_path,
            exc,
        )
        if strict_profile_read:
            if isinstance(exc, OSError) and _exists:
                exc.profile_registry_path = _profiles_path  # type: ignore[attr-defined]
            raise
        return base_config

    if not isinstance(overlay_obj, Mapping):
        logger.warning(
            "Plugin {}: user profile {} is not a TOML table at root; got {!r}",
            plugin_id,
            profile_path,
            type(overlay_obj).__name__,
        )
        if strict_profile_read:
            raise ValueError(f"User profile {profile_path} is not a TOML table")
        return base_config
    overlay = _to_string_key_mapping(overlay_obj)

    if "plugin" in overlay:
        logger.error(
            "Plugin {}: user profile {} attempts to override [plugin] section; rejecting config",
            plugin_id,
            profile_path,
        )
        raise http_exception(
            status_code=400,
            detail=(
                f"User profile for plugin '{plugin_id}' must not define a top-level 'plugin' section; "
                f"found in {profile_path}"
            ),
        )

    merged = dict(base_config)
    for key, value in overlay.items():
        if key == "plugin" or key in RESERVED_TOP_LEVEL_SECTIONS:
            continue
        if isinstance(value, Mapping):
            value_mapping = _to_string_key_mapping(value)
            current_obj = merged.get(key)
            if isinstance(current_obj, Mapping):
                current_mapping = _to_string_key_mapping(current_obj)
                merged[key] = deep_merge(current_mapping, value_mapping)
            else:
                merged[key] = value_mapping
        else:
            merged[key] = value

    # Keyed by profile name too, so switching the active profile is reported again.
    info_once(
        logger,
        ("config_profiles.applied_profile", str(plugin_id), str(active_name), str(profile_path)),
        "Plugin {}: applied user config profile '{}' from {}",
        plugin_id,
        active_name,
        profile_path,
    )
    return merged


def get_profiles_state(
    *,
    plugin_id: str,
    config_path: Path,
    state_config_dir: Path | None = None,
    read_cache: PathResolutionCache | None = None,
) -> dict[str, object]:
    if tomllib is None:
        raise http_exception(status_code=500, detail="TOML library not available")

    profiles_cfg, active_base_dir, profiles_path, profiles_exists = _resolve_profiles_source(
        plugin_id=plugin_id,
        config_path=config_path,
        state_config_dir=state_config_dir,
        read_cache=read_cache,
    )

    active_name: str | None = None
    files_info: dict[str, object] = {}
    if isinstance(profiles_cfg, Mapping):
        active_name = _resolve_active_profile_name(plugin_id, profiles_cfg)

        files_map_obj = profiles_cfg.get("files")
        if isinstance(files_map_obj, Mapping):
            files_map = _to_string_key_mapping(files_map_obj)
            for name, raw_path_obj in files_map.items():
                if not isinstance(raw_path_obj, str):
                    continue
                resolved = resolve_profile_path(raw_path_obj, active_base_dir)
                files_info[name] = {
                    "path": raw_path_obj,
                    "resolved_path": str(resolved) if resolved is not None else None,
                    "exists": bool(resolved is not None and resolved.exists()),
                }

    return {
        "plugin_id": plugin_id,
        "profiles_path": str(profiles_path),
        "profiles_exists": profiles_exists,
        "config_profiles": {
            "active": active_name,
            "files": files_info,
        }
        if profiles_cfg is not None
        else None,
    }


def get_profile_config(
    *,
    plugin_id: str,
    profile_name: str,
    config_path: Path,
    state_config_dir: Path | None = None,
    read_cache: PathResolutionCache | None = None,
) -> dict[str, object]:
    if tomllib is None:
        raise http_exception(status_code=500, detail="TOML library not available")
    if not profile_name:
        raise http_exception(status_code=400, detail="profile_name is required")

    profiles_cfg, active_base_dir, _profiles_path, _exists = _resolve_profiles_source(
        plugin_id=plugin_id,
        config_path=config_path,
        state_config_dir=state_config_dir,
        read_cache=read_cache,
    )

    raw_path: str | None = None
    resolved_name: str | None = None
    if isinstance(profiles_cfg, Mapping):
        files_map_obj = profiles_cfg.get("files")
        if isinstance(files_map_obj, Mapping):
            files_map = _to_string_key_mapping(files_map_obj)
            registered = lookup_registered_profile_path(files_map, profile_name)
            if registered is not None:
                resolved_name, raw_path = registered

    if raw_path is None:
        if (
            "/" in profile_name
            or "\\" in profile_name
            or profile_name in {".", ".."}
        ):
            raise http_exception(status_code=400, detail="Invalid profile_name")
        raw_path = f"profiles/{profile_name}.toml"

    profile_path = resolve_profile_path(raw_path, active_base_dir)
    resolved_str: str | None = None
    exists = False
    config: dict[str, object] = {}

    if profile_path is not None:
        resolved_str = str(profile_path)
        exists = profile_path.exists()
        if exists:
            try:
                with profile_path.open("rb") as profile_file:
                    data = tomllib.load(profile_file)
            except (ValueError, TypeError) as exc:
                logger.warning(
                    "Plugin {}: failed to load profile {} at {}: {}",
                    plugin_id,
                    profile_name,
                    profile_path,
                    exc,
                )
                raise http_exception(
                    status_code=400,
                    detail=f"Failed to parse profile '{profile_name}'",
                ) from exc
            except (OSError, RuntimeError) as exc:
                logger.warning(
                    "Plugin {}: failed to read profile {} at {}: {}",
                    plugin_id,
                    profile_name,
                    profile_path,
                    exc,
                )
                raise http_exception(
                    status_code=500,
                    detail=f"Failed to read profile '{profile_name}'",
                ) from exc
            if isinstance(data, Mapping):
                config = _to_string_key_mapping(data)

    return {
        "plugin_id": plugin_id,
        "profile": {
            "name": profile_name,
            "resolved_name": resolved_name,
            "path": raw_path,
            "resolved_path": resolved_str,
            "exists": exists,
        },
        "config": config,
    }
