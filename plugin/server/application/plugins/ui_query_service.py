from __future__ import annotations

import asyncio
import json
import re
import unicodedata
import uuid
from collections.abc import Mapping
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
_HOSTED_TSX_DEPENDENCIES_MAX_FILES = 32
_HOSTED_TSX_DEPENDENCIES_MAX_BYTES = 512 * 1024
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


_HOSTED_EXPR_PREFIX_PUNCT = frozenset({
    "=", "=>", "(", "[", "{", ",", ":", ";", "!", "?", "&", "|", "^", "~", "+", "-", "*", "%", "<", ">",
})
_HOSTED_JSX_PREFIX_PUNCT = _HOSTED_EXPR_PREFIX_PUNCT - {"<", ">"}
_HOSTED_EXPR_PREFIX_KEYWORDS = frozenset({
    "return", "throw", "case", "typeof", "void", "delete",
    "await", "yield", "in", "instanceof", "new", "of", "else", "do",
})
# `new <T>(...)` is always a TypeScript construct signature or generic `new`, never JSX.
_HOSTED_JSX_PREFIX_KEYWORDS = _HOSTED_EXPR_PREFIX_KEYWORDS - {"new"}
_HOSTED_TYPE_CONTINUATION_PREV = frozenset({
    "=", "|", "&", "=>", "?", ":", "extends", "keyof", "typeof",
    "readonly", "infer", "is", "asserts", "in", "out", "new", ".",
})
_HOSTED_TYPE_BRACE_PREFIX = frozenset({
    ":", "=", "=>", "|", "&", "?", "<", "(", "[", ",", "extends", "keyof", "readonly",
})


# ECMAScript IdentifierStart / IdentifierPart (ID_Start / ID_Continue, plus `$`,
# `_`, ZWNJ and ZWJ). Mirrors the `\p{ID_Start}` / `\p{ID_Continue}` predicates
# in hostedTsxModule.mjs. Python's `str.isidentifier()` is NOT used: it follows
# the NFKC-closed XID_* sets, which drop characters JS accepts (e.g. U+037A).
# ID_Start = L* + Nl + Other_ID_Start; ID_Continue adds Mn, Mc, Nd, Pc and
# Other_ID_Continue (UAX #31; Pattern_Syntax/White_Space never fall in these).
_HOSTED_ID_START_CATEGORIES = frozenset({"Lu", "Ll", "Lt", "Lm", "Lo", "Nl"})
_HOSTED_ID_CONTINUE_CATEGORIES = frozenset({"Mn", "Mc", "Nd", "Pc"})
_HOSTED_OTHER_ID_START = frozenset(chr(cp) for cp in (0x1885, 0x1886, 0x2118, 0x212E, 0x309B, 0x309C))
_HOSTED_OTHER_ID_CONTINUE = frozenset(
    chr(cp) for cp in (0x00B7, 0x0387, *range(0x1369, 0x1372), 0x19DA, 0x200C, 0x200D)
)


def _hosted_is_identifier_start(value: str) -> bool:
    if not value:
        return False
    if value in {"_", "$"} or value in _HOSTED_OTHER_ID_START:
        return True
    return unicodedata.category(value) in _HOSTED_ID_START_CATEGORIES


def _hosted_is_identifier_char(value: str) -> bool:
    if not value:
        return False
    if _hosted_is_identifier_start(value) or value in _HOSTED_OTHER_ID_CONTINUE:
        return True
    return unicodedata.category(value) in _HOSTED_ID_CONTINUE_CATEGORIES


def _hosted_read_identifier(source: str, index: int) -> tuple[str, int] | None:
    if index >= len(source) or not _hosted_is_identifier_start(source[index]):
        return None
    end = index + 1
    while end < len(source) and _hosted_is_identifier_char(source[end]):
        end += 1
    return source[index:end], end


def _hosted_matches_keyword(source: str, index: int, keyword: str) -> bool:
    end = index + len(keyword)
    if source[index:end] != keyword:
        return False
    before = source[index - 1] if index > 0 else ""
    after = source[end] if end < len(source) else ""
    return not _hosted_is_identifier_char(before) and not _hosted_is_identifier_char(after)


# ECMAScript LineTerminator: LF, CR, LS (U+2028), PS (U+2029).
_HOSTED_LINE_TERMINATORS = frozenset({"\n", "\r", "\u2028", "\u2029"})


def _hosted_skip_whitespace(source: str, index: int) -> tuple[int, bool]:
    saw_newline = False
    # U+FEFF (BOM / ZWNBSP) is JS whitespace but not `str.isspace()`.
    while index < len(source) and (source[index].isspace() or source[index] == "\ufeff"):
        if source[index] in _HOSTED_LINE_TERMINATORS:
            saw_newline = True
        index += 1
    return index, saw_newline


def _hosted_skip_line_comment(source: str, index: int) -> int:
    cursor = index + 2
    while cursor < len(source):
        if source[cursor] in _HOSTED_LINE_TERMINATORS:
            return cursor + 1
        cursor += 1
    return len(source)


def _hosted_has_line_terminator(segment: str) -> bool:
    return any(char in _HOSTED_LINE_TERMINATORS for char in segment)


def _hosted_skip_block_comment(source: str, index: int) -> tuple[int, bool]:
    end = source.find("*/", index + 2)
    if end < 0:
        return len(source), _hosted_has_line_terminator(source[index + 2 :])
    return end + 2, _hosted_has_line_terminator(source[index + 2 : end])


def _hosted_skip_trivia(source: str, index: int) -> int:
    cursor, _ = _hosted_skip_trivia_with_newline(source, index)
    return cursor


def _hosted_skip_trivia_with_newline(source: str, index: int) -> tuple[int, bool]:
    saw_newline = False
    while index < len(source):
        index, ws_newline = _hosted_skip_whitespace(source, index)
        saw_newline = saw_newline or ws_newline
        if index + 1 >= len(source) or source[index] != "/":
            return index, saw_newline
        next_char = source[index + 1]
        if next_char == "/":
            index = _hosted_skip_line_comment(source, index)
            saw_newline = True
            continue
        if next_char == "*":
            index, comment_newline = _hosted_skip_block_comment(source, index)
            saw_newline = saw_newline or comment_newline
            continue
        return index, saw_newline
    return index, saw_newline


def _hosted_skip_quoted(source: str, index: int) -> int:
    quote = source[index]
    index += 1
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        index += 1
        if char == quote:
            break
    return index


