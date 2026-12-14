from __future__ import annotations

import asyncio
import json
import re
import uuid
from bisect import bisect_left
from collections.abc import Iterator, Mapping
from pathlib import Path

from plugin.core.state import state
from plugin._types.exceptions import PluginExecutionError
from plugin._types.models import PluginUiSurface, PluginUiWarning
from plugin.logging_config import get_logger
from plugin.settings import PLUGIN_EXECUTION_TIMEOUT
from plugin.core.ui_manifest import (
    default_permissions,
    normalize_warnings,
    resolve_localized_surface_entry_path,
    resolve_surface_entry_path,
    service_surface_url,
    static_surface_url,
)
from plugin.sdk.shared.core.entry_runtime import resolve_entry_timeout
from plugin.core.call_registry import CallLink, Origin, delivery_link
from plugin.core.plugin_layout import resolve_plugin_layout
from plugin.server.domain import IO_RUNTIME_ERRORS
from plugin.server.domain.errors import ServerDomainError
from plugin.sdk.shared.i18n import load_plugin_i18n_from_meta, resolve_i18n_refs
from plugin.utils.long_path import is_symlink_or_junction

logger = get_logger("server.application.plugins.ui_query")
_ALLOWED_PLUGIN_LIST_ACTION_KINDS = {"builtin", "ui", "route", "url"}
_ALLOWED_PLUGIN_LIST_ACTION_OPEN_IN = {"new_tab", "same_tab"}
_ALLOWED_PLUGIN_LIST_ACTION_CONFIRM_MODES = {"dialog", "hold"}
_ALLOWED_PLUGIN_LIST_ACTION_BUILTINS = {
    "open_detail",
    "open_config",
    "open_logs",
    "open_panel",
    "open_guide",
    "start",
    "stop",
    "reload",
    "pack",
    "delete",
}
_HOSTED_TRANSLATIONS_MAX_BYTES = 128 * 1024
_HOSTED_TRANSLATIONS_DEFAULT_SOURCE_LOCALE = "en-US"
_HOSTED_TSX_DEPENDENCIES_MAX_FILES = 512
_HOSTED_TSX_DEPENDENCIES_MAX_BYTES = 4 * 1024 * 1024
_HOSTED_TSX_CODE_EXTENSIONS = (".tsx", ".ts", ".jsx", ".js")
_PLUGIN_NOT_RUNNING_MESSAGE_EN = (
    "The plugin is not running. Start the plugin before using this action."
)


def _resolve_hosted_entry_timeout(plugin_id: str, entry_id: str) -> float | None:
    resolved_timeout: float | None = PLUGIN_EXECUTION_TIMEOUT
    try:
        handlers = state.get_event_handlers_snapshot_cached(timeout=1.0)
        prefix_dot = f"{plugin_id}."
        prefix_colon = f"{plugin_id}:plugin_entry:"
        for event_key, handler in handlers.items():
            if not isinstance(event_key, str):
                continue
            if not (event_key.startswith(prefix_dot) or event_key.startswith(prefix_colon)):
                continue
            meta = getattr(handler, "meta", None)
            if getattr(meta, "event_type", None) != "plugin_entry":
                continue
            if getattr(meta, "id", None) != entry_id:
                continue
            return resolve_entry_timeout(meta, resolved_timeout)
    except (RuntimeError, OSError, ValueError, TypeError, AttributeError, KeyError):
        logger.debug(
            "failed to resolve hosted UI entry timeout: plugin_id={}, entry_id={}",
            plugin_id,
            entry_id,
            exc_info=True,
        )
    return resolved_timeout


def _normalize_mapping(raw: Mapping[object, object], *, context: str) -> dict[str, object]:
    normalized: dict[str, object] = {}
    for key, value in raw.items():
        if not isinstance(key, str):
            raise ServerDomainError(
                code="INVALID_DATA_SHAPE",
                message=f"{context} contains non-string key",
                status_code=500,
                details={"key_type": type(key).__name__},
            )
        normalized[key] = value
    return normalized


