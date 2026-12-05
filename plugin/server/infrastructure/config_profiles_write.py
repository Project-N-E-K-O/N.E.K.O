from __future__ import annotations

from collections.abc import Mapping
import os
import threading
from pathlib import Path

from fastapi import HTTPException

from plugin.logging_config import get_logger
from plugin.server.infrastructure.config_merge import deep_merge, strip_reserved_sections
from plugin.server.infrastructure.config_paths import ensure_plugin_runtime_config, get_plugin_config_path
from plugin.server.infrastructure.config_profiles import (
    _extract_profiles_cfg_from_base_config,
    _load_base_config_from_file,
    _resolve_active_profile_name,
    get_profile_config,
    get_profiles_state,
    is_symlink_or_reparse_point,
    lookup_registered_profile_path,
    resolve_profile_path,
)
from plugin.server.infrastructure.config_locking import get_plugin_update_lock, plugin_config_file_lock
from plugin.server.infrastructure.config_storage import ConfigCommitGuard, atomic_commit_bytes_batch
from plugin.server.infrastructure.config_toml import (
    dump_toml_bytes,
    require_toml_reader,
    require_toml_writer,
)

logger = get_logger("server.infrastructure.config_profiles_write")


def _get_plugin_lock(plugin_id: str) -> threading.RLock:
    """Return the shared per-plugin lock used by all config reads and writes."""
    return get_plugin_update_lock(plugin_id)


def _require_toml_read_write() -> None:
    require_toml_reader()
    require_toml_writer()


def _load_profiles_file_for_update(*, plugin_id: str, profiles_path: Path, op: str) -> dict[str, object]:
    if not profiles_path.exists():
        return {}
    reader = require_toml_reader()

    try:
        with profiles_path.open("rb") as profile_file:
            data = reader.load(profile_file)
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        logger.warning(
            "Plugin {}: failed to load profiles.toml from {} for {}: {}",
            plugin_id,
            profiles_path,
            op,
            str(exc),
        )
        raise HTTPException(
            status_code=400,
            detail=f"Failed to load profiles.toml: {str(exc)}",
        ) from exc

    if isinstance(data, dict):
        normalized_data: dict[str, object] = {}
        for key_obj, value in data.items():
            if isinstance(key_obj, str):
                normalized_data[key_obj] = value
        return normalized_data
    return {}


def _normalize_profiles_config(payload: dict[str, object]) -> tuple[dict[str, object], dict[str, str]]:
    profiles_cfg_obj = payload.get("config_profiles")
    profiles_cfg: dict[str, object]
    if isinstance(profiles_cfg_obj, dict):
        profiles_cfg = {str(key): value for key, value in profiles_cfg_obj.items()}
    else:
        profiles_cfg = {}

    files_map_obj = profiles_cfg.get("files")
    files_map: dict[str, str] = {}
    if isinstance(files_map_obj, dict):
        for key_obj, value in files_map_obj.items():
            if isinstance(key_obj, str) and isinstance(value, str):
                files_map[key_obj] = value
    profiles_cfg["files"] = files_map
    return profiles_cfg, files_map


def _atomic_commit_batch(
    *,
    byte_writes: list[tuple[Path, bytes, str]],
    toml_writes: list[tuple[Path, dict[str, object], str]],
    commit_guard: ConfigCommitGuard | None,
) -> None:
    """Persist copied profile files and updated TOML files atomically.

    All overlay files are replaced before ``profiles.toml`` (last in ``toml_writes``)
    so a crash mid-migration never exposes a half-migrated ``state_dir/config/profiles.toml``.
    """
    writes = list(byte_writes)
    for dst_path, payload, prefix in toml_writes:
        writes.append((dst_path, dump_toml_bytes(payload), prefix))
    atomic_commit_bytes_batch(
        writes=writes,
        commit_guard=commit_guard,
        ensure_parent=True,
    )


def _validate_profile_name(profile_name: object) -> str:
    if not isinstance(profile_name, str) or not profile_name.strip():
        raise HTTPException(status_code=400, detail="profile_name is required")
    normalized = profile_name.strip()
    if (
        "/" in normalized
        or "\\" in normalized
        or "\x00" in normalized
        or ":" in normalized
        or ".." in normalized
        or normalized in {".", ".."}
    ):
        raise HTTPException(status_code=400, detail="Invalid profile_name")
    return normalized