def _hosted_read_quoted(source: str, index: int) -> tuple[str, int] | None:
    if index >= len(source) or source[index] not in {"'", '"'}:
        return None
    quote = source[index]
    index += 1
    value: list[str] = []
    while index < len(source):
        char = source[index]
        if char == "\\":
            if index + 1 < len(source):
                value.append(source[index + 1])
            index += 2
            continue
        if char == quote:
            return "".join(value), index + 1
        value.append(char)
        index += 1
    return None


# Token kind for the `default` of a top-level `export default` clause, which is
# followed by an expression (unlike `obj.default` or a `default` member name).
_HOSTED_EXPORT_DEFAULT_KIND = "export-default"


def _hosted_word_kind(word: str, prev_kind: str, prev_text: str, in_for_header: bool) -> str:
    """Token kind for an identifier-like word.

    `of` is a contextual keyword: the for...of operator only directly inside a
    `for (...)` / `for await (...)` header that has not turned into a classic
    `for (init; test; update)` header (`in_for_header`), and only right after a
    complete assignment target: an identifier (`x`, `o.const`) or a closing
    `)` / `]` / `}`, optionally with a TS non-null `!` (`x!`). Elsewhere (`const of = 4; of / 2`, `x as of / 2`,
    `for (i = of / 2;`, `const of` as a binding name) it is a plain identifier,
    so a following `/` is division, not a regex. The `for` keyword gets its own
    kind so a member call `obj.for(...)` (kind "ident") does not open a loop
    header. Mirrors `wordKind` in hostedTsxModule.mjs.
    """
    if prev_text == ".":
        return "ident"
    if word == "for":
        return _HOSTED_FOR_KEYWORD_KIND
    if word in {"const", "let", "var"}:
        return "decl"
    if word == "of":
        after_target = prev_kind == "ident" or prev_text in {")", "]", "}", "!"}
        return "keyword" if in_for_header and after_target else "ident"
    return "keyword" if word in _HOSTED_EXPR_PREFIX_KEYWORDS else "ident"


_HOSTED_FOR_KEYWORD_KIND = "for"


# Stack of open `for (` headers, by paren depth. A header that reaches a `;` or
# an `=` at its own depth is a classic for-header (`for (init; ...)`) or has an
# initializer (`for (let i = 4 as of / 2; ...)`); a for...of left-hand side has
# neither, so the header is stored negated: it still closes at that depth, but
# no longer allows the `of` operator.
def _hosted_in_for_header(for_header_depths: list[int], depth: int) -> bool:
    """Whether `depth` is the innermost open for...in/of-capable header's own paren depth."""
    return bool(for_header_depths) and for_header_depths[-1] == depth


def _hosted_closes_for_header(for_header_depths: list[int], depth: int) -> bool:
    return bool(for_header_depths) and for_header_depths[-1] in {depth, -depth}


def _hosted_mark_classic_for_header(for_header_depths: list[int], depth: int) -> None:
    if _hosted_in_for_header(for_header_depths, depth):
        for_header_depths[-1] = -depth


def _hosted_can_start_regex_literal(prev_kind: str, prev_text: str) -> bool:
    if prev_kind in {"start", _HOSTED_EXPORT_DEFAULT_KIND}:
        return True
    if prev_kind == "punct" and prev_text in _HOSTED_EXPR_PREFIX_PUNCT:
        return True
    return prev_kind == "keyword" and prev_text in _HOSTED_EXPR_PREFIX_KEYWORDS


def _hosted_can_start_jsx_element(prev_kind: str, prev_text: str) -> bool:
    if prev_kind in {"start", _HOSTED_EXPORT_DEFAULT_KIND}:
        return True
    if prev_kind == "punct" and prev_text in _HOSTED_JSX_PREFIX_PUNCT:
        return True
    return prev_kind == "keyword" and prev_text in _HOSTED_JSX_PREFIX_KEYWORDS


def _hosted_skip_regex_literal(source: str, index: int) -> int:
    in_class = False
    index += 1
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == "[":
            in_class = True
            index += 1
            continue
        if char == "]":
            in_class = False
            index += 1
            continue
        if char == "/" and not in_class:
            index += 1
            while index < len(source) and source[index].isalpha():
                index += 1
            return index
        index += 1
    return index


def _hosted_skip_template(source: str, index: int, *, allow_jsx: bool) -> int:
    index += 1
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == "$" and index + 1 < len(source) and source[index + 1] == "{":
            index = _hosted_skip_balanced_braces(source, index + 1, allow_jsx=allow_jsx)
            continue
        index += 1
        if char == "`":
            break
    return index


def _hosted_read_jsx_tag_name(source: str, index: int) -> int | None:
    ident = _hosted_read_identifier(source, index)
    if ident is None:
        return None
    cursor = ident[1]
    while cursor < len(source):
        if source[cursor] == "-":
            cursor += 1
            while cursor < len(source) and (_hosted_is_identifier_char(source[cursor]) or source[cursor] == "-"):
                cursor += 1
            continue
        if source[cursor] in {".", ":"}:
            next_ident = _hosted_read_identifier(source, cursor + 1)
            if next_ident is None:
                return None
            cursor = next_ident[1]
            continue
        break
    return cursor


def _hosted_looks_like_jsx_open_at_expr(source: str, index: int) -> bool:
    """Distinguish `<Tag ...>` / `<>` at primary-expression position from `.tsx` generic arrows."""
    if source[index : index + 1] != "<":
        return False
    cursor = _hosted_skip_trivia(source, index + 1)
    if cursor >= len(source):
        return False
    if source[cursor] == ">":
        return True
    if source[cursor] == "/":
        # A closing tag `</...>` cannot start a root primary expression in valid JSX.
        return False
    name_end = _hosted_read_jsx_tag_name(source, cursor)
    if name_end is None:
        return False
    after_name = _hosted_skip_trivia(source, name_end)
    if after_name >= len(source):
        return False
    # `.tsx` generic arrow functions write `<T,>(x: T) => x`, `<T = Foo>(...) => ...`,
    # or `<T extends Foo>(...) => ...`. Valid JSX tags never put `,` or bare `=` right
    # after the tag name. Like the TypeScript parser, `extends` followed by `=`, `>`
    # or `/` is a JSX attribute (`extends="x"`, boolean `<W extends>` / `<W extends/>`);
    # anything else after `extends` is a generic constraint.
    if source[after_name] in {",", "="}:
        return False
    if _hosted_matches_keyword(source, after_name, "extends"):
        after_extends = _hosted_skip_trivia(source, after_name + len("extends"))
        if source[after_extends : after_extends + 1] not in {"=", ">", "/"}:
            return False
    return True