def _to_bool(value: object, *, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    return default


def _get_plugin_meta_sync(plugin_id: str) -> dict[str, object] | None:
    with state.acquire_plugins_read_lock():
        plugin_meta_obj = state.plugins.get(plugin_id)
        if not isinstance(plugin_meta_obj, Mapping):
            return None
        return _normalize_mapping(plugin_meta_obj, context=f"plugins[{plugin_id}]")


def _get_static_ui_config_from_meta(plugin_meta: Mapping[str, object]) -> dict[str, object] | None:
    static_ui_obj = plugin_meta.get("static_ui_config")
    if not isinstance(static_ui_obj, Mapping):
        return _infer_static_ui_config_from_meta(plugin_meta)
    return _normalize_mapping(static_ui_obj, context="plugins.static_ui_config")


def _get_plugin_ui_config_from_meta(plugin_meta: Mapping[str, object]) -> dict[str, object] | None:
    plugin_ui_obj = plugin_meta.get("plugin_ui")
    if not isinstance(plugin_ui_obj, Mapping):
        plugin_ui_obj = plugin_meta.get("ui")
    if not isinstance(plugin_ui_obj, Mapping):
        return None
    return _normalize_mapping(plugin_ui_obj, context="plugins.plugin_ui")


def _resolve_plugin_dir_from_meta(plugin_meta: Mapping[str, object] | None) -> Path | None:
    if not isinstance(plugin_meta, Mapping):
        return None
    config_path_obj = plugin_meta.get("config_path")
    if not isinstance(config_path_obj, str) or not config_path_obj.strip():
        return None
    try:
        config_path = Path(config_path_obj)
        resolved_config_path = config_path.resolve(strict=True)
        if not resolved_config_path.is_file():
            return None
        plugin_dir = config_path.parent.resolve(strict=True)
        if not plugin_dir.is_dir():
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return plugin_dir


def _has_contained_index_file(static_dir: Path) -> bool:
    try:
        resolved_static_dir = static_dir.resolve(strict=True)
        resolved_index = (resolved_static_dir / "index.html").resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return False
    return resolved_index.is_file() and resolved_index.is_relative_to(resolved_static_dir)


def _infer_static_ui_config_from_meta(plugin_meta: Mapping[str, object]) -> dict[str, object] | None:
    plugin_dir = _resolve_plugin_dir_from_meta(plugin_meta)
    if plugin_dir is None:
        return None

    config_path_obj = plugin_meta.get("config_path")
    if not isinstance(config_path_obj, str) or not config_path_obj:
        return None

    try:
        config_path = Path(config_path_obj)
        static_dir = config_path.parent / "static"
        resolved_static_dir = static_dir.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None

    if not resolved_static_dir.is_dir() or not resolved_static_dir.is_relative_to(plugin_dir):
        return None
    if not _has_contained_index_file(resolved_static_dir):
        return None

    plugin_id_obj = plugin_meta.get("id") or plugin_meta.get("plugin_id")
    plugin_id = str(plugin_id_obj) if plugin_id_obj is not None else ""
    return {
        "enabled": True,
        "directory": str(static_dir),
        "index_file": "index.html",
        "cache_control": "public, max-age=3600",
        "plugin_id": plugin_id,
        "inferred": True,
    }


def _has_symlink_or_junction_in_chain(target: Path, root: Path) -> bool:
    try:
        rel = target.relative_to(root)
    except ValueError:
        return True
    current = root
    if is_symlink_or_junction(current):
        return True
    for part in rel.parts:
        current = current / part
        if is_symlink_or_junction(current):
            return True
    return False


def _resolve_static_dir(
    static_ui_config: Mapping[str, object],
    plugin_meta: Mapping[str, object] | None = None,
) -> Path | None:
    enabled = _to_bool(static_ui_config.get("enabled"), default=False)
    if not enabled:
        return None

    directory_obj = static_ui_config.get("directory")
    if not isinstance(directory_obj, str) or not directory_obj.strip():
        return None

    plugin_dir = _resolve_plugin_dir_from_meta(plugin_meta)
    if plugin_dir is None:
        return None

    config_path_obj = plugin_meta.get("config_path") if isinstance(plugin_meta, Mapping) else None
    raw_plugin_dir = Path(str(config_path_obj)).parent
    if is_symlink_or_junction(raw_plugin_dir):
        return None

    allowed_roots: list[tuple[Path, Path]] = [(raw_plugin_dir, plugin_dir)]
    plugin_id_obj = (
        (plugin_meta.get("id") or plugin_meta.get("plugin_id"))
        if isinstance(plugin_meta, Mapping)
        else None
    )
    if isinstance(plugin_id_obj, str) and plugin_id_obj.strip():
        try:
            raw_data_dir = resolve_plugin_layout(plugin_id_obj.strip(), plugin_dir).data_dir
        except ValueError:
            raw_data_dir = None
        if raw_data_dir is not None and not is_symlink_or_junction(raw_data_dir):
            try:
                resolved_data_dir = raw_data_dir.resolve(strict=True)
                if resolved_data_dir.is_dir():
                    allowed_roots.append((raw_data_dir, resolved_data_dir))
            except (OSError, RuntimeError, ValueError):
                pass

    raw_static_dir = Path(directory_obj)
    if is_symlink_or_junction(raw_static_dir):
        logger.warning(
            "Rejected symlink/junction static UI directory: directory={}, plugin_dir={}",
            raw_static_dir,
            plugin_dir,
        )
        return None

    try:
        resolved_static_dir = raw_static_dir.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None

    if not resolved_static_dir.is_dir():
        return None
    for raw_root, resolved_root in allowed_roots:
        if not resolved_static_dir.is_relative_to(resolved_root):
            continue
        if _has_symlink_or_junction_in_chain(resolved_static_dir, resolved_root):
            continue
        if raw_static_dir.is_relative_to(raw_root) and _has_symlink_or_junction_in_chain(
            raw_static_dir, raw_root
        ):
            break
        return resolved_static_dir

    logger.warning(
        "Rejected static UI directory outside plugin root: directory={}, plugin_dir={}",
        resolved_static_dir,
        plugin_dir,
    )
    return None


def _list_static_files_sync(static_dir: Path) -> list[str]:
    try:
        resolved_static_dir = static_dir.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return []
    static_files: list[str] = []
    for file_path in resolved_static_dir.rglob("*"):
        try:
            resolved_file = file_path.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        if not resolved_file.is_file() or not resolved_file.is_relative_to(resolved_static_dir):
            continue
        rel_path = file_path.relative_to(resolved_static_dir)
        static_files.append(str(rel_path))
    return static_files


def _has_static_ui_from_meta(plugin_meta: Mapping[str, object]) -> bool:
    static_ui_config = _get_static_ui_config_from_meta(plugin_meta)
    if static_ui_config is None:
        return False
    static_dir = _resolve_static_dir(static_ui_config, plugin_meta)
    return static_dir is not None and _has_contained_index_file(static_dir)


def _service_enabled_from_meta(plugin_meta: Mapping[str, object]) -> bool:
    # Design decision: PluginRegistryService / plugin.core.registry already
    # normalizes [plugin.service] into plugin_meta["service"] (None when omitted).
    # Never fall back to reading plugin.toml synchronously from disk here — doing
    # so would violate the packaged-metadata / non-blocking refresh invariants on
    # every plugin that omits [plugin.service].
    service_obj = plugin_meta.get("service")
    if isinstance(service_obj, Mapping):
        return _to_bool(service_obj.get("enabled"), default=False)
    return False


def _surface_from_mapping(
    raw_surface: object,
    *,
    plugin_id: str,
    plugin_meta: Mapping[str, object],
    kind: str,
    index: int,
    locale: str | None = None,
) -> dict[str, object] | None:
    if not isinstance(raw_surface, Mapping):
        return None
    surface = _normalize_mapping(raw_surface, context=f"plugins.plugin_ui.{kind}[{index}]")
    surface_id_obj = surface.get("id")
    surface_id = surface_id_obj.strip() if isinstance(surface_id_obj, str) and surface_id_obj.strip() else "main"
    mode_obj = surface.get("mode")
    mode = mode_obj.strip().lower() if isinstance(mode_obj, str) and mode_obj.strip() else "static"
    entry_obj = surface.get("entry")
    entry = entry_obj.strip() if isinstance(entry_obj, str) and entry_obj.strip() else ""
    if not entry and mode not in {"auto", "service"}:
        return None
    title_obj = surface.get("title")
    resolved_title: str | None = None
    if isinstance(title_obj, str) and title_obj.strip():
        resolved_title = title_obj.strip()
    elif isinstance(title_obj, Mapping):
        resolved = resolve_i18n_refs(
            title_obj,
            load_plugin_i18n_from_meta(plugin_meta),
            locale=locale or "en",
        )
        if isinstance(resolved, str) and resolved.strip():
            resolved_title = resolved.strip()
    open_in_obj = surface.get("open_in")
    open_in = open_in_obj.strip().lower() if isinstance(open_in_obj, str) and open_in_obj.strip() else "iframe"
    permissions_obj = surface.get("permissions")
    permissions = [item for item in permissions_obj if isinstance(item, str)] if isinstance(permissions_obj, list) else default_permissions(kind)
    available = True
    warnings: list[dict[str, object]] = []
    if mode == "service":
        if kind != "panel":
            return None
        resolved_url = service_surface_url(plugin_id, entry or "/")
        if resolved_url is None:
            available = False
            warnings.append(PluginUiWarning(
                path=f"plugin.ui.{kind}[{index}].entry",
                code="invalid_service_entry",
                message=f"Service surface '{surface_id}' has an invalid entry path '{entry}'.",
            ).model_dump())
        elif not _service_enabled_from_meta(plugin_meta):
            available = False
            warnings.append(PluginUiWarning(
                path="plugin.service.enabled",
                code="service_not_enabled",
                message="Plugin service is not enabled under [plugin.service].",
            ).model_dump())
        normalized = PluginUiSurface(
            id=surface_id,
            kind="docs" if kind == "docs" else kind,  # type: ignore[arg-type]
            mode=mode,  # type: ignore[arg-type]
            title=resolved_title,
            entry=entry or "/",
            url=resolved_url,
            ui_path=resolved_url,
            open_in=open_in,  # type: ignore[arg-type]
            context=surface.get("context") if isinstance(surface.get("context"), str) else None,
            permissions=permissions,
            available=available,
        ).model_dump(exclude_none=True)
        if warnings:
            normalized["_warnings"] = warnings
        return normalized
    if entry and mode in {"static", "hosted-tsx", "markdown"}:
        entry_path = resolve_surface_entry_path(plugin_meta, entry)
        available = entry_path is not None and entry_path.is_file()
        if not available:
            warnings.append(PluginUiWarning(
                path=f"plugin.ui.{kind}[{index}].entry",
                code="entry_not_found",
                message=f"Entry file '{entry}' was not found under the plugin directory.",
            ).model_dump())
    normalized = PluginUiSurface(
        id=surface_id,
        kind="docs" if kind == "docs" else kind,  # type: ignore[arg-type]
        mode=mode,  # type: ignore[arg-type]
        title=resolved_title,
        entry=entry or None,
        url=static_surface_url(plugin_id, mode, entry) if entry else None,
        ui_path=static_surface_url(plugin_id, mode, entry) if entry else None,
        open_in=open_in,  # type: ignore[arg-type]
        context=surface.get("context") if isinstance(surface.get("context"), str) else None,
        permissions=permissions,
        available=available,
    ).model_dump(exclude_none=True)
    if warnings:
        normalized["_warnings"] = warnings
    return normalized


def _build_manifest_surfaces(plugin_id: str, plugin_meta: Mapping[str, object], *, locale: str | None = None) -> list[dict[str, object]]:
    plugin_ui = _get_plugin_ui_config_from_meta(plugin_meta)
    if not plugin_ui or not _to_bool(plugin_ui.get("enabled"), default=True):
        return []

    surfaces: list[dict[str, object]] = []
    for kind in ("panel", "guide", "docs"):
        raw_list = plugin_ui.get(kind)
        if not isinstance(raw_list, list):
            continue
        for index, raw_surface in enumerate(raw_list):
            normalized = _surface_from_mapping(
                raw_surface,
                plugin_id=plugin_id,
                plugin_meta=plugin_meta,
                kind=kind,
                index=index,
                locale=locale,
            )
            if normalized is not None:
                surfaces.append(normalized)
    return surfaces


def _build_static_compat_surface(plugin_id: str, plugin_meta: Mapping[str, object]) -> dict[str, object] | None:
    static_ui_config = _get_static_ui_config_from_meta(plugin_meta)
    if static_ui_config is None:
        return None
    static_dir = _resolve_static_dir(static_ui_config, plugin_meta)
    if static_dir is None or not _has_contained_index_file(static_dir):
        return None
    return PluginUiSurface(
        id="main",
        kind="panel",
        mode="static",
        title=None,
        entry="static/index.html",
        url=f"/plugin/{plugin_id}/ui/",
        ui_path=f"/plugin/{plugin_id}/ui/",
        open_in="iframe",
        permissions=["state:read"],
        available=True,
        legacy_static_compat=True,
    ).model_dump(exclude_none=True)


def _legacy_static_panel_enabled(plugin_meta: Mapping[str, object]) -> bool:
    plugin_ui = _get_plugin_ui_config_from_meta(plugin_meta)
    if not isinstance(plugin_ui, Mapping):
        return True
    return _to_bool(plugin_ui.get("expose_legacy_static_panel"), default=True)


def _static_ui_action_target(plugin_id: str, plugin_meta: Mapping[str, object]) -> str | None:
    static_ui_config = _get_static_ui_config_from_meta(plugin_meta)
    if static_ui_config is not None:
        static_dir = _resolve_static_dir(static_ui_config, plugin_meta)
        if static_dir is not None and _has_contained_index_file(static_dir):
            return f"/plugin/{plugin_id}/ui/"

    static_surface = next(
        (
            surface
            for surface in _build_manifest_surfaces(plugin_id, plugin_meta)
            if surface.get("mode") == "static"
            and surface.get("kind") == "panel"
            and surface.get("available") is not False
            and isinstance(surface.get("ui_path") or surface.get("url"), str)
            and str(surface.get("ui_path") or surface.get("url")).strip()
        ),
        None,
    )
    if static_surface is not None:
        return str(static_surface.get("ui_path") or static_surface.get("url")).strip()

    return None


def _service_ui_action_target(plugin_id: str, plugin_meta: Mapping[str, object]) -> str | None:
    if not _service_enabled_from_meta(plugin_meta):
        return None
    for surface in _build_manifest_surfaces(plugin_id, plugin_meta):
        if surface.get("kind") != "panel" or surface.get("mode") != "service":
            continue
        if surface.get("available") is False:
            continue
        target = surface.get("ui_path") or surface.get("url")
        if isinstance(target, str) and target.strip():
            return target.strip()
    return None


def _build_surfaces_sync(
    plugin_id: str,
    plugin_meta: Mapping[str, object],
    *,
    locale: str | None = None,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    surfaces = _build_manifest_surfaces(plugin_id, plugin_meta, locale=locale)
    warnings = normalize_warnings(plugin_meta.get("plugin_ui", {}).get("warnings") if isinstance(plugin_meta.get("plugin_ui"), Mapping) else None)
    for surface in surfaces:
        surface_warnings = surface.pop("_warnings", None)
        warnings.extend(normalize_warnings(surface_warnings))
    static_surface = (
        _build_static_compat_surface(plugin_id, plugin_meta)
        if _legacy_static_panel_enabled(plugin_meta)
        else None
    )
    # An unavailable or ``auto`` main panel cannot replace static/index.html:
    # the former has no usable entry and the latter has no frontend renderer.
    # Keep the compatibility surface in those cases so legacy UI remains
    # reachable and generated Open Panel actions have a valid target.
    has_renderable_main = any(
        surface.get("kind") == "panel"
        and surface.get("id") == "main"
        and surface.get("mode") != "auto"
        and surface.get("available") is not False
        for surface in surfaces
    )
    if static_surface is not None and not has_renderable_main:
        surfaces.insert(0, static_surface)
    return surfaces, warnings


def _find_surface(surfaces: list[dict[str, object]], *, kind: str, surface_id: str) -> dict[str, object] | None:
    return next(
        (
            surface for surface in surfaces
            if surface.get("kind") == kind and surface.get("id") == surface_id
        ),
        None,
    )


def _surface_context_id(surface: Mapping[str, object]) -> str:
    context_id = surface.get("context")
    if isinstance(context_id, str) and context_id.strip():
        return context_id.strip()
    surface_id = surface.get("id")
    if isinstance(surface_id, str) and surface_id.strip():
        return surface_id.strip()
    return "main"


def _surface_allows_action_call(surface: Mapping[str, object]) -> bool:
    permissions = surface.get("permissions")
    return isinstance(permissions, list) and "action:call" in permissions


def _surface_has_permission(surface: Mapping[str, object], permission: str) -> bool:
    permissions = surface.get("permissions")
    return isinstance(permissions, list) and permission in permissions


def _normalize_translations(raw: object, *, path: Path) -> dict[str, object]:
    if not isinstance(raw, Mapping):
        raise ServerDomainError(
            code="PLUGIN_UI_TRANSLATIONS_INVALID",
            message=f"Hosted UI translations file '{path.name}' must be a JSON object",
            status_code=500,
            details={"path": str(path)},
        )
    source_locale = raw.get("sourceLocale")
    if not isinstance(source_locale, str) or not source_locale.strip():
        source_locale = _HOSTED_TRANSLATIONS_DEFAULT_SOURCE_LOCALE
    translations_obj = raw.get("translations", {})
    if not isinstance(translations_obj, Mapping):
        raise ServerDomainError(
            code="PLUGIN_UI_TRANSLATIONS_INVALID",
            message=f"Hosted UI translations file '{path.name}' must define translations as an object",
            status_code=500,
            details={"path": str(path)},
        )
    translations: dict[str, dict[str, str]] = {}
    for locale, messages_obj in translations_obj.items():
        if not isinstance(locale, str) or not locale.strip() or not isinstance(messages_obj, Mapping):
            raise ServerDomainError(
                code="PLUGIN_UI_TRANSLATIONS_INVALID",
                message=f"Hosted UI translations file '{path.name}' contains invalid locale entries",
                status_code=500,
                details={"path": str(path), "locale": str(locale)},
            )
        messages: dict[str, str] = {}
        for key, value in messages_obj.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ServerDomainError(
                    code="PLUGIN_UI_TRANSLATIONS_INVALID",
                    message=f"Hosted UI translations file '{path.name}' messages must be string-to-string mappings",
                    status_code=500,
                    details={"path": str(path), "locale": locale, "key": str(key)},
                )
            messages[key] = value
        translations[locale] = messages
    return {
        "source_locale": source_locale.strip(),
        "translations": translations,
    }


def _load_surface_translations_sync(entry_path: Path) -> dict[str, object]:
    translations_path = entry_path.with_suffix(".translations.json")
    if not translations_path.is_file():
        return {
            "source_locale": _HOSTED_TRANSLATIONS_DEFAULT_SOURCE_LOCALE,
            "translations": {},
        }
    try:
        if translations_path.stat().st_size > _HOSTED_TRANSLATIONS_MAX_BYTES:
            raise ServerDomainError(
                code="PLUGIN_UI_TRANSLATIONS_TOO_LARGE",
                message=f"Hosted UI translations file '{translations_path.name}' is too large",
                status_code=500,
                details={"path": str(translations_path), "max_bytes": _HOSTED_TRANSLATIONS_MAX_BYTES},
            )
        raw = json.loads(translations_path.read_text(encoding="utf-8"))
    except ServerDomainError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ServerDomainError(
            code="PLUGIN_UI_TRANSLATIONS_READ_FAILED",
            message=f"Failed to read hosted UI translations file '{translations_path.name}'",
            status_code=500,
            details={"path": str(translations_path), "error_type": type(exc).__name__},
        ) from exc
    return _normalize_translations(raw, path=translations_path)


def _plugin_root_from_meta(plugin_meta: Mapping[str, object]) -> Path | None:
    config_path_obj = plugin_meta.get("config_path")
    if not isinstance(config_path_obj, str) or not config_path_obj:
        return None
    try:
        return Path(config_path_obj).parent.resolve()
    except Exception:
        return None


def _hosted_surface_paths(plugin_id: str, plugin_meta: Mapping[str, object]) -> dict[str, str | None]:
    """Read-only directories the hosted surface host may open for this plugin.

    The plugin-manager host uses these to scope ``open-path`` requests; the
    panel never supplies them. ``data_dir`` comes from the same SDK helper as
    the plugin's own ``data_path()``. ``plugin_dir_unresolved`` is the same
    directory before symlink resolution (e.g. a symlinked dev install, where
    the plugin's ``__file__`` paths are unresolved); None when identical.
    Does blocking file-system work: call it off the event loop.
    """
    plugin_root = _plugin_root_from_meta(plugin_meta)
    plugin_root_unresolved: str | None = None
    config_path_obj = plugin_meta.get("config_path")
    if plugin_root is not None and isinstance(config_path_obj, str) and config_path_obj:
        try:
            unresolved = Path(config_path_obj).parent.absolute()
            # ``absolute()`` keeps ``..``; the frontend folds it lexically,
            # which differs from the OS once a symlink precedes it. Skip.
            if ".." not in unresolved.parts and unresolved != plugin_root:
                plugin_root_unresolved = str(unresolved)
        except Exception:
            plugin_root_unresolved = None
    data_dir: str | None
    try:
        from types import SimpleNamespace

        from plugin.sdk.shared.core.base_runtime import resolve_plugin_data_dir

        data_dir = str(resolve_plugin_data_dir(SimpleNamespace(plugin_id=plugin_id)))
    except Exception:
        data_dir = None
    return {
        "plugin_dir": str(plugin_root) if plugin_root is not None else None,
        "plugin_dir_unresolved": plugin_root_unresolved,
        "data_dir": data_dir,
    }


def _resolve_hosted_tsx_relative_dependency(root: Path, from_path: Path, specifier: str) -> Path | None:
    clean_specifier = specifier.split("?", 1)[0].split("#", 1)[0]
    try:
        base_path = (from_path.parent / clean_specifier).resolve()
        candidates = [
            base_path,
            *(Path(f"{base_path}{ext}") for ext in _HOSTED_TSX_CODE_EXTENSIONS),
            *(base_path / f"index{ext}" for ext in _HOSTED_TSX_CODE_EXTENSIONS),
        ]
    except (OSError, ValueError):
        return None

    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError):
            continue
        if resolved.suffix.lower() in _HOSTED_TSX_CODE_EXTENSIONS and resolved.is_file():
            return resolved
    return None


# Over-approximate collector for the relative modules a hosted TSX file may
# import. It deliberately does not parse JS/TSX: a quoted `./` / `../` string
# right after `from` or `import` (whitespace and comments allowed in between) is
# collected, even inside comments or strings. Sending an
# extra file is harmless because the frontend links only the modules its
# Sucrase-based analysis (hostedTsxModule.mjs) finds really imported; it is also
# the side that reports missing files, cycles and unsupported syntax, with
# file:line:column. What stays here are the safety limits: candidates must
# resolve inside the plugin root (`_resolve_hosted_tsx_relative_dependency`),
# and the dependency payload is capped at `_HOSTED_TSX_DEPENDENCIES_MAX_BYTES`
# (memory) and, as a loose backstop, `_HOSTED_TSX_DEPENDENCIES_MAX_FILES` (number
# of reads: empty files cost no bytes).
# Unusual spellings outside this shape (see the support boundary in
# `.agent/skills/plugin-host-pitfalls/references/hosted-ui-host-side.md`) are
# not collected; the frontend then reports them as missing.
#
# Cost stays linear on plugin-controlled input, and every keyword is judged on
# its own (a fake `from /*` inside a string cannot hide later real imports):
# - comment ends are found by binary search over the `*/` and newline positions
#   collected once per file, never by rescanning the comment;
# - the whitespace run right after a keyword is disjoint from every other
#   keyword's run, and the separators that follow a comment are skipped once per
#   landing position (memoized), however many keywords jump to it;
# - the quoted string after a keyword is matched by a bounded regex that stops
#   at any quote or line break, so the read spans of different keywords are
#   disjoint as well.
_HOSTED_SPECIFIER_KEYWORD_RE = re.compile(r"\b(?:from|import)\b")
_HOSTED_SPECIFIER_WHITESPACE_RE = re.compile(r"\s*")
_HOSTED_SPECIFIER_MAX_LENGTH = 1024
_HOSTED_QUOTED_SPECIFIER_RE = re.compile(
    r"""(['"])([^'"\r\n]{0,%d})(['"])""" % _HOSTED_SPECIFIER_MAX_LENGTH
)


def _hosted_all_positions(source: str, needle: str) -> list[int]:
    positions: list[int] = []
    index = source.find(needle)
    while index >= 0:
        positions.append(index)
        index = source.find(needle, index + len(needle))
    return positions


def _hosted_relative_specifier_candidates(source: str) -> list[str]:
    """Relative specifiers a hosted module may import, in first-seen order (a superset)."""
    length = len(source)
    block_closes = _hosted_all_positions(source, "*/")
    line_ends = _hosted_all_positions(source, "\n")
    landing_results: dict[int, int] = {}

    def skip_separators(index: int) -> int:
        """Skip whitespace and `/* */` / `//` comments starting at `index`."""
        landings: list[int] = []
        while True:
            index = _HOSTED_SPECIFIER_WHITESPACE_RE.match(source, index).end()
            if source.startswith("/*", index):
                position = bisect_left(block_closes, index + 2)
                index = block_closes[position] + 2 if position < len(block_closes) else length
            elif source.startswith("//", index):
                position = bisect_left(line_ends, index + 2)
                index = line_ends[position] + 1 if position < len(line_ends) else length
            else:
                break
            if index in landing_results:
                index = landing_results[index]
                break
            landings.append(index)
        for landing in landings:
            landing_results[landing] = index
        return index

    candidates: list[str] = []
    seen: set[str] = set()
    for match in _HOSTED_SPECIFIER_KEYWORD_RE.finditer(source):
        quoted = _HOSTED_QUOTED_SPECIFIER_RE.match(source, skip_separators(match.end()))
        if quoted is None or quoted.group(1) != quoted.group(3):
            continue
        specifier = quoted.group(2)
        if not specifier.startswith(("./", "../")):
            continue
        if specifier not in seen:
            seen.add(specifier)
            candidates.append(specifier)
    return candidates


def _hosted_source_path_sync(plugin_meta: Mapping[str, object], entry_path: Path) -> str | None:
    """POSIX path of the served entry file relative to the plugin root, if inside it."""
    root = _plugin_root_from_meta(plugin_meta)
    if root is None:
        return None
    try:
        return entry_path.resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        return None


def _load_hosted_tsx_dependencies_sync(
    plugin_meta: Mapping[str, object],
    entry_path: Path,
) -> list[dict[str, str]]:
    """Read every plugin file the entry may import, transitively (a superset).

    Unresolvable specifiers and unreadable candidate files (I/O or UTF-8 errors)
    are skipped, and an import back to an already collected file (including the
    entry itself) simply stops there: the frontend reports missing dependencies
    and real cycles with their location. Only the safety limits raise here:
    files outside the plugin root are never read, and the dependency payload is
    capped by total bytes, with a loose file-count backstop.
    """
    root = _plugin_root_from_meta(plugin_meta)
    if root is None:
        return []
    try:
        entry_path = entry_path.resolve()
        entry_path.relative_to(root)
    except (OSError, ValueError):
        return []

    dependencies: list[dict[str, str]] = []
    # The entry is served separately as `source`; never list it as a dependency.
    seen: set[Path] = {entry_path}
    total_bytes = 0

    def hosted_path(path: Path) -> str:
        return path.relative_to(root).as_posix()

    def read_source(path: Path, *, is_entry: bool) -> str | None:
        nonlocal total_bytes
        try:
            size = path.stat().st_size
            # The budget bounds the returned *dependency* payload. The entry's own
            # source is returned separately by the endpoint, so it must not count.
            if not is_entry and total_bytes + size > _HOSTED_TSX_DEPENDENCIES_MAX_BYTES:
                raise ServerDomainError(
                    code="PLUGIN_UI_DEPENDENCIES_TOO_LARGE",
                    message="Hosted UI dependencies are too large",
                    status_code=500,
                    details={"max_bytes": _HOSTED_TSX_DEPENDENCIES_MAX_BYTES},
                )
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            if not is_entry:
                # A candidate may only be mentioned in a comment; if the panel
                # really imports it, the frontend reports it as missing.
                return None
            raise ServerDomainError(
                code="PLUGIN_UI_DEPENDENCY_READ_FAILED",
                message=f"Failed to read hosted UI dependency '{path.name}'",
                status_code=500,
                details={"path": str(path), "error_type": type(exc).__name__},
            ) from exc
        if not is_entry:
            total_bytes += size
        return text

    # Iterative DFS: a chain of up to the file limit of small files would
    # otherwise exhaust the Python stack. Dependencies are listed in post-order
    # (a file after the files it imports). Each stack frame is
    # (path, remaining candidate specifiers, source or None for the entry).
    entry_source = read_source(entry_path, is_entry=True) or ""
    stack: list[tuple[Path, Iterator[str], str | None]] = [
        (entry_path, iter(_hosted_relative_specifier_candidates(entry_source)), None),
    ]
    while stack:
        path, pending, own_source = stack[-1]
        for specifier in pending:
            dependency_path = _resolve_hosted_tsx_relative_dependency(root, path, specifier)
            if dependency_path is None or dependency_path in seen:
                continue
            # Every candidate file read counts, including skipped unreadable ones:
            # the byte budget alone does not bound reads of empty files.
            if len(seen) - 1 >= _HOSTED_TSX_DEPENDENCIES_MAX_FILES:
                raise ServerDomainError(
                    code="PLUGIN_UI_DEPENDENCIES_TOO_MANY",
                    message="Hosted UI declares too many dependencies",
                    status_code=500,
                    details={"max_files": _HOSTED_TSX_DEPENDENCIES_MAX_FILES},
                )
            seen.add(dependency_path)
            dependency_source = read_source(dependency_path, is_entry=False)
            if dependency_source is None:
                continue
            stack.append((
                dependency_path,
                iter(_hosted_relative_specifier_candidates(dependency_source)),
                dependency_source,
            ))
            break
        else:
            stack.pop()
            if own_source is not None:
                dependencies.append({"path": hosted_path(path), "source": own_source})
    return dependencies


def _entry_ids_from_meta(plugin_meta: Mapping[str, object]) -> set[str]:
    entries_obj = plugin_meta.get("entries")
    if not isinstance(entries_obj, list):
        entries_obj = plugin_meta.get("entries_preview")
    return {
        str(item.get("id"))
        for item in entries_obj
        if isinstance(item, Mapping) and item.get("id")
    } if isinstance(entries_obj, list) else set()


def _resolve_authorized_action_entry_id(
    action_id: str,
    *,
    actions: list[object],
    entry_ids: set[str],
) -> str | None:
    for raw_action in actions:
        if not isinstance(raw_action, Mapping):
            continue
        exposed_id_obj = raw_action.get("id")
        entry_id_obj = raw_action.get("entry_id")
        exposed_id = str(exposed_id_obj) if exposed_id_obj else ""
        entry_id = str(entry_id_obj) if entry_id_obj else ""
        if action_id not in {exposed_id, entry_id}:
            continue
        if entry_id and entry_id in entry_ids:
            return entry_id
        if exposed_id and exposed_id in entry_ids:
            return exposed_id
    return None


def _add_surface_route_actions(
    actions: list[dict[str, object]],
    seen_ids: set[str],
    *,
    plugin_id: str,
    plugin_meta: Mapping[str, object],
) -> None:
    surfaces, _warnings = _build_surfaces_sync(plugin_id, plugin_meta)
    # ``auto`` is accepted as a manifest placeholder, but the frontend has no
    # renderer for it yet. Do not expose an Open Panel action that would only
    # route the user back to Basic Info.
    has_panel = any(
        surface.get("kind") == "panel"
        and surface.get("mode") != "auto"
        and surface.get("available") is not False
        for surface in surfaces
    )
    has_guide = any(surface.get("kind") in {"guide", "docs"} and surface.get("available") is not False for surface in surfaces)
    safe_id = plugin_id.replace("/", "%2F")
    if has_panel and "open_panel" not in seen_ids:
        actions.append({
            "id": "open_panel",
            "kind": "route",
            "target": f"/plugins/{safe_id}?tab=panel",
        })
        seen_ids.add("open_panel")
    if has_guide and "open_guide" not in seen_ids:
        actions.append({
            "id": "open_guide",
            "kind": "route",
            "target": f"/plugins/{safe_id}?tab=guide",
        })
        seen_ids.add("open_guide")


def _normalize_plugin_list_action(
    raw_action: object,
    *,
    plugin_id: str,
    context: str,
) -> dict[str, object] | None:
    if not isinstance(raw_action, Mapping):
        return None

    action = _normalize_mapping(raw_action, context=context)
    action_id_obj = action.get("id")
    if isinstance(action_id_obj, str) and action_id_obj.strip():
        action_id = action_id_obj.strip()
    else:
        return None

    kind_obj = action.get("kind")
    kind = str(kind_obj).strip().lower() if isinstance(kind_obj, str) and kind_obj.strip() else "builtin"
    if kind not in _ALLOWED_PLUGIN_LIST_ACTION_KINDS:
        return None
    if kind == "builtin" and action_id not in _ALLOWED_PLUGIN_LIST_ACTION_BUILTINS:
        return None

    normalized: dict[str, object] = {
        "id": action_id,
        "kind": kind,
    }

    label_obj = action.get("label")
    if isinstance(label_obj, str) and label_obj.strip():
        normalized["label"] = label_obj.strip()
    elif isinstance(label_obj, Mapping):
        normalized["label"] = dict(label_obj)

    target_obj = action.get("target")
    if isinstance(target_obj, str) and target_obj.strip():
        normalized["target"] = target_obj.strip().replace("{plugin_id}", plugin_id)

    icon_obj = action.get("icon")
    if isinstance(icon_obj, str) and icon_obj.strip():
        normalized["icon"] = icon_obj.strip()

    confirm_message_obj = action.get("confirm_message")
    if isinstance(confirm_message_obj, str) and confirm_message_obj.strip():
        normalized["confirm_message"] = confirm_message_obj.strip()
    elif isinstance(confirm_message_obj, Mapping):
        normalized["confirm_message"] = dict(confirm_message_obj)

    confirm_mode_obj = action.get("confirm_mode")
    if isinstance(confirm_mode_obj, str) and confirm_mode_obj in _ALLOWED_PLUGIN_LIST_ACTION_CONFIRM_MODES:
        normalized["confirm_mode"] = confirm_mode_obj

    if isinstance(action.get("danger"), bool):
        normalized["danger"] = action["danger"]
    if isinstance(action.get("disabled"), bool):
        normalized["disabled"] = action["disabled"]
    if isinstance(action.get("requires_running"), bool):
        normalized["requires_running"] = action["requires_running"]

    open_in_obj = action.get("open_in")
    if isinstance(open_in_obj, str) and open_in_obj in _ALLOWED_PLUGIN_LIST_ACTION_OPEN_IN:
        normalized["open_in"] = open_in_obj

    return normalized


def _build_plugin_list_actions_from_meta(
    plugin_id: str,
    plugin_meta: Mapping[str, object],
) -> list[dict[str, object]]:
    actions: list[dict[str, object]] = []
    seen_ids: set[str] = set()

    raw_actions = plugin_meta.get("list_actions")
    if isinstance(raw_actions, list):
        for index, raw_action in enumerate(raw_actions):
            normalized = _normalize_plugin_list_action(
                raw_action,
                plugin_id=plugin_id,
                context=f"plugins[{plugin_id}].list_actions[{index}]",
            )
            if normalized is None:
                continue
            action_id = str(normalized["id"])
            if action_id in seen_ids:
                continue
            actions.append(normalized)
            seen_ids.add(action_id)

    if "open_ui" not in seen_ids:
        target = _static_ui_action_target(plugin_id, plugin_meta)
        if target is not None:
            actions.append({
                "id": "open_ui",
                "kind": "ui",
                "target": target,
                "open_in": "new_tab",
            })
            seen_ids.add("open_ui")
        else:
            service_target = _service_ui_action_target(plugin_id, plugin_meta)
            if service_target is not None:
                actions.append({
                    "id": "open_ui",
                    "kind": "ui",
                    "target": service_target,
                    "open_in": "new_tab",
                    "requires_running": True,
                })
                seen_ids.add("open_ui")

    _add_surface_route_actions(actions, seen_ids, plugin_id=plugin_id, plugin_meta=plugin_meta)

    return actions


class PluginUiQueryService:
    async def get_surfaces(self, plugin_id: str, *, locale: str | None = None) -> dict[str, object]:
        try:
            plugin_meta = await asyncio.to_thread(_get_plugin_meta_sync, plugin_id)
            if plugin_meta is None:
                raise ServerDomainError(
                    code="PLUGIN_NOT_FOUND",
                    message=f"Plugin '{plugin_id}' not found",
                    status_code=404,
                    details={"plugin_id": plugin_id},
                )

            surfaces, warnings = await asyncio.to_thread(
                _build_surfaces_sync, plugin_id, plugin_meta, locale=locale
            )

            return {
                "plugin_id": plugin_id,
                "surfaces": surfaces,
                "warnings": warnings,
            }
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "get_surfaces failed: plugin_id={}, err_type={}, err={}",
                plugin_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="PLUGIN_UI_QUERY_FAILED",
                message="Failed to query plugin UI surfaces",
                status_code=500,
                details={"plugin_id": plugin_id, "error_type": type(exc).__name__},
            ) from exc

    async def get_surface_source(
        self,
        plugin_id: str,
        *,
        kind: str,
        surface_id: str,
        locale: str | None = None,
    ) -> dict[str, object]:
        try:
            plugin_meta = await asyncio.to_thread(_get_plugin_meta_sync, plugin_id)
            if plugin_meta is None:
                raise ServerDomainError(
                    code="PLUGIN_NOT_FOUND",
                    message=f"Plugin '{plugin_id}' not found",
                    status_code=404,
                    details={"plugin_id": plugin_id},
                )

            surfaces, warnings = await asyncio.to_thread(
                _build_surfaces_sync, plugin_id, plugin_meta, locale=locale
            )
            surface = next(
                (
                    item for item in surfaces
                    if item.get("kind") == kind and item.get("id") == surface_id
                ),
                None,
            )
            if surface is None:
                raise ServerDomainError(
                    code="PLUGIN_UI_SURFACE_NOT_FOUND",
                    message=f"UI surface '{kind}:{surface_id}' not found",
                    status_code=404,
                    details={"plugin_id": plugin_id, "kind": kind, "surface_id": surface_id},
                )

            mode = str(surface.get("mode") or "")
            if mode not in {"hosted-tsx", "markdown"}:
                raise ServerDomainError(
                    code="PLUGIN_UI_SURFACE_SOURCE_UNAVAILABLE",
                    message=f"UI surface '{kind}:{surface_id}' does not expose source",
                    status_code=400,
                    details={"plugin_id": plugin_id, "kind": kind, "surface_id": surface_id, "mode": mode},
                )

            entry_obj = surface.get("entry")
            if not isinstance(entry_obj, str) or not entry_obj:
                raise ServerDomainError(
                    code="PLUGIN_UI_SURFACE_ENTRY_MISSING",
                    message=f"UI surface '{kind}:{surface_id}' has no entry",
                    status_code=400,
                    details={"plugin_id": plugin_id, "kind": kind, "surface_id": surface_id},
                )

            # Pick the locale-suffixed sibling (e.g. quickstart.zh-TW.md) when
            # available; fall back to the unsuffixed default for back-compat
            # with surfaces authored before this i18n rollout.
            entry_path, hit_locale = resolve_localized_surface_entry_path(
                plugin_meta,
                entry_obj,
                locale,
            )
            if entry_path is None or not entry_path.is_file():
                raise ServerDomainError(
                    code="PLUGIN_UI_SURFACE_ENTRY_NOT_FOUND",
                    message=f"UI surface entry '{entry_obj}' was not found",
                    status_code=404,
                    details={"plugin_id": plugin_id, "entry": entry_obj},
                )

            source = await asyncio.to_thread(entry_path.read_text, encoding="utf-8")
            translations_payload = await asyncio.to_thread(_load_surface_translations_sync, entry_path)
            dependencies = (
                await asyncio.to_thread(_load_hosted_tsx_dependencies_sync, plugin_meta, entry_path)
                if mode == "hosted-tsx"
                else []
            )
            source_path = await asyncio.to_thread(_hosted_source_path_sync, plugin_meta, entry_path)
            return {
                "plugin_id": plugin_id,
                "kind": kind,
                "surface_id": surface_id,
                "mode": mode,
                "entry": entry_obj,
                # The file actually served (e.g. `ui/panel.zh-TW.tsx` for a localized
                # entry), relative to the plugin root like `dependencies[].path`.
                # The frontend uses it as the entry module name so a localized entry
                # importing its unsuffixed sibling (`./panel`) is not a cycle.
                "source_path": source_path or entry_obj,
                "source": source,
                "source_locale": hit_locale or translations_payload["source_locale"],
                "translations": translations_payload["translations"],
                "dependencies": dependencies,
                "warnings": warnings,
            }
        except ServerDomainError:
            raise
        except (OSError, UnicodeError) as exc:
            logger.error(
                "get_surface_source failed: plugin_id={}, kind={}, surface_id={}, err_type={}, err={}",
                plugin_id,
                kind,
                surface_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="PLUGIN_UI_SOURCE_READ_FAILED",
                message="Failed to read plugin UI source",
                status_code=500,
                details={"plugin_id": plugin_id, "kind": kind, "surface_id": surface_id, "error_type": type(exc).__name__},
            ) from exc

    async def get_surface_context(self, plugin_id: str, *, kind: str, surface_id: str, locale: str | None = None) -> dict[str, object]:
        try:
            plugin_meta = await asyncio.to_thread(_get_plugin_meta_sync, plugin_id)
            if plugin_meta is None:
                raise ServerDomainError(
                    code="PLUGIN_NOT_FOUND",
                    message=f"Plugin '{plugin_id}' not found",
                    status_code=404,
                    details={"plugin_id": plugin_id},
                )

            surfaces, warnings = await asyncio.to_thread(
                _build_surfaces_sync, plugin_id, plugin_meta, locale=locale
            )
            surface = next(
                (
                    item for item in surfaces
                    if item.get("kind") == kind and item.get("id") == surface_id
                ),
                None,
            )
            if surface is None:
                raise ServerDomainError(
                    code="PLUGIN_UI_SURFACE_NOT_FOUND",
                    message=f"UI surface '{kind}:{surface_id}' not found",
                    status_code=404,
                    details={"plugin_id": plugin_id, "kind": kind, "surface_id": surface_id},
                )

            entries_obj = plugin_meta.get("entries")
            if not isinstance(entries_obj, list):
                entries_obj = plugin_meta.get("entries_preview")
            entries = [dict(item) for item in entries_obj if isinstance(item, Mapping)] if isinstance(entries_obj, list) else []

            action_allowed = _surface_has_permission(surface, "action:call")
            state_allowed = _surface_has_permission(surface, "state:read")
            config_allowed = _surface_has_permission(surface, "config:read")
            actions_obj = plugin_meta.get("list_actions")
            actions = [dict(item) for item in actions_obj if isinstance(item, Mapping)] if action_allowed and isinstance(actions_obj, list) else []

            config_snapshot: dict[str, object] = {
                "schema": {"type": "object", "additionalProperties": True},
                "value": {},
                "readonly": True,
            }
            if config_allowed:
                try:
                    from plugin.server.application.config import ConfigQueryService

                    config_payload = await ConfigQueryService().get_plugin_config(plugin_id=plugin_id)
                    config_value = config_payload.get("config")
                    config_snapshot["value"] = dict(config_value) if isinstance(config_value, Mapping) else {}
                    if isinstance(config_payload.get("last_modified"), str):
                        config_snapshot["last_modified"] = config_payload["last_modified"]
                    if isinstance(config_payload.get("profiles_state"), Mapping):
                        config_snapshot["profiles_state"] = dict(config_payload["profiles_state"])  # type: ignore[arg-type]
                except Exception as exc:
                    warnings.append(PluginUiWarning(
                        path=f"plugin.ui.{kind}.{surface_id}.config",
                        code="config_read_failed",
                        message=f"Failed to load plugin config snapshot: {exc}",
                    ).model_dump())

            state_payload: object = {}
            state_schema: object = None
            context_id = surface.get("context")
            if not isinstance(context_id, str) or not context_id.strip():
                context_id = str(surface.get("id") or "main")
            with state.acquire_plugin_hosts_read_lock():
                host = state.plugin_hosts.get(plugin_id)
            if host is not None and hasattr(host, "is_alive") and host.is_alive() and hasattr(host, "get_ui_context"):
                try:
                    ui_context_result = await host.get_ui_context(str(context_id))
                    if isinstance(ui_context_result, Mapping):
                        if state_allowed:
                            state_payload = ui_context_result.get("state", {})
                            state_schema = ui_context_result.get("state_schema")
                        context_actions = ui_context_result.get("actions")
                        if action_allowed and isinstance(context_actions, list):
                            actions = [
                                dict(item)
                                for item in context_actions
                                if isinstance(item, Mapping)
                            ]
                        # A missing, failing, or timed-out provider no longer fails the entire query (which would also lose
                        # actions), but diagnostic information must still be reported as warnings.
                        context_error = ui_context_result.get("context_error")
                        if context_error:
                            warnings.append(PluginUiWarning(
                                path=f"plugin.ui.{kind}.{surface_id}.context",
                                code="ui_context_failed",
                                message=f"Failed to load UI context '{context_id}': {context_error}",
                            ).model_dump())
                except Exception as exc:
                    warnings.append(PluginUiWarning(
                        path=f"plugin.ui.{kind}.{surface_id}.context",
                        code="ui_context_failed",
                        message=f"Failed to load UI context '{context_id}': {exc}",
                    ).model_dump())

            plugin_i18n = load_plugin_i18n_from_meta(plugin_meta)
            surface_paths = await asyncio.to_thread(_hosted_surface_paths, plugin_id, plugin_meta)
            resolved_locale = locale or "en"
            resolved_context = {
                "plugin_id": plugin_id,
                "kind": kind,
                "surface_id": surface_id,
                "plugin": dict(plugin_meta),
                "surface": surface,
                "state": state_payload,
                "state_schema": state_schema,
                "actions": actions,
                "entries": entries,
                "config": config_snapshot,
                "paths": surface_paths,
                "warnings": warnings,
                "i18n": {
                    "locale": resolved_locale,
                    "messages": plugin_i18n.messages,
                    "default_locale": plugin_i18n.default_locale,
                },
            }
            return resolve_i18n_refs(resolved_context, plugin_i18n, locale=resolved_locale)  # type: ignore[return-value]
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "get_surface_context failed: plugin_id={}, kind={}, surface_id={}, err_type={}, err={}",
                plugin_id,
                kind,
                surface_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="PLUGIN_UI_CONTEXT_QUERY_FAILED",
                message="Failed to query plugin UI context",
                status_code=500,
                details={"plugin_id": plugin_id, "kind": kind, "surface_id": surface_id, "error_type": type(exc).__name__},
            ) from exc

    async def call_surface_action(
        self,
        plugin_id: str,
        *,
        action_id: str,
        args: Mapping[str, object] | None,
        kind: str = "panel",
        surface_id: str = "main",
        locale: str | None = None,
        _card_context: dict[str, object] | None = None,
    ) -> dict[str, object]:
        try:
            plugin_meta = await asyncio.to_thread(_get_plugin_meta_sync, plugin_id)
            if plugin_meta is None:
                raise ServerDomainError(
                    code="PLUGIN_NOT_FOUND",
                    message=f"Plugin '{plugin_id}' not found",
                    status_code=404,
                    details={"plugin_id": plugin_id},
                )

            if _card_context is not None:
                surface = {"id": "__chat_card__", "context": "__chat_card__"}
            else:
                surfaces, _warnings = await asyncio.to_thread(
                    _build_surfaces_sync, plugin_id, plugin_meta
                )
                surface = _find_surface(surfaces, kind=kind, surface_id=surface_id)
                if surface is None:
                    logger.warning(
                        "Hosted UI action rejected: plugin_id={}, surface={}:{}, action_id={}, reason=surface_not_found",
                        plugin_id, kind, surface_id, action_id,
                    )
                    raise ServerDomainError(
                        code="PLUGIN_UI_SURFACE_NOT_FOUND",
                        message=f"UI surface '{kind}:{surface_id}' not found",
                        status_code=404,
                        details={"plugin_id": plugin_id, "kind": kind, "surface_id": surface_id},
                    )
                if not _surface_allows_action_call(surface):
                    logger.warning(
                        "Hosted UI action rejected: plugin_id={}, surface={}:{}, action_id={}, reason=missing_action_permission",
                        plugin_id, kind, surface_id, action_id,
                    )
                    raise ServerDomainError(
                        code="PLUGIN_UI_ACTION_FORBIDDEN",
                        message=f"UI surface '{kind}:{surface_id}' is not allowed to call plugin actions",
                        status_code=403,
                        details={"plugin_id": plugin_id, "kind": kind, "surface_id": surface_id, "action_id": action_id},
                    )

            entry_ids = _entry_ids_from_meta(plugin_meta)
            if not entry_ids:
                logger.warning(
                    "Hosted UI action rejected: plugin_id={}, surface={}:{}, action_id={}, reason=no_plugin_entries",
                    plugin_id, kind, surface_id, action_id,
                )
                raise ServerDomainError(
                    code="PLUGIN_UI_ACTION_NOT_FOUND",
                    message=f"UI action '{action_id}' is not a plugin entry",
                    status_code=404,
                    details={"plugin_id": plugin_id, "action_id": action_id},
                )
            with state.acquire_plugin_hosts_read_lock():
                host = state.plugin_hosts.get(plugin_id)
            if host is None or not hasattr(host, "is_alive") or not host.is_alive() or not hasattr(host, "trigger"):
                logger.debug(
                    "Hosted UI action rejected: plugin_id={}, surface={}:{}, action_id={}, reason=plugin_not_running",
                    plugin_id, kind, surface_id, action_id,
                )
                raise ServerDomainError(
                    code="PLUGIN_NOT_RUNNING",
                    message=_PLUGIN_NOT_RUNNING_MESSAGE_EN,
                    status_code=409,
                    details={"plugin_id": plugin_id, "message_key": "plugins.hostedUi.pluginNotRunning"},
                    log_level="debug",
                )

            actions: list[object] = []
            if hasattr(host, "get_ui_context"):
                try:
                    ui_context_result = await host.get_ui_context(_surface_context_id(surface))
                    if isinstance(ui_context_result, Mapping) and isinstance(ui_context_result.get("actions"), list):
                        actions = list(ui_context_result["actions"])
                except Exception as exc:
                    logger.warning(
                        "Hosted UI action context failed: plugin_id={}, surface={}:{}, action_id={}, err_type={}, err={}",
                        plugin_id, kind, surface_id, action_id, type(exc).__name__, str(exc),
                    )
                    raise ServerDomainError(
                        code="PLUGIN_UI_CONTEXT_QUERY_FAILED",
                        message="Failed to query plugin UI action context",
                        status_code=500,
                        details={
                            "plugin_id": plugin_id,
                            "kind": kind,
                            "surface_id": surface_id,
                            "action_id": action_id,
                            "error_type": type(exc).__name__,
                        },
                    ) from exc

            resolved_action_id = _resolve_authorized_action_entry_id(
                action_id,
                actions=actions,
                entry_ids=entry_ids,
            )
            if resolved_action_id is None:
                logger.warning(
                    "Hosted UI action rejected: plugin_id={}, surface={}:{}, action_id={}, reason=action_not_exposed",
                    plugin_id, kind, surface_id, action_id,
                )
                raise ServerDomainError(
                    code="PLUGIN_UI_ACTION_FORBIDDEN",
                    message=f"UI action '{action_id}' is not exposed by surface '{kind}:{surface_id}'",
                    status_code=403,
                    details={"plugin_id": plugin_id, "kind": kind, "surface_id": surface_id, "action_id": action_id},
                )

            try:
                entry_timeout = await asyncio.to_thread(
                    _resolve_hosted_entry_timeout,
                    plugin_id,
                    resolved_action_id,
                )
                trigger_args = dict(args or {})
                raw_context = trigger_args.get("_ctx")
                trigger_context = (
                    dict(raw_context) if isinstance(raw_context, Mapping) else {}
                )
                hosted_run_id = uuid.uuid4().hex
                if _card_context is not None:
                    trigger_context = dict(_card_context)
                    trigger_context["channel"] = "chat_card"
                else:
                    trigger_context["channel"] = "ui"
                trigger_context["run_id"] = hosted_run_id
                trigger_args["_ctx"] = trigger_context
                try:
                    with delivery_link(CallLink(Origin.of("ui_action", hosted_run_id))):
                        result = await host.trigger(
                            resolved_action_id,
                            trigger_args,
                            timeout=entry_timeout,
                        )
                except asyncio.CancelledError:
                    cancel_run = getattr(host, "cancel_run", None)
                    if callable(cancel_run):
                        try:
                            await cancel_run(hosted_run_id)
                        except Exception as cancel_error:
                            logger.warning(
                                "Hosted UI action cancellation propagation failed: "
                                "plugin_id={}, action_id={}, err_type={}, err={}",
                                plugin_id,
                                resolved_action_id,
                                type(cancel_error).__name__,
                                str(cancel_error),
                            )
                    raise
            except PluginExecutionError as exc:
                message = exc.error if isinstance(exc.error, str) and exc.error else str(exc)
                logger.warning(
                    "Hosted UI action failed in plugin entry: plugin_id={}, surface={}:{}, action_id={}, entry_id={}, err={}",
                    plugin_id,
                    kind,
                    surface_id,
                    action_id,
                    resolved_action_id,
                    message,
                )
                raise ServerDomainError(
                    code="PLUGIN_UI_ACTION_FAILED",
                    message=message,
                    status_code=500,
                    details={
                        "plugin_id": plugin_id,
                        "kind": kind,
                        "surface_id": surface_id,
                        "action_id": action_id,
                        "entry_id": resolved_action_id,
                        "error_type": type(exc).__name__,
                    },
                ) from exc
            return {
                "plugin_id": plugin_id,
                "action_id": resolved_action_id,
                "result": result,
            }
        except ServerDomainError:
            raise
        except Exception as exc:
            logger.error(
                "call_surface_action failed: plugin_id={}, surface={}:{}, action_id={}, err_type={}, err={}",
                plugin_id,
                kind,
                surface_id,
                action_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="PLUGIN_UI_ACTION_FAILED",
                message="Failed to execute plugin UI action",
                status_code=500,
                details={"plugin_id": plugin_id, "action_id": action_id, "error_type": type(exc).__name__},
            ) from exc

    async def get_plugin_meta(self, plugin_id: str) -> dict[str, object] | None:
        """Return raw plugin metadata snapshot, or None if not registered.

        Used by ui-api routes that need the plugin directory (config_path) but
        don't require the plugin to have called register_static_ui().
        """
        try:
            return await asyncio.to_thread(_get_plugin_meta_sync, plugin_id)
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "get_plugin_meta failed: plugin_id={}, err_type={}, err={}",
                plugin_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="PLUGIN_UI_QUERY_FAILED",
                message="Failed to query plugin metadata",
                status_code=500,
                details={"plugin_id": plugin_id, "error_type": type(exc).__name__},
            ) from exc

    async def get_static_dir(self, plugin_id: str) -> Path | None:
        try:
            plugin_meta = await asyncio.to_thread(_get_plugin_meta_sync, plugin_id)
            if plugin_meta is None:
                return None
            static_ui_config = _get_static_ui_config_from_meta(plugin_meta)
            if static_ui_config is None:
                return None
            return await asyncio.to_thread(_resolve_static_dir, static_ui_config, plugin_meta)
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "get_static_dir failed: plugin_id={}, err_type={}, err={}",
                plugin_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="PLUGIN_UI_QUERY_FAILED",
                message="Failed to query plugin static directory",
                status_code=500,
                details={"plugin_id": plugin_id, "error_type": type(exc).__name__},
            ) from exc

    async def get_static_ui_config(self, plugin_id: str) -> dict[str, object] | None:
        try:
            plugin_meta = await asyncio.to_thread(_get_plugin_meta_sync, plugin_id)
            if plugin_meta is None:
                return None
            return _get_static_ui_config_from_meta(plugin_meta)
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "get_static_ui_config failed: plugin_id={}, err_type={}, err={}",
                plugin_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="PLUGIN_UI_QUERY_FAILED",
                message="Failed to query plugin static UI config",
                status_code=500,
                details={"plugin_id": plugin_id, "error_type": type(exc).__name__},
            ) from exc

    async def get_ui_info(self, plugin_id: str) -> dict[str, object]:
        try:
            plugin_meta = await asyncio.to_thread(_get_plugin_meta_sync, plugin_id)
            if plugin_meta is None:
                raise ServerDomainError(
                    code="PLUGIN_NOT_FOUND",
                    message=f"Plugin '{plugin_id}' not found",
                    status_code=404,
                    details={"plugin_id": plugin_id},
                )

            static_ui_config = _get_static_ui_config_from_meta(plugin_meta)
            static_dir = (
                await asyncio.to_thread(_resolve_static_dir, static_ui_config, plugin_meta)
                if static_ui_config is not None
                else None
            )
            has_ui = static_dir is not None and await asyncio.to_thread(
                _has_contained_index_file, static_dir
            )

            static_files: list[str] = []
            if static_dir is not None and static_dir.exists():
                static_files = await asyncio.to_thread(_list_static_files_sync, static_dir)

            explicitly_registered = (
                static_dir is not None
                and static_ui_config is not None
                and _to_bool(static_ui_config.get("enabled"), default=False)
            )

            return {
                "plugin_id": plugin_id,
                "has_ui": has_ui,
                "explicitly_registered": explicitly_registered,
                "ui_path": f"/plugin/{plugin_id}/ui/" if has_ui else None,
                "static_dir": str(static_dir) if static_dir is not None else None,
                "static_files": static_files[:50],
                "static_files_count": len(static_files),
            }
        except ServerDomainError:
            raise
        except IO_RUNTIME_ERRORS as exc:
            logger.error(
                "get_ui_info failed: plugin_id={}, err_type={}, err={}",
                plugin_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="PLUGIN_UI_QUERY_FAILED",
                message="Failed to query plugin UI info",
                status_code=500,
                details={"plugin_id": plugin_id, "error_type": type(exc).__name__},
            ) from exc