def _sanitize_profile_leaf_stem(name: str) -> str:
    """Sanitize an arbitrary legacy profile key into a safe single filename stem."""
    sanitized = name.strip()
    for bad in ("/", "\\", "\x00", ":"):
        sanitized = sanitized.replace(bad, "_")
    while ".." in sanitized:
        sanitized = sanitized.replace("..", "_")
    sanitized = sanitized.strip(".")
    return sanitized or "profile"


def _resolve_contained_profile_dest(
    rel_path: str,
    state_config_dir: Path,
    *,
    name: str,
    detail: str | None = None,
) -> Path:
    """Resolve *rel_path* strictly inside ``state_config_dir / 'profiles'``."""
    error_detail = detail or f"Invalid destination profile path for '{name}'"
    if (
        not isinstance(rel_path, str)
        or not rel_path.strip()
        or "\x00" in rel_path
        or "\\" in rel_path
        or rel_path.startswith("/")
    ):
        raise HTTPException(status_code=400, detail=error_detail)
    rel_obj = Path(rel_path)
    if rel_obj.is_absolute() or ".." in rel_obj.parts:
        raise HTTPException(status_code=400, detail=error_detail)
    dst_path = resolve_profile_path(rel_path, state_config_dir, reject_symlinks=True)
    if dst_path is None:
        raise HTTPException(status_code=400, detail=error_detail)
    profiles_root = (state_config_dir / "profiles").resolve(strict=False)
    resolved_dst = dst_path.resolve(strict=False)
    try:
        rel_inside_profiles = resolved_dst.relative_to(profiles_root)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=error_detail) from exc
    if not rel_inside_profiles.parts:
        raise HTTPException(status_code=400, detail=error_detail)
    return dst_path


def _profile_affects_active(
    *,
    base_dir: Path,
    files_map: Mapping[str, str],
    profile_name: str,
    profile_path: Path,
    active_name: str | None,
) -> bool:
    if active_name is None:
        return False
    if active_name == profile_name:
        return True
    active_entry = lookup_registered_profile_path(files_map, active_name)
    if active_entry is None:
        return False
    _, active_raw = active_entry
    active_path = resolve_profile_path(active_raw, base_dir)
    return active_path is not None and active_path == profile_path