def _hosted_skip_type_angle_args(source: str, index: int) -> int:
    """Skip `<Row, Col>` type arguments on a generic JSX tag such as `<Table<Row> ...>`."""
    angle_depth = 1
    paren_depth = 0
    cursor = index + 1
    while cursor < len(source) and angle_depth > 0:
        char = source[cursor]
        if char == "/" and source[cursor + 1 : cursor + 2] == "/":
            cursor = _hosted_skip_line_comment(source, cursor)
            continue
        if char == "/" and source[cursor + 1 : cursor + 2] == "*":
            cursor, _ = _hosted_skip_block_comment(source, cursor)
            continue
        if char in {"'", '"'}:
            cursor = _hosted_skip_quoted(source, cursor)
            continue
        if char == "`":
            cursor = _hosted_skip_template(source, cursor, allow_jsx=False)
            continue
        if char in {"(", "[", "{"}:
            paren_depth += 1
        elif char in {")", "]", "}"}:
            paren_depth = max(0, paren_depth - 1)
        elif paren_depth == 0:
            if char == "<":
                angle_depth += 1
            elif char == ">" and source[cursor - 1 : cursor] != "=":
                angle_depth -= 1
        cursor += 1
    return cursor


def _hosted_skip_jsx_tag(source: str, index: int, *, allow_jsx: bool) -> tuple[int, bool, bool]:
    cursor = _hosted_skip_trivia(source, index + 1)
    closing = cursor < len(source) and source[cursor] == "/"
    if closing:
        cursor = _hosted_skip_trivia(source, cursor + 1)
    name_end = _hosted_read_jsx_tag_name(source, cursor)
    if name_end is not None:
        cursor = _hosted_skip_trivia(source, name_end)
        if not closing and cursor < len(source) and source[cursor] == "<":
            cursor = _hosted_skip_type_angle_args(source, cursor)
    last_sig = ""
    while cursor < len(source):
        char = source[cursor]
        if char.isspace():
            cursor += 1
            continue
        if char == "/" and source[cursor + 1 : cursor + 2] == "/":
            cursor = _hosted_skip_line_comment(source, cursor)
            continue
        if char == "/" and source[cursor + 1 : cursor + 2] == "*":
            cursor, _ = _hosted_skip_block_comment(source, cursor)
            continue
        if char in {"'", '"'}:
            # JSX attribute string literals do not use backslash escapes.
            quote = char
            end_quote = source.find(quote, cursor + 1)
            cursor = len(source) if end_quote < 0 else end_quote + 1
            last_sig = quote
            continue
        if char == "{":
            cursor = _hosted_skip_balanced_braces(source, cursor, allow_jsx=allow_jsx)
            last_sig = "}"
            continue
        if char == ">":
            self_closing = (not closing) and last_sig == "/"
            return cursor + 1, closing, self_closing
        last_sig = char
        cursor += 1
    return cursor, closing, False


def _hosted_skip_jsx_element(source: str, index: int) -> int:
    cursor, closing, self_closing = _hosted_skip_jsx_tag(source, index, allow_jsx=True)
    if closing or self_closing:
        return cursor
    jsx_depth = 1
    while cursor < len(source) and jsx_depth > 0:
        char = source[cursor]
        if char == "{":
            cursor = _hosted_skip_balanced_braces(source, cursor, allow_jsx=True)
            continue
        if char == "<":
            probe = _hosted_skip_trivia(source, cursor + 1)
            if probe < len(source) and (
                source[probe] in {"/", ">"} or _hosted_is_identifier_start(source[probe])
            ):
                cursor, is_close, is_self = _hosted_skip_jsx_tag(source, cursor, allow_jsx=True)
                if is_close:
                    jsx_depth -= 1
                elif not is_self:
                    jsx_depth += 1
                continue
        cursor += 1
    return cursor


def _hosted_is_standalone_ternary_question(source: str, index: int) -> bool:
    if source[index : index + 1] != "?":
        return False
    next_char = source[index + 1 : index + 2]
    if next_char in {".", "?"}:
        return False
    after_q = _hosted_skip_trivia(source, index + 1)
    return source[after_q : after_q + 1] != ":"


def _hosted_type_continues_after_newline(source: str, index: int, prev_text: str) -> bool:
    if prev_text in _HOSTED_TYPE_CONTINUATION_PREV:
        return True
    char = source[index : index + 1]
    if char in {"|", "&", "?", ":", "."}:
        return True
    if char == "=" and source[index + 1 : index + 2] == ">":
        return True
    return _hosted_matches_keyword(source, index, "extends")


def _hosted_try_skip_interface_declaration(source: str, index: int) -> int | None:
    """Skip `interface Name<...> extends ... { ... }` with `allow_jsx=False`."""
    if not _hosted_matches_keyword(source, index, "interface"):
        return None
    name_pos, saw_newline = _hosted_skip_trivia_with_newline(source, index + len("interface"))
    if saw_newline:
        return None
    name_ident = _hosted_read_identifier(source, name_pos)
    if name_ident is None:
        return None
    cursor = name_ident[1]
    while cursor < len(source):
        cursor = _hosted_skip_trivia(source, cursor)
        if cursor >= len(source):
            return cursor
        char = source[cursor]
        if char == "{":
            return _hosted_skip_balanced_braces(source, cursor, allow_jsx=False)
        if char == "<":
            cursor = _hosted_skip_type_angle_args(source, cursor)
            continue
        if char in {"'", '"'}:
            cursor = _hosted_skip_quoted(source, cursor)
            continue
        if char == ";":
            return None
        cursor += 1
    return None


def _hosted_try_skip_type_alias_declaration(source: str, index: int) -> int | None:
    """Skip `type Name<...> = <TypeExpr>` with `allow_jsx=False` so `<T>(x: T) => T` is never JSX."""
    if not _hosted_matches_keyword(source, index, "type"):
        return None
    name_pos, saw_newline = _hosted_skip_trivia_with_newline(source, index + len("type"))
    if saw_newline:
        return None
    name_ident = _hosted_read_identifier(source, name_pos)
    if name_ident is None:
        return None
    cursor = _hosted_skip_trivia(source, name_ident[1])
    if cursor < len(source) and source[cursor] == "<":
        cursor = _hosted_skip_trivia(source, _hosted_skip_type_angle_args(source, cursor))
    if source[cursor : cursor + 1] != "=" or source[cursor + 1 : cursor + 2] in {"=", ">"}:
        return None
    cursor += 1
    paren_depth = 0
    angle_depth = 0
    prev_text = "="
    while cursor < len(source):
        cursor, rhs_newline = _hosted_skip_trivia_with_newline(source, cursor)
        if cursor >= len(source):
            return cursor
        char = source[cursor]
        if paren_depth == 0 and angle_depth == 0:
            if char == ";":
                return cursor + 1
            if rhs_newline and not _hosted_type_continues_after_newline(source, cursor, prev_text):
                return cursor
        if char in {"'", '"'}:
            cursor = _hosted_skip_quoted(source, cursor)
            prev_text = char
            continue
        if char == "`":
            cursor = _hosted_skip_template(source, cursor, allow_jsx=False)
            prev_text = "`"
            continue
        if char == "=" and source[cursor + 1 : cursor + 2] == ">":
            cursor += 2
            prev_text = "=>"
            continue
        if char == "{":
            cursor = _hosted_skip_balanced_braces(source, cursor, allow_jsx=False)
            prev_text = "}"
            continue
        if char in {"(", "["}:
            paren_depth += 1
            cursor += 1
            prev_text = char
            continue
        if char in {")", "]"}:
            paren_depth = max(0, paren_depth - 1)
            cursor += 1
            prev_text = char
            continue
        if char == "<":
            angle_depth += 1
            cursor += 1
            prev_text = "<"
            continue
        if char == ">":
            angle_depth = max(0, angle_depth - 1)
            cursor += 1
            prev_text = ">"
            continue
        if _hosted_is_identifier_start(char):
            ident = _hosted_read_identifier(source, cursor)
            assert ident is not None
            prev_text, cursor = ident
            continue
        if char.isdigit():
            cursor += 1
            while cursor < len(source) and (source[cursor].isalnum() or source[cursor] in {"_", "."}):
                cursor += 1
            prev_text = "0"
            continue
        cursor += 1
        prev_text = char
    return cursor


def _hosted_try_skip_type_only_statement(source: str, index: int) -> int | None:
    cursor = index
    if _hosted_matches_keyword(source, cursor, "export"):
        after_export, _ = _hosted_skip_trivia_with_newline(source, cursor + len("export"))
        cursor = after_export
    if _hosted_matches_keyword(source, cursor, "declare"):
        after_declare, _ = _hosted_skip_trivia_with_newline(source, cursor + len("declare"))
        cursor = after_declare
    skipped_iface = _hosted_try_skip_interface_declaration(source, cursor)
    if skipped_iface is not None:
        return skipped_iface
    return _hosted_try_skip_type_alias_declaration(source, cursor)


def _hosted_skip_balanced_braces(
    source: str,
    index: int,
    *,
    allow_jsx: bool,
    is_class_body: bool = False,
) -> int:
    """Skip `{ ... }` (starting at `{`) using the full JS/TSX lexical state machine."""
    brace_depth = 1
    paren_depth = 0
    ternary_depth = 0
    in_var_header = False
    in_type_annotation = False
    type_base_paren_depth = 0
    type_angle_depth = 0
    type_paren_has_arrow = False
    pending_class_body = False
    cursor = index + 1
    prev_kind = "punct"
    prev_text = "{"
    for_header_depths: list[int] = []
    while cursor < len(source) and brace_depth > 0:
        cursor, saw_newline = _hosted_skip_trivia_with_newline(source, cursor)
        if cursor >= len(source):
            break
        char = source[cursor]
        if char in {";", "="}:
            # A `;` / `=` at a for-header's own depth rules out a for...of header (no `of`).
            _hosted_mark_classic_for_header(for_header_depths, paren_depth)

        if (
            in_type_annotation
            and paren_depth == type_base_paren_depth
            and type_angle_depth == 0
            and paren_depth == 0
            and saw_newline
            and char != "="
            and not _hosted_type_continues_after_newline(source, cursor, prev_text)
        ):
            in_type_annotation = False
            in_var_header = False

        at_stmt_start = (
            allow_jsx
            and not in_type_annotation
            and paren_depth == 0
            and prev_text != "."
            and (prev_text in {"{", ";", "}"} or saw_newline)
        )
        if at_stmt_start:
            skipped_type_stmt = _hosted_try_skip_type_only_statement(source, cursor)
            if skipped_type_stmt is not None:
                cursor = skipped_type_stmt
                prev_kind, prev_text = "punct", ";"
                in_var_header = False
                continue

        if char == "/" and not in_type_annotation and _hosted_can_start_regex_literal(prev_kind, prev_text):
            cursor = _hosted_skip_regex_literal(source, cursor)
            prev_kind, prev_text = "literal", "/"
            continue
        if char in {"'", '"'}:
            cursor = _hosted_skip_quoted(source, cursor)
            prev_kind, prev_text = "literal", char
            continue
        if char == "`":
            cursor = _hosted_skip_template(source, cursor, allow_jsx=(allow_jsx and not in_type_annotation))
            prev_kind, prev_text = "literal", "`"
            continue
        if (
            allow_jsx
            and not in_type_annotation
            and char == "<"
            and _hosted_can_start_jsx_element(prev_kind, prev_text)
            and _hosted_looks_like_jsx_open_at_expr(source, cursor)
        ):
            cursor = _hosted_skip_jsx_element(source, cursor)
            prev_kind, prev_text = "literal", "<jsx>"
            continue
        if char == "=" and source[cursor + 1 : cursor + 2] == ">":
            if in_type_annotation:
                if paren_depth == type_base_paren_depth + 1:
                    type_paren_has_arrow = True
                elif paren_depth == type_base_paren_depth and type_angle_depth == 0:
                    if prev_text != ")" or type_paren_has_arrow:
                        in_type_annotation = False
                    type_paren_has_arrow = False
            cursor += 2
            prev_kind, prev_text = "punct", "=>"
            continue
        if char == "{":
            if in_type_annotation:
                if prev_text in _HOSTED_TYPE_BRACE_PREFIX:
                    cursor = _hosted_skip_balanced_braces(source, cursor, allow_jsx=False)
                    prev_kind, prev_text = "punct", "}"
                    continue
                in_type_annotation = False
            if prev_kind == "ident" and prev_text in {"as", "satisfies"}:
                cursor = _hosted_skip_balanced_braces(source, cursor, allow_jsx=False)
                prev_kind, prev_text = "punct", "}"
                continue
            child_is_class = pending_class_body
            pending_class_body = False
            cursor = _hosted_skip_balanced_braces(
                source,
                cursor,
                allow_jsx=allow_jsx,
                is_class_body=child_is_class,
            )
            prev_kind, prev_text = "punct", "}"
            continue
        if char == "}":
            brace_depth -= 1
            if brace_depth == 0:
                return cursor + 1
            cursor += 1
            prev_kind, prev_text = "punct", "}"
            continue
        if char in {"(", "["}:
            if in_type_annotation and paren_depth == type_base_paren_depth:
                type_paren_has_arrow = False
            paren_depth += 1
            if char == "(" and prev_kind == _HOSTED_FOR_KEYWORD_KIND:
                for_header_depths.append(paren_depth)
            cursor += 1
            prev_kind, prev_text = "punct", char
            continue
        if char in {")", "]"}:
            if in_type_annotation and paren_depth == type_base_paren_depth and type_angle_depth == 0:
                in_type_annotation = False
            if char == ")" and _hosted_closes_for_header(for_header_depths, paren_depth):
                for_header_depths.pop()
            paren_depth = max(0, paren_depth - 1)
            cursor += 1
            prev_kind, prev_text = "punct", char
            continue
        if in_type_annotation:
            if paren_depth == type_base_paren_depth:
                if char == "<":
                    type_angle_depth += 1
                    cursor += 1
                    prev_kind, prev_text = "punct", "<"
                    continue
                if char == ">" and type_angle_depth > 0:
                    type_angle_depth -= 1
                    cursor += 1
                    prev_kind, prev_text = "punct", ">"
                    continue
                if type_angle_depth == 0:
                    if char == "=" and source[cursor + 1 : cursor + 2] not in {"=", ">"}:
                        in_type_annotation = False
                        if paren_depth == 0:
                            in_var_header = False
                        cursor += 1
                        prev_kind, prev_text = "punct", "="
                        continue
                    if char in {",", ";"}:
                        in_type_annotation = False
                        if char == ";" and paren_depth == 0:
                            in_var_header = False
                        cursor += 1
                        prev_kind, prev_text = "punct", char
                        continue
        else:
            if char == "?" and _hosted_is_standalone_ternary_question(source, cursor):
                ternary_depth += 1
                cursor += 1
                prev_kind, prev_text = "punct", "?"
                continue
            if char == ":":
                should_enter_type = False
                if prev_text == "?":
                    should_enter_type = True
                elif ternary_depth > 0:
                    ternary_depth -= 1
                elif (
                    (in_var_header and paren_depth == 0)
                    or paren_depth > 0
                    or prev_text == ")"
                    or (is_class_body and paren_depth == 0)
                ):
                    should_enter_type = True
                if should_enter_type:
                    in_type_annotation = True
                    type_base_paren_depth = paren_depth
                    type_angle_depth = 0
                    type_paren_has_arrow = False
                cursor += 1
                prev_kind, prev_text = "punct", ":"
                continue
            if paren_depth == 0:
                if char == ";":
                    in_var_header = False
                    pending_class_body = False
                elif char == "=" and source[cursor + 1 : cursor + 2] not in {"=", ">"}:
                    in_var_header = False
        if _hosted_is_identifier_start(char):
            ident = _hosted_read_identifier(source, cursor)
            assert ident is not None
            word, cursor = ident
            if not in_type_annotation and prev_text != ".":
                if paren_depth == 0 and word in {"const", "let", "var"}:
                    in_var_header = True
                elif word == "class":
                    pending_class_body = True
            if word == "await" and prev_kind == _HOSTED_FOR_KEYWORD_KIND:
                # `for await (`: keep `for` as the previous token so the header is tracked.
                continue
            prev_kind = _hosted_word_kind(
                word, prev_kind, prev_text, _hosted_in_for_header(for_header_depths, paren_depth)
            )
            prev_text = word
            continue
        if char.isdigit():
            cursor += 1
            while cursor < len(source) and (source[cursor].isalnum() or source[cursor] in {"_", "."}):
                cursor += 1
            prev_kind, prev_text = "literal", "0"
            continue
        cursor += 1
        prev_kind, prev_text = "punct", char
    return cursor