def _plan_copy_forward_from_installed(
    *,
    plugin_id: str,
    manifest_path: Path,
    state_config_dir: Path,
    op: str,
) -> tuple[dict[str, object], dict[Path, Path]]:
    """Inspect legacy ``installed_dir`` profile state and build a safe copy-forward plan.

    Returns ``(profiles_toml_data, dst_path -> src_path)`` without performing any disk writes.
    Verifies zero symlinks/reparse points and strict containment inside ``installed_dir``.
    """
    if is_symlink_or_reparse_point(manifest_path.parent):
        raise HTTPException(
            status_code=400,
            detail=f"Plugin '{plugin_id}' installed directory must not be a symlink or reparse point",
        )
    installed_dir = manifest_path.parent.resolve()

    installed_profiles_path = installed_dir / "profiles.toml"
    data: dict[str, object] = {}
    if installed_profiles_path.exists():
        if is_symlink_or_reparse_point(installed_profiles_path):
            raise HTTPException(
                status_code=400,
                detail=f"Legacy profiles.toml for plugin '{plugin_id}' must not be a symlink or reparse point",
            )
        data = _load_profiles_file_for_update(
            plugin_id=plugin_id,
            profiles_path=installed_profiles_path,
            op=op,
        )

    if not isinstance(data.get("config_profiles"), dict):
        base_cfg = _load_base_config_from_file(manifest_path)
        manifest_profiles = (
            _extract_profiles_cfg_from_base_config(base_cfg)
            if isinstance(base_cfg, Mapping)
            else None
        )
        if isinstance(manifest_profiles, dict):
            data["config_profiles"] = dict(manifest_profiles)

    if not isinstance(data.get("config_profiles"), dict):
        return data, {}

    profiles_cfg, files_map = _normalize_profiles_config(data)
    new_files_map: dict[str, str] = {}
    dst_to_src: dict[Path, Path] = {}
    src_to_rel: dict[Path, str] = {}
    used_rels: set[str] = set()

    def _rel_key(rel_path: str) -> str:
        return rel_path.casefold() if os.name == "nt" else rel_path

    resolved_entries: list[tuple[str, Path, Path]] = []
    for name, raw_path in files_map.items():
        if not raw_path.strip():
            # Preserve blank placeholder entries so numeric alias fallback stays identical.
            new_files_map[name] = raw_path
            continue

        src_path = resolve_profile_path(raw_path, installed_dir, reject_symlinks=True)
        if src_path is None:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid legacy profile path for '{name}': escapes installed_dir or uses symlink",
            )
        try:
            rel_from_installed = src_path.relative_to(installed_dir)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid legacy profile path for '{name}': outside installed_dir",
            ) from exc

        resolved_entries.append((name, src_path, rel_from_installed))
        if len(rel_from_installed.parts) >= 2 and rel_from_installed.parts[0] == "profiles":
            candidate_rel = rel_from_installed.as_posix()
            if src_path not in src_to_rel:
                key = _rel_key(candidate_rel)
                if key in used_rels:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Conflicting legacy profile destination path for '{name}': {candidate_rel}",
                    )
                dst_path = _resolve_contained_profile_dest(
                    candidate_rel,
                    state_config_dir,
                    name=name,
                )
                src_to_rel[src_path] = candidate_rel
                used_rels.add(key)
                if src_path.is_file():
                    dst_to_src[dst_path] = src_path

    for name, src_path, rel_from_installed in resolved_entries:
        if src_path in src_to_rel:
            dest_rel = src_to_rel[src_path]
        else:
            safe_name = _sanitize_profile_leaf_stem(name)
            safe_leaf = (
                rel_from_installed.name
                if rel_from_installed.suffix == ".toml"
                else f"{safe_name}.toml"
            )
            candidate_rel = f"profiles/{safe_leaf}"
            if _rel_key(candidate_rel) in used_rels:
                candidate_rel = f"profiles/{safe_name}.toml"
            if _rel_key(candidate_rel) in used_rels:
                candidate_rel = f"profiles/{rel_from_installed.as_posix()}"
            if _rel_key(candidate_rel) in used_rels:
                suffix = 2
                while _rel_key(f"profiles/{safe_name}__{suffix}.toml") in used_rels:
                    suffix += 1
                candidate_rel = f"profiles/{safe_name}__{suffix}.toml"

            dst_path = _resolve_contained_profile_dest(
                candidate_rel,
                state_config_dir,
                name=name,
            )
            src_to_rel[src_path] = candidate_rel
            used_rels.add(_rel_key(candidate_rel))
            if src_path.is_file():
                dst_to_src[dst_path] = src_path
            dest_rel = candidate_rel

        new_files_map[name] = dest_rel

    profiles_cfg["files"] = new_files_map
    data["config_profiles"] = profiles_cfg
    return data, dst_to_src


def _build_copy_byte_writes(
    dst_to_src: Mapping[Path, Path],
    *,
    exclude: set[Path] | None = None,
    allowed_paths: set[Path] | None = None,
) -> list[tuple[Path, bytes, str]]:
    excluded = exclude or set()
    writes: list[tuple[Path, bytes, str]] = []
    for dst_path, src_path in dst_to_src.items():
        if dst_path in excluded:
            continue
        if allowed_paths is not None and dst_path not in allowed_paths:
            continue
        try:
            raw_bytes = src_path.read_bytes()
        except OSError as exc:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to read legacy profile file {src_path.name}: {exc}",
            ) from exc
        writes.append((dst_path, raw_bytes, ".profile_copy_"))
    return writes


def _ensure_profiles_seeded_for_write(
    *,
    plugin_id: str,
    manifest_path: Path,
    state_config_dir: Path,
    op: str,
) -> tuple[dict[str, object], dict[Path, Path], bool, bool]:
    """Load ``state_dir/config/profiles.toml`` and seed from legacy/manifest if missing.

    Returns ``(data, dst_to_src, state_file_existed, had_profiles_table)``.
    """
    state_profiles_path = state_config_dir / "profiles.toml"
    dst_to_src: dict[Path, Path] = {}
    if state_profiles_path.exists():
        data = _load_profiles_file_for_update(
            plugin_id=plugin_id,
            profiles_path=state_profiles_path,
            op=op,
        )
        had_profiles_table = isinstance(data.get("config_profiles"), dict)
        if not had_profiles_table:
            seeded_data, dst_to_src = _plan_copy_forward_from_installed(
                plugin_id=plugin_id,
                manifest_path=manifest_path,
                state_config_dir=state_config_dir,
                op=op,
            )
            if isinstance(seeded_data.get("config_profiles"), dict):
                data["config_profiles"] = seeded_data["config_profiles"]
        return data, dst_to_src, True, had_profiles_table

    data, dst_to_src = _plan_copy_forward_from_installed(
        plugin_id=plugin_id,
        manifest_path=manifest_path,
        state_config_dir=state_config_dir,
        op=op,
    )
    return data, dst_to_src, False, False


def migrate_profiles_to_state_dir(
    plugin_id: str,
    *,
    manifest_path: Path | None = None,
) -> bool:
    """Atomically copy legacy ``installed_dir`` profiles into ``state_dir/config/``.

    Safe to call before plugin upgrade/replace. Returns True if profiles were migrated,
    False if already in ``state_dir/config/`` or if no legacy profiles exist.
    """
    _require_toml_read_write()
    lock = _get_plugin_lock(plugin_id)
    resolved_manifest = manifest_path if manifest_path is not None else get_plugin_config_path(plugin_id)
    with lock:
        runtime_config_path = ensure_plugin_runtime_config(plugin_id, manifest_path=resolved_manifest)
        state_config_dir = runtime_config_path.parent
        state_profiles_path = state_config_dir / "profiles.toml"
        with plugin_config_file_lock(runtime_config_path):
            if state_profiles_path.exists():
                return False
            data, dst_to_src = _plan_copy_forward_from_installed(
                plugin_id=plugin_id,
                manifest_path=resolved_manifest,
                state_config_dir=state_config_dir,
                op="migrate",
            )
            if not isinstance(data.get("config_profiles"), dict) and not dst_to_src:
                return False
            byte_writes = _build_copy_byte_writes(dst_to_src)
            _atomic_commit_batch(
                byte_writes=byte_writes,
                toml_writes=[(state_profiles_path, data, ".profiles_")],
                commit_guard=None,
            )
            return True


def upsert_profile_config(
    *,
    plugin_id: str,
    profile_name: str,
    config: dict[str, object],
    make_active: bool | None,
    commit_guard: ConfigCommitGuard | None = None,
) -> dict[str, object]:
    _require_toml_read_write()
    if "plugin" in config:
        raise HTTPException(
            status_code=400,
            detail="Profile config must not define top-level 'plugin' section.",
        )
    # Reserved tables are read from plugin.toml only and are ignored in a
    # profile; drop them so a save does not keep dead settings around.
    config = strip_reserved_sections(config)
    profile_name = _validate_profile_name(profile_name)

    lock = _get_plugin_lock(plugin_id)
    config_path = get_plugin_config_path(plugin_id)
    with lock:
        runtime_config_path = ensure_plugin_runtime_config(plugin_id, manifest_path=config_path)
        state_config_dir = runtime_config_path.parent
        with plugin_config_file_lock(runtime_config_path):
            state_profiles_path = state_config_dir / "profiles.toml"
            data, dst_to_src, _, _ = _ensure_profiles_seeded_for_write(
                plugin_id=plugin_id,
                manifest_path=config_path,
                state_config_dir=state_config_dir,
                op="upsert",
            )

            profiles_cfg, files_map = _normalize_profiles_config(data)
            previous_active = _resolve_active_profile_name(plugin_id, profiles_cfg)

            raw_path = files_map.get(profile_name)
            synthesized_default_path = False
            if not isinstance(raw_path, str) or not raw_path.strip():
                raw_path = f"profiles/{profile_name}.toml"
                files_map[profile_name] = raw_path
                synthesized_default_path = True

            if make_active or ("active" not in profiles_cfg or not profiles_cfg.get("active")):
                profiles_cfg["active"] = profile_name

            data["config_profiles"] = profiles_cfg

            profile_path = _resolve_contained_profile_dest(
                raw_path,
                state_config_dir,
                name=profile_name,
                detail="Invalid profile path",
            )
            if synthesized_default_path and profile_path.parent != (state_config_dir / "profiles").resolve(strict=False):
                raise HTTPException(status_code=400, detail="Invalid profile path")

            try:
                profile_path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to create profile directory: {profile_path.parent}",
                ) from exc

            byte_writes = _build_copy_byte_writes(dst_to_src, exclude={profile_path})
            _atomic_commit_batch(
                byte_writes=byte_writes,
                toml_writes=[
                    (profile_path, config, ".profile_"),
                    (state_profiles_path, data, ".profiles_"),
                ],
                commit_guard=commit_guard,
            )

            active_name = _resolve_active_profile_name(plugin_id, profiles_cfg)
            affected_active = (previous_active != active_name) or _profile_affects_active(
                base_dir=state_config_dir,
                files_map=files_map,
                profile_name=profile_name,
                profile_path=profile_path,
                active_name=active_name,
            )
            result = get_profile_config(
                plugin_id=plugin_id,
                profile_name=profile_name,
                config_path=config_path,
                state_config_dir=state_config_dir,
            )
            result["active_profile"] = active_name
            result["affected_active"] = affected_active
            return result