def _hosted_relative_specifier(value: str | None) -> str | None:
    if isinstance(value, str) and (value.startswith("./") or value.startswith("../")):
        return value
    return None


def _hosted_is_type_only_named_item(raw_item: str) -> bool:
    """Whether one `{ ... }` specifier item is an inline `type Foo` / `type Foo as Bar`.

    Follows the TypeScript parser's disambiguation of a leading `type`:
      - `type`            -> value binding named `type`
      - `type as`         -> type-only binding named `as`
      - `type as X`       -> value binding `type` renamed to `X`
      - `type as "x"`     -> value binding `type` re-exported under a string name
      - `type as as`      -> value binding `type` renamed to `as`
      - `type as as X`    -> type-only binding `as` renamed to `X`
    """
    cursor = _hosted_skip_trivia(raw_item, 0)
    if not _hosted_matches_keyword(raw_item, cursor, "type"):
        return False
    after_type = _hosted_skip_trivia(raw_item, cursor + len("type"))
    if after_type >= len(raw_item):
        return False
    if _hosted_matches_keyword(raw_item, after_type, "as"):
        after_as = _hosted_skip_trivia(raw_item, after_type + len("as"))
        # `type as "kind"`: ES string alias for the value `type`, not type-only.
        if raw_item[after_as : after_as + 1] in {'"', "'"}:
            return False
        ident = _hosted_read_identifier(raw_item, after_as)
        if ident is None:
            return True
        if ident[0] != "as":
            return False
        trailing = _hosted_skip_trivia(raw_item, ident[1])
        return _hosted_read_identifier(raw_item, trailing) is not None
    return True


def _hosted_brace_list_is_type_only(source: str, open_brace: int, close_brace: int) -> bool:
    """Return True iff `{ ... }` is non-empty and every specifier inside is inline `type ...`.

    Empty `{}` (`import {} from './x'` / `export {} from './x'`) is a runtime
    side-effect dependency, NOT type-only.
    """
    items: list[str] = []
    cursor = open_brace + 1
    item_start = cursor
    while cursor < close_brace:
        char = source[cursor]
        if char == "/" and source[cursor + 1 : cursor + 2] == "/":
            cursor = min(close_brace, _hosted_skip_line_comment(source, cursor))
            continue
        if char == "/" and source[cursor + 1 : cursor + 2] == "*":
            end, _ = _hosted_skip_block_comment(source, cursor)
            cursor = min(close_brace, end)
            continue
        if char in {"'", '"'}:
            cursor = min(close_brace, _hosted_skip_quoted(source, cursor))
            continue
        if char == ",":
            segment = source[item_start:cursor].strip()
            if _hosted_skip_trivia(segment, 0) < len(segment):
                items.append(segment)
            cursor += 1
            item_start = cursor
            continue
        cursor += 1
    tail = source[item_start:close_brace].strip()
    if _hosted_skip_trivia(tail, 0) < len(tail):
        items.append(tail)
    if not items:
        return False
    return all(_hosted_is_type_only_named_item(item) for item in items)