def update_profile_config(
    *,
    plugin_id: str,
    profile_name: str,
    updates: dict[str, object],
) -> dict[str, object]:
    _require_toml_read_write()
    if "plugin" in updates:
        raise HTTPException(
            status_code=400,
            detail="Profile config must not define top-level 'plugin' section.",
        )
    # Reserved tables are read from plugin.toml only and are ignored in a
    # profile; drop them so a save does not keep dead settings around.
    updates = strip_reserved_sections(updates)
    profile_name = _validate_profile_name(profile_name)

    lock = _get_plugin_lock(plugin_id)
    config_path = get_plugin_config_path(plugin_id)
    with lock:
        runtime_config_path = ensure_plugin_runtime_config(plugin_id, manifest_path=config_path)
        state_config_dir = runtime_config_path.parent
        with plugin_config_file_lock(runtime_config_path):
            state_profiles_path = state_config_dir / "profiles.toml"
            data, dst_to_src, state_existed, had_profiles_table = _ensure_profiles_seeded_for_write(
                plugin_id=plugin_id,
                manifest_path=config_path,
                state_config_dir=state_config_dir,
                op="update",
            )
            needs_profiles_toml_write = (not state_existed) or (
                not had_profiles_table and isinstance(data.get("config_profiles"), dict)
            )

            profiles_cfg, files_map = _normalize_profiles_config(data)
            registered = lookup_registered_profile_path(files_map, profile_name)
            if registered is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Profile '{profile_name}' not found",
                )
            _, raw_path = registered

            profile_path = _resolve_contained_profile_dest(
                raw_path,
                state_config_dir,
                name=profile_name,
                detail="Invalid profile path",
            )

            existing_source: Path | None = None
            if profile_path.exists():
                existing_source = profile_path
            elif profile_path in dst_to_src and dst_to_src[profile_path].exists():
                existing_source = dst_to_src[profile_path]

            existing_profile: dict[str, object] = {}
            if existing_source is not None:
                reader = require_toml_reader()
                try:
                    with existing_source.open("rb") as profile_file:
                        loaded = reader.load(profile_file)
                except (ValueError, TypeError) as exc:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Failed to parse profile '{profile_name}'",
                    ) from exc
                except (OSError, RuntimeError) as exc:
                    raise HTTPException(
                        status_code=500,
                        detail=f"Failed to read profile '{profile_name}'",
                    ) from exc
                if isinstance(loaded, dict):
                    existing_profile = {
                        k: v for k, v in loaded.items() if isinstance(k, str)
                    }

            merged = deep_merge(existing_profile, updates)
            if "plugin" in merged:
                raise HTTPException(
                    status_code=400,
                    detail="Profile config must not define top-level 'plugin' section.",
                )

            try:
                profile_path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to create profile directory: {profile_path.parent}",
                ) from exc

            byte_writes = _build_copy_byte_writes(dst_to_src, exclude={profile_path})
            toml_writes: list[tuple[Path, dict[str, object], str]] = [
                (profile_path, merged, ".profile_"),
            ]
            if needs_profiles_toml_write:
                data["config_profiles"] = profiles_cfg
                toml_writes.append((state_profiles_path, data, ".profiles_"))
            _atomic_commit_batch(
                byte_writes=byte_writes,
                toml_writes=toml_writes,
                commit_guard=None,
            )

            active_name = _resolve_active_profile_name(plugin_id, profiles_cfg)
            affected_active = _profile_affects_active(
                base_dir=state_config_dir,
                files_map=files_map,
                profile_name=profile_name,
                profile_path=profile_path,
                active_name=active_name,
            )
            return {
                "success": True,
                "plugin_id": plugin_id,
                "profile": profile_name,
                "active_profile": active_name,
                "affected_active": affected_active,
                "config": merged,
                "requires_reload": True,
                "message": "Config updated successfully",
            }