def _hosted_find_closing_clause_brace(source: str, open_brace: int) -> int | None:
    cursor = open_brace + 1
    while cursor < len(source):
        char = source[cursor]
        if char == "/" and source[cursor + 1 : cursor + 2] == "/":
            cursor = _hosted_skip_line_comment(source, cursor)
            continue
        if char == "/" and source[cursor + 1 : cursor + 2] == "*":
            cursor, _ = _hosted_skip_block_comment(source, cursor)
            continue
        if char in {"'", '"'}:
            cursor = _hosted_skip_quoted(source, cursor)
            continue
        if char == "}":
            return cursor
        cursor += 1
    return None


def _hosted_read_from_specifier(source: str, index: int) -> tuple[str, int] | None:
    cursor = _hosted_skip_trivia(source, index)
    if not _hosted_matches_keyword(source, cursor, "from"):
        return None
    spec_index = _hosted_skip_trivia(source, cursor + len("from"))
    return _hosted_read_quoted(source, spec_index)


def _hosted_read_import_dependency(source: str, import_index: int) -> tuple[str | None, int] | None:
    """Parse a static `import` declaration at `import_index`, returning `(relative_dep, next_index)`."""
    cursor = _hosted_skip_trivia(source, import_index + len("import"))
    if cursor >= len(source) or source[cursor] in {"(", "."}:
        return None
    # 1. Bare side-effect import: `import './setup'`
    if source[cursor] in {"'", '"'}:
        quoted = _hosted_read_quoted(source, cursor)
        if quoted is None:
            return None
        return _hosted_relative_specifier(quoted[0]), quoted[1]

    # 2. Check `import type ...` vs default value binding literally named `type` (`import type from './x'`)
    if _hosted_matches_keyword(source, cursor, "type"):
        after_type = _hosted_skip_trivia(source, cursor + len("type"))
        direct_from = _hosted_read_from_specifier(source, after_type)
        if direct_from is not None:
            return _hosted_relative_specifier(direct_from[0]), direct_from[1]
        if after_type < len(source) and source[after_type] != ",":
            # Type-only import (`import type Foo from ...`, `import type { ... } from ...`, `import type * as ns from ...`)
            if source[after_type] == "{":
                close_brace = _hosted_find_closing_clause_brace(source, after_type)
                if close_brace is None:
                    return None
                from_spec = _hosted_read_from_specifier(source, close_brace + 1)
                return (None, from_spec[1]) if from_spec is not None else None
            if source[after_type] == "*":
                after_star = _hosted_skip_trivia(source, after_type + 1)
                if not _hosted_matches_keyword(source, after_star, "as"):
                    return None
                alias = _hosted_read_identifier(source, _hosted_skip_trivia(source, after_star + len("as")))
                if alias is None:
                    return None
                from_spec = _hosted_read_from_specifier(source, alias[1])
                return (None, from_spec[1]) if from_spec is not None else None
            ident = _hosted_read_identifier(source, after_type)
            if ident is not None:
                from_spec = _hosted_read_from_specifier(source, ident[1])
                if from_spec is not None:
                    return None, from_spec[1]
            return None

    # 3. `import * as ns from './x'`
    if source[cursor] == "*":
        after_star = _hosted_skip_trivia(source, cursor + 1)
        if not _hosted_matches_keyword(source, after_star, "as"):
            return None
        alias = _hosted_read_identifier(source, _hosted_skip_trivia(source, after_star + len("as")))
        if alias is None:
            return None
        from_spec = _hosted_read_from_specifier(source, alias[1])
        if from_spec is None:
            return None
        return _hosted_relative_specifier(from_spec[0]), from_spec[1]

    # 4. `import { ... } from './x'`
    if source[cursor] == "{":
        close_brace = _hosted_find_closing_clause_brace(source, cursor)
        if close_brace is None:
            return None
        from_spec = _hosted_read_from_specifier(source, close_brace + 1)
        if from_spec is None:
            return None
        if _hosted_brace_list_is_type_only(source, cursor, close_brace):
            return None, from_spec[1]
        return _hosted_relative_specifier(from_spec[0]), from_spec[1]

    # 5. `import DefaultName [ , (* as ns | { ... }) ] from './x'`
    default_ident = _hosted_read_identifier(source, cursor)
    if default_ident is None:
        return None
    after_default = _hosted_skip_trivia(source, default_ident[1])
    if after_default < len(source) and source[after_default] == ",":
        second = _hosted_skip_trivia(source, after_default + 1)
        if second >= len(source):
            return None
        if source[second] == "*":
            after_star = _hosted_skip_trivia(source, second + 1)
            if not _hosted_matches_keyword(source, after_star, "as"):
                return None
            alias = _hosted_read_identifier(source, _hosted_skip_trivia(source, after_star + len("as")))
            if alias is None:
                return None
            after_default = alias[1]
        elif source[second] == "{":
            close_brace = _hosted_find_closing_clause_brace(source, second)
            if close_brace is None:
                return None
            after_default = close_brace + 1
        else:
            return None
    from_spec = _hosted_read_from_specifier(source, after_default)
    if from_spec is None:
        return None
    return _hosted_relative_specifier(from_spec[0]), from_spec[1]


def _hosted_read_reexport_dependency(source: str, export_index: int) -> tuple[str | None, int] | None:
    """Parse an `export ... from` clause if present; return None for normal local exports."""
    cursor = _hosted_skip_trivia(source, export_index + len("export"))
    if cursor >= len(source):
        return None

    # `export type * [as ns] from './types'` or `export type { ... } [from './types']`
    if _hosted_matches_keyword(source, cursor, "type"):
        after_type = _hosted_skip_trivia(source, cursor + len("type"))
        if after_type < len(source) and source[after_type] == "{":
            close_brace = _hosted_find_closing_clause_brace(source, after_type)
            if close_brace is None:
                return None
            from_spec = _hosted_read_from_specifier(source, close_brace + 1)
            return None, (from_spec[1] if from_spec is not None else close_brace + 1)
        if after_type < len(source) and source[after_type] == "*":
            after_star = _hosted_skip_trivia(source, after_type + 1)
            if _hosted_matches_keyword(source, after_star, "as"):
                alias = _hosted_read_identifier(source, _hosted_skip_trivia(source, after_star + len("as")))
                if alias is None:
                    return None
                after_star = alias[1]
            from_spec = _hosted_read_from_specifier(source, after_star)
            return (None, from_spec[1]) if from_spec is not None else None
        return None

    # `export * [as ns] from './sub'`
    if source[cursor] == "*":
        after_star = _hosted_skip_trivia(source, cursor + 1)
        if _hosted_matches_keyword(source, after_star, "as"):
            alias = _hosted_read_identifier(source, _hosted_skip_trivia(source, after_star + len("as")))
            if alias is None:
                return None
            after_star = alias[1]
        from_spec = _hosted_read_from_specifier(source, after_star)
        if from_spec is None:
            return None
        return _hosted_relative_specifier(from_spec[0]), from_spec[1]

    # `export { ... } [from './sub']`
    if source[cursor] == "{":
        close_brace = _hosted_find_closing_clause_brace(source, cursor)
        if close_brace is None:
            return None
        from_spec = _hosted_read_from_specifier(source, close_brace + 1)
        if from_spec is None:
            return None, close_brace + 1
        if _hosted_brace_list_is_type_only(source, cursor, close_brace):
            return None, from_spec[1]
        return _hosted_relative_specifier(from_spec[0]), from_spec[1]

    return None


def _hosted_tsx_relative_import_specifiers(source: str, *, allow_jsx: bool = True) -> list[str]:
    """Collect runtime relative module specifiers (`./*`, `../*`) from a hosted module.

    Architectural boundary: the backend endpoint `/plugin/{id}/hosted-ui/source`
    only discovers and reads relative plugin files within `plugin_root` (enforcing
    path containment, cycle detection, and file/byte quotas). JS/TSX module and
    syntax validation (bare package imports, dynamic `import()`, unsupported export
    forms) is owned by the frontend Sucrase compiler and the offline TS AST gate,
    preventing cross-language syntax-scanner drift.
    """
    specifiers: list[str] = []
    index = 0
    depth = 0
    ternary_depth = 0
    in_var_header = False
    in_type_annotation = False
    type_base_paren_depth = 0
    type_angle_depth = 0
    type_paren_has_arrow = False
    pending_class_body = False
    prev_kind = "start"
    prev_text = ""
    for_header_depths: list[int] = []
    while index < len(source):
        index, saw_newline = _hosted_skip_trivia_with_newline(source, index)
        if index >= len(source):
            break
        char = source[index]
        if char in {";", "="}:
            # A `;` / `=` at a for-header's own depth rules out a for...of header (no `of`).
            _hosted_mark_classic_for_header(for_header_depths, depth)

        if (
            in_type_annotation
            and depth == type_base_paren_depth
            and type_angle_depth == 0
            and depth == 0
            and saw_newline
            and char != "="
            and not _hosted_type_continues_after_newline(source, index, prev_text)
        ):
            in_type_annotation = False
            in_var_header = False

        if char == "/" and not in_type_annotation and _hosted_can_start_regex_literal(prev_kind, prev_text):
            index = _hosted_skip_regex_literal(source, index)
            prev_kind, prev_text = "literal", "/"
            continue
        if char in {"'", '"'}:
            index = _hosted_skip_quoted(source, index)
            prev_kind, prev_text = "literal", char
            continue
        if char == "`":
            index = _hosted_skip_template(source, index, allow_jsx=(allow_jsx and not in_type_annotation))
            prev_kind, prev_text = "literal", "`"
            continue
        if (
            allow_jsx
            and not in_type_annotation
            and char == "<"
            and _hosted_can_start_jsx_element(prev_kind, prev_text)
            and _hosted_looks_like_jsx_open_at_expr(source, index)
        ):
            index = _hosted_skip_jsx_element(source, index)
            prev_kind, prev_text = "literal", "<jsx>"
            continue

        at_statement_start = (
            not in_type_annotation
            and depth == 0
            and prev_text != "."
            and (prev_kind == "start" or prev_text in {";", "}"} or saw_newline)
        )
        if at_statement_start and _hosted_matches_keyword(source, index, "import"):
            parsed = _hosted_read_import_dependency(source, index)
            if parsed is not None:
                specifier, index = parsed
                if specifier is not None:
                    specifiers.append(specifier)
                prev_kind, prev_text = "punct", ";"
                in_var_header = False
                continue
        if at_statement_start and _hosted_matches_keyword(source, index, "export"):
            parsed = _hosted_read_reexport_dependency(source, index)
            if parsed is not None:
                specifier, index = parsed
                if specifier is not None:
                    specifiers.append(specifier)
                prev_kind, prev_text = "punct", ";"
                in_var_header = False
                continue
        if at_statement_start and allow_jsx:
            skipped_type_stmt = _hosted_try_skip_type_only_statement(source, index)
            if skipped_type_stmt is not None:
                index = skipped_type_stmt
                prev_kind, prev_text = "punct", ";"
                in_var_header = False
                continue

        if char == "=" and source[index + 1 : index + 2] == ">":
            if in_type_annotation:
                if depth == type_base_paren_depth + 1:
                    type_paren_has_arrow = True
                elif depth == type_base_paren_depth and type_angle_depth == 0:
                    if prev_text != ")" or type_paren_has_arrow:
                        in_type_annotation = False
                    type_paren_has_arrow = False
            index += 2
            prev_kind, prev_text = "punct", "=>"
            continue
        if char == "{":
            if in_type_annotation:
                if prev_text in _HOSTED_TYPE_BRACE_PREFIX:
                    index = _hosted_skip_balanced_braces(source, index, allow_jsx=False)
                    prev_kind, prev_text = "punct", "}"
                    continue
                in_type_annotation = False
            if prev_kind == "ident" and prev_text in {"as", "satisfies"}:
                index = _hosted_skip_balanced_braces(source, index, allow_jsx=False)
                prev_kind, prev_text = "punct", "}"
                continue
            child_is_class = pending_class_body
            pending_class_body = False
            index = _hosted_skip_balanced_braces(
                source,
                index,
                allow_jsx=allow_jsx,
                is_class_body=child_is_class,
            )
            prev_kind, prev_text = "punct", "}"
            continue
        if char in {"(", "["}:
            if in_type_annotation and depth == type_base_paren_depth:
                type_paren_has_arrow = False
            depth += 1
            if char == "(" and prev_kind == _HOSTED_FOR_KEYWORD_KIND:
                for_header_depths.append(depth)
            index += 1
            prev_kind, prev_text = "punct", char
            continue
        if char in {")", "]"}:
            if in_type_annotation and depth == type_base_paren_depth and type_angle_depth == 0:
                in_type_annotation = False
            if char == ")" and _hosted_closes_for_header(for_header_depths, depth):
                for_header_depths.pop()
            depth = max(0, depth - 1)
            index += 1
            prev_kind, prev_text = "punct", char
            continue
        if in_type_annotation:
            if depth == type_base_paren_depth:
                if char == "<":
                    type_angle_depth += 1
                    index += 1
                    prev_kind, prev_text = "punct", "<"
                    continue
                if char == ">" and type_angle_depth > 0:
                    type_angle_depth -= 1
                    index += 1
                    prev_kind, prev_text = "punct", ">"
                    continue
                if type_angle_depth == 0:
                    if char == "=" and source[index + 1 : index + 2] not in {"=", ">"}:
                        in_type_annotation = False
                        if depth == 0:
                            in_var_header = False
                        index += 1
                        prev_kind, prev_text = "punct", "="
                        continue
                    if char in {",", ";"}:
                        in_type_annotation = False
                        if char == ";" and depth == 0:
                            in_var_header = False
                        index += 1
                        prev_kind, prev_text = "punct", char
                        continue
        else:
            if char == "?" and _hosted_is_standalone_ternary_question(source, index):
                ternary_depth += 1
                index += 1
                prev_kind, prev_text = "punct", "?"
                continue
            if char == ":":
                should_enter_type = False
                if prev_text == "?":
                    should_enter_type = True
                elif ternary_depth > 0:
                    ternary_depth -= 1
                elif (in_var_header and depth == 0) or depth > 0 or prev_text == ")":
                    should_enter_type = True
                if should_enter_type:
                    in_type_annotation = True
                    type_base_paren_depth = depth
                    type_angle_depth = 0
                    type_paren_has_arrow = False
                index += 1
                prev_kind, prev_text = "punct", ":"
                continue
            if depth == 0:
                if char == ";":
                    in_var_header = False
                    pending_class_body = False
                elif char == "=" and source[index + 1 : index + 2] not in {"=", ">"}:
                    in_var_header = False
        if _hosted_is_identifier_start(char):
            ident = _hosted_read_identifier(source, index)
            assert ident is not None
            word, index = ident
            if not in_type_annotation and prev_text != ".":
                if depth == 0 and word in {"const", "let", "var"}:
                    in_var_header = True
                elif word == "class":
                    pending_class_body = True
            if word == "await" and prev_kind == _HOSTED_FOR_KEYWORD_KIND:
                # `for await (`: keep `for` as the previous token so the header is tracked.
                continue
            if word == "default" and prev_kind == "ident" and prev_text == "export":
                # `export default <jsx/>` / `export default /re/`: expression position.
                prev_kind = _HOSTED_EXPORT_DEFAULT_KIND
            else:
                prev_kind = _hosted_word_kind(
                    word, prev_kind, prev_text, _hosted_in_for_header(for_header_depths, depth)
                )
            prev_text = word
            continue
        if char.isdigit():
            index += 1
            while index < len(source) and (source[index].isalnum() or source[index] in {"_", "."}):
                index += 1
            prev_kind, prev_text = "literal", "0"
            continue
        index += 1
        prev_kind, prev_text = "punct", char
    return specifiers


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
    root = _plugin_root_from_meta(plugin_meta)
    if root is None:
        return []
    try:
        entry_path = entry_path.resolve()
        entry_path.relative_to(root)
    except (OSError, ValueError):
        return []

    dependencies: list[dict[str, str]] = []
    seen: set[Path] = set()
    visiting: list[Path] = []
    total_bytes = 0

    def hosted_path(path: Path) -> str:
        return path.relative_to(root).as_posix()

    def raise_dependency_cycle(path: Path) -> None:
        cycle_start = visiting.index(path)
        cycle = [hosted_path(item) for item in [*visiting[cycle_start:], path]]
        raise ServerDomainError(
            code="PLUGIN_UI_DEPENDENCY_CYCLE",
            message="Hosted UI dependencies contain a cycle",
            status_code=400,
            details={"cycle": cycle},
        )

    def read_source(path: Path, *, count_bytes: bool = True) -> str:
        nonlocal total_bytes
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise ServerDomainError(
                code="PLUGIN_UI_DEPENDENCY_READ_FAILED",
                message=f"Failed to read hosted UI dependency '{path.name}'",
                status_code=500,
                details={"path": str(path), "error_type": type(exc).__name__},
            ) from exc
        # The budget bounds the returned *dependency* payload. The entry's own
        # source is returned separately by the endpoint, so it must not count.
        if count_bytes:
            total_bytes += size
            if total_bytes > _HOSTED_TSX_DEPENDENCIES_MAX_BYTES:
                raise ServerDomainError(
                    code="PLUGIN_UI_DEPENDENCIES_TOO_LARGE",
                    message="Hosted UI dependencies are too large",
                    status_code=500,
                    details={"max_bytes": _HOSTED_TSX_DEPENDENCIES_MAX_BYTES},
                )
        try:
            return path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise ServerDomainError(
                code="PLUGIN_UI_DEPENDENCY_READ_FAILED",
                message=f"Failed to read hosted UI dependency '{path.name}'",
                status_code=500,
                details={"path": str(path), "error_type": type(exc).__name__},
            ) from exc

    def visit(path: Path, *, count_bytes: bool = True) -> str:
        source = read_source(path, count_bytes=count_bytes)
        allow_jsx = path.suffix.lower() in {".tsx", ".jsx"}
        visiting.append(path)
        try:
            try:
                specifiers = _hosted_tsx_relative_import_specifiers(source, allow_jsx=allow_jsx)
            except RecursionError as exc:
                # The lexical scanner recurses once per nested `{ ... }` / template /
                # JSX level; a pathologically nested module exhausts the Python
                # stack. Report it as a structured error (mirrors the frontend
                # "nested too deeply to scan" error in hostedTsxModule.mjs).
                raise ServerDomainError(
                    code="PLUGIN_UI_DEPENDENCY_TOO_DEEP",
                    message=f"Hosted UI module '{hosted_path(path)}' is nested too deeply to scan",
                    status_code=400,
                    details={"path": hosted_path(path)},
                ) from exc
            for specifier in specifiers:
                dependency_path = _resolve_hosted_tsx_relative_dependency(root, path, specifier)
                if dependency_path is None:
                    raise ServerDomainError(
                        code="PLUGIN_UI_DEPENDENCY_NOT_FOUND",
                        message=f"Hosted UI dependency '{specifier}' was not found",
                        status_code=404,
                        details={
                            "specifier": specifier,
                            "importer": hosted_path(path),
                        },
                    )
                if dependency_path in visiting:
                    raise_dependency_cycle(dependency_path)
                if dependency_path in seen:
                    continue
                if len(seen) >= _HOSTED_TSX_DEPENDENCIES_MAX_FILES:
                    raise ServerDomainError(
                        code="PLUGIN_UI_DEPENDENCIES_TOO_MANY",
                        message="Hosted UI declares too many dependencies",
                        status_code=500,
                        details={"max_files": _HOSTED_TSX_DEPENDENCIES_MAX_FILES},
                    )
                seen.add(dependency_path)
                dependency_source = visit(dependency_path)
                dependencies.append({
                    "path": hosted_path(dependency_path),
                    "source": dependency_source,
                })
        finally:
            visiting.pop()
        return source

    visit(entry_path, count_bytes=False)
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