def delete_profile_config(
    *,
    plugin_id: str,
    profile_name: str,
    commit_guard: ConfigCommitGuard | None = None,
) -> dict[str, object]:
    _require_toml_read_write()
    profile_name = _validate_profile_name(profile_name)

    lock = _get_plugin_lock(plugin_id)
    config_path = get_plugin_config_path(plugin_id)
    with lock:
        runtime_config_path = ensure_plugin_runtime_config(plugin_id, manifest_path=config_path)
        state_config_dir = runtime_config_path.parent
        with plugin_config_file_lock(runtime_config_path):
            state_profiles_path = state_config_dir / "profiles.toml"
            data, dst_to_src, _, had_profiles_table = _ensure_profiles_seeded_for_write(
                plugin_id=plugin_id,
                manifest_path=config_path,
                state_config_dir=state_config_dir,
                op="delete",
            )

            if not isinstance(data.get("config_profiles"), dict):
                return {
                    "plugin_id": plugin_id,
                    "profile": profile_name,
                    "removed": False,
                    "active_profile": None,
                    "affected_active": False,
                }

            profiles_cfg, files_map = _normalize_profiles_config(data)
            previous_active = _resolve_active_profile_name(plugin_id, profiles_cfg)
            previous_active_entry = (
                lookup_registered_profile_path(files_map, previous_active)
                if previous_active is not None
                else None
            )

            removed = False
            if profile_name in files_map:
                del files_map[profile_name]
                removed = True

            active_cleared = False
            active_obj = profiles_cfg.get("active")
            if isinstance(active_obj, str) and active_obj == profile_name:
                profiles_cfg.pop("active", None)
                active_cleared = True

            if not had_profiles_table and not removed and not active_cleared:
                return {
                    "plugin_id": plugin_id,
                    "profile": profile_name,
                    "removed": False,
                    "active_profile": previous_active,
                    "affected_active": False,
                }

            new_active = _resolve_active_profile_name(plugin_id, profiles_cfg)
            new_active_entry = (
                lookup_registered_profile_path(files_map, new_active)
                if new_active is not None
                else None
            )
            affected_active = bool(
                (removed and previous_active == profile_name)
                or (previous_active != new_active)
                or (previous_active_entry != new_active_entry)
            )

            remaining_dst_paths: set[Path] = set()
            for raw_remaining in files_map.values():
                if not raw_remaining.strip():
                    continue
                resolved_remaining = resolve_profile_path(raw_remaining, state_config_dir, reject_symlinks=True)
                if resolved_remaining is not None:
                    remaining_dst_paths.add(resolved_remaining)

            data["config_profiles"] = profiles_cfg
            byte_writes = _build_copy_byte_writes(dst_to_src, allowed_paths=remaining_dst_paths)
            _atomic_commit_batch(
                byte_writes=byte_writes,
                toml_writes=[(state_profiles_path, data, ".profiles_")],
                commit_guard=commit_guard,
            )

            return {
                "plugin_id": plugin_id,
                "profile": profile_name,
                "removed": removed,
                "active_profile": new_active,
                "affected_active": affected_active,
            }


def set_active_profile(
    *,
    plugin_id: str,
    profile_name: str,
    commit_guard: ConfigCommitGuard | None = None,
) -> dict[str, object]:
    _require_toml_read_write()
    profile_name = _validate_profile_name(profile_name)

    lock = _get_plugin_lock(plugin_id)
    config_path = get_plugin_config_path(plugin_id)
    with lock:
        runtime_config_path = ensure_plugin_runtime_config(plugin_id, manifest_path=config_path)
        state_config_dir = runtime_config_path.parent
        with plugin_config_file_lock(runtime_config_path):
            state_profiles_path = state_config_dir / "profiles.toml"
            data, dst_to_src, _, _ = _ensure_profiles_seeded_for_write(
                plugin_id=plugin_id,
                manifest_path=config_path,
                state_config_dir=state_config_dir,
                op="set active",
            )

            if not isinstance(data.get("config_profiles"), dict):
                raise HTTPException(status_code=404, detail="profiles.toml not found")
            profiles_cfg, files_map = _normalize_profiles_config(data)
            if profile_name not in files_map:
                raise HTTPException(status_code=404, detail="profile not found in config_profiles.files")

            profiles_cfg["active"] = profile_name
            data["config_profiles"] = profiles_cfg
            byte_writes = _build_copy_byte_writes(dst_to_src)
            _atomic_commit_batch(
                byte_writes=byte_writes,
                toml_writes=[(state_profiles_path, data, ".profiles_")],
                commit_guard=commit_guard,
            )

            return get_profiles_state(
                plugin_id=plugin_id,
                config_path=config_path,
                state_config_dir=state_config_dir,
            )


__all__ = [
    "delete_profile_config",
    "migrate_profiles_to_state_dir",
    "set_active_profile",
    "update_profile_config",
    "upsert_profile_config",
]
