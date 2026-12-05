from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from plugin._types.models import PluginUiSurface, PluginUiWarning
from plugin.utils import parse_bool_config

SURFACE_KINDS = {"panel", "guide", "docs"}
SURFACE_MODES = {"static", "hosted-tsx", "markdown", "service", "auto"}
OPEN_IN_VALUES = {"iframe", "new_tab", "same_tab"}
PERMISSIONS = {
    "state:read",
    "config:read",
    "config:write",
    "action:call",
    "file:download",
    "document:parse",
    "logs:read",
    "runs:read",
}


def default_permissions(kind: str) -> list[str]:
    if kind in {"guide", "docs"}:
        return ["state:read"]
    return ["state:read", "config:read", "action:call"]


def normalize_warnings(raw_warnings: object) -> list[dict[str, object]]:
    if not isinstance(raw_warnings, list):
        return []

    warnings: list[dict[str, object]] = []
    for index, raw_warning in enumerate(raw_warnings):
        if not isinstance(raw_warning, Mapping):
            continue
        path = raw_warning.get("path")
        code = raw_warning.get("code")
        message = raw_warning.get("message")
        warnings.append(
            PluginUiWarning(
                path=path if isinstance(path, str) and path else f"plugin.ui.warnings[{index}]",
                code=code if isinstance(code, str) and code else "ui_manifest_warning",
                message=message if isinstance(message, str) and message else "UI manifest warning",
            ).model_dump()
        )
    return warnings


def normalize_plugin_ui_manifest(conf: Mapping[str, Any], *, plugin_id: str = "") -> dict[str, Any] | None:
    plugin_section = conf.get("plugin")
    if not isinstance(plugin_section, Mapping):
        return None

    ui_section = plugin_section.get("ui")
    if not isinstance(ui_section, Mapping):
        if ui_section is None:
            return None
        return {
            "enabled": False,
            "warnings": [{
                "path": "plugin.ui",
                "code": "invalid_ui_shape",
                "message": f"plugin.ui must be a table, got {type(ui_section).__name__}.",
            }],
        }

    result: dict[str, Any] = {
        "enabled": parse_bool_config(ui_section.get("enabled"), default=True),
    }
    if "expose_legacy_static_panel" in ui_section:
        result["expose_legacy_static_panel"] = parse_bool_config(
            ui_section.get("expose_legacy_static_panel"),
            default=True,
        )
    warnings: list[dict[str, str]] = []

    for kind in ("panel", "guide", "docs"):
        raw_items = ui_section.get(kind)
        if raw_items is None:
            continue
        if isinstance(raw_items, Mapping):
            raw_items = [raw_items]
        if not isinstance(raw_items, list):
            warnings.append({
                "path": f"plugin.ui.{kind}",
                "code": "invalid_surface_list",
                "message": f"Expected array of tables for {kind}, got {type(raw_items).__name__}.",
            })
            continue

        items: list[dict[str, Any]] = []
        for index, raw_surface in enumerate(raw_items):
            normalized, surface_warnings = normalize_manifest_surface(
                raw_surface,
                kind=kind,
                index=index,
                plugin_id=plugin_id,
            )
            warnings.extend(surface_warnings)
            if normalized is not None:
                items.append(normalized)
        if items:
            result[kind] = items

    if warnings:
        result["warnings"] = warnings
    return result


def normalize_manifest_surface(
    raw_surface: object,
    *,
    kind: str,
    index: int,
    plugin_id: str = "",
) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    path = f"plugin.ui.{kind}[{index}]"
    warnings: list[dict[str, str]] = []

    def add_warning(field: str, code: str, message: str) -> None:
        warnings.append({
            "path": f"{path}.{field}" if field else path,
            "code": code,
            "message": message,
        })

    if not isinstance(raw_surface, Mapping):
        return None, [{
            "path": path,
            "code": "invalid_surface_shape",
            "message": f"Surface item must be a table, got {type(raw_surface).__name__}.",
        }]

    entry = raw_surface.get("entry")
    inferred_id = "main"
    if isinstance(entry, str) and entry.strip():
        stem = Path(entry.strip()).stem.strip()
        if stem and stem not in {"index", "panel", "main"}:
            inferred_id = stem
    surface_id = raw_surface.get("id")
    if not isinstance(surface_id, str) or not surface_id.strip():
        if surface_id is not None:
            add_warning("id", "invalid_id", f"Surface id must be a non-empty string; using '{inferred_id}'.")
        surface_id = inferred_id

    mode = raw_surface.get("mode")
    if not isinstance(mode, str) or not mode.strip():
        if mode is not None:
            add_warning("mode", "invalid_mode", "Surface mode must be a string; inferring from entry.")
        mode = infer_mode_from_entry(entry)
    elif mode.strip().lower() not in SURFACE_MODES:
        add_warning(
            "mode",
            "unsupported_mode",
            f"Unsupported mode '{mode}'. Use static, hosted-tsx, markdown, service, or auto; using static.",
        )
        mode = "static"
    mode = mode.strip().lower()

    if mode == "service":
        if kind != "panel":
            return None, [{
                "path": path,
                "code": "service_mode_panel_only",
                "message": f"Surface '{surface_id}' uses mode='service', which is supported for panels only.",
            }]
        if entry is not None and not isinstance(entry, str):
            return None, [{
                "path": f"{path}.entry",
                "code": "invalid_service_entry",
                "message": f"Surface '{surface_id}' entry must be a relative route path when mode is service.",
            }]
        normalized_service_entry = normalize_service_entry_path(entry)
        if normalized_service_entry is None:
            return None, [{
                "path": f"{path}.entry",
                "code": "invalid_service_entry",
                "message": f"Surface '{surface_id}' has invalid service path '{entry}'.",
            }]
        entry = normalized_service_entry
    elif mode != "auto" and (not isinstance(entry, str) or not entry.strip()):
        return None, [{
            "path": f"{path}.entry",
            "code": "missing_entry",
            "message": f"Surface '{surface_id}' must define entry when mode is {mode}.",
        }]

    open_in = raw_surface.get("open_in")
    if isinstance(open_in, str) and open_in.strip().lower() in OPEN_IN_VALUES:
        open_in_value: str | None = open_in.strip().lower()
    else:
        if open_in is not None:
            add_warning("open_in", "invalid_open_in", "open_in must be iframe, new_tab, or same_tab; using default.")
        open_in_value = "iframe" if mode in {"static", "service"} else None

    permissions = raw_surface.get("permissions")
    if isinstance(permissions, list):
        normalized_permissions: list[str] = []
        for perm_index, item in enumerate(permissions):
            if not isinstance(item, str) or not item.strip():
                add_warning(f"permissions[{perm_index}]", "invalid_permission", "Permission must be a non-empty string.")
                continue
            permission = item.strip()
            if permission not in PERMISSIONS:
                add_warning(f"permissions[{perm_index}]", "unknown_permission", f"Unknown permission '{permission}'.")
                continue
            normalized_permissions.append(permission)
    elif permissions is None:
        normalized_permissions = default_permissions(kind)
    else:
        add_warning("permissions", "invalid_permissions", "permissions must be an array of strings; using no permissions.")
        normalized_permissions = []

    normalized: dict[str, Any] = {
        "id": surface_id.strip(),
        "kind": kind,
        "mode": mode,
        "permissions": normalized_permissions,
    }
    title = raw_surface.get("title")
    if isinstance(title, str) and title.strip():
        normalized["title"] = title.strip()
    elif isinstance(title, Mapping):
        normalized["title"] = dict(title)
    if isinstance(entry, str) and entry.strip():
        normalized["entry"] = entry.strip()
    if open_in_value:
        normalized["open_in"] = open_in_value
    if isinstance(raw_surface.get("context"), str) and raw_surface["context"].strip():
        normalized["context"] = raw_surface["context"].strip()
    elif kind in {"panel", "guide"}:
        normalized["context"] = surface_id.strip()
    return normalized, warnings


def infer_mode_from_entry(entry: object) -> str:
    if not isinstance(entry, str) or not entry.strip():
        return "auto"
    suffix = Path(entry.strip()).suffix.lower()
    if suffix in {".tsx", ".jsx"}:
        return "hosted-tsx"
    if suffix in {".md", ".mdx"}:
        return "markdown"
    if suffix in {".html", ".htm"}:
        return "static"
    return "static"


def resolve_surface_entry_path(plugin_meta: Mapping[str, object], entry: str) -> Path | None:
    config_path_obj = plugin_meta.get("config_path")
    if not isinstance(config_path_obj, str) or not config_path_obj:
        return None
    try:
        root = Path(config_path_obj).parent.resolve()
        candidate = (root / entry).resolve()
        candidate.relative_to(root)
        return candidate
    except Exception:
        return None


def _surface_locale_candidates(locale: str | None) -> list[str]:
    """Build locale fallback chain for picking translated surface files.

    Convention: the unsuffixed `<entry>` file (no locale tag) is treated as
    NEKO's default-locale (zh-CN) source, so `zh-CN` / `zh` callers return an
    empty candidate list and `resolve_localized_surface_entry_path` falls
    straight through to the default file. For other locales the order is:
      exact → primary subtag → zh-CN (for other zh-* variants only) → en.
    """
    if not locale:
        return []
    raw = str(locale).strip()
    if not raw:
        return []
    lower = raw.lower()
    if lower in {"zh", "zh-cn"}:
        return []

    candidates: list[str] = []

    def add(value: str | None) -> None:
        if value and value not in candidates:
            candidates.append(value)

    add(raw)
    if "-" in raw:
        add(raw.split("-", 1)[0])
    if lower.startswith("zh-"):
        add("zh-CN")
    add("en")
    return candidates


def resolve_localized_surface_entry_path(
    plugin_meta: Mapping[str, object],
    entry: str,
    locale: str | None = None,
) -> tuple[Path | None, str | None]:
    """Pick the best translated surface file for the requested locale.

    Looks for sibling files named `<stem>.<locale>.<ext>` next to `<entry>`,
    walking the fallback chain from `_surface_locale_candidates`. Returns
    `(path, hit_locale)`; `hit_locale` is `None` when the unsuffixed default
    file is used. Path traversal is rejected by reusing the same root check
    as `resolve_surface_entry_path`.
    """
    base_path = resolve_surface_entry_path(plugin_meta, entry)
    if base_path is None:
        return None, None

    config_path_obj = plugin_meta.get("config_path")
    if not isinstance(config_path_obj, str) or not config_path_obj:
        return base_path if base_path.is_file() else None, None

    try:
        root = Path(config_path_obj).parent.resolve()
    except Exception:
        return base_path if base_path.is_file() else None, None

    stem = base_path.stem
    suffix = base_path.suffix
    parent = base_path.parent

    for cand in _surface_locale_candidates(locale):
        localized = parent / f"{stem}.{cand}{suffix}"
        try:
            resolved = localized.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError):
            continue
        if resolved.is_file():
            return resolved, cand

    if base_path.is_file():
        return base_path, None
    return None, None


def static_surface_url(plugin_id: str, mode: str, entry: str) -> str | None:
    if mode == "service":
        return service_surface_url(plugin_id, entry)
    if mode != "static":
        return None
    normalized_entry = entry.strip().replace("\\", "/").lstrip("/")
    if normalized_entry == "static/index.html":
        return f"/plugin/{plugin_id}/ui/"
    if normalized_entry.startswith("static/"):
        rel = normalized_entry.removeprefix("static/")
        return f"/plugin/{plugin_id}/ui/{rel}"
    return None


def normalize_service_entry_path(entry: object = None) -> str | None:
    """Normalize a ``mode = "service"`` entry route path (default ``"/"``)."""
    if entry is None:
        return "/"
    if not isinstance(entry, str):
        return None
    text = entry.strip()
    if not text or text == "/":
        return "/"
    if "://" in text or "\\" in text or "?" in text or "#" in text:
        return None
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        return None
    trailing = "/" if text.endswith("/") else ""
    body = text.removeprefix("/")
    if trailing:
        body = body[:-1]
    if not body:
        return None if text.startswith("//") else "/"
    segments = body.split("/")
    for seg in segments:
        decoded = unquote(seg)
        if (
            seg in ("", ".", "..")
            or decoded in ("", ".", "..")
            or "/" in decoded
            or "\\" in decoded
            or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in decoded)
        ):
            return None
    return "/" + "/".join(segments) + trailing


def service_surface_url(plugin_id: str, entry: object = None) -> str | None:
    """Build the host reverse-proxy URL for a ``mode = "service"`` surface."""
    normalized = normalize_service_entry_path(entry)
    if normalized is None:
        return None
    base = f"/plugin/{quote(plugin_id, safe='')}/service"
    if normalized == "/":
        return f"{base}/"
    trailing = "/" if normalized.endswith("/") else ""
    encoded_segments = "/".join(
        quote(unquote(seg), safe="-._~!$&'()*+,;=:@")
        for seg in normalized.strip("/").split("/")
        if seg
    )
    return f"{base}/{encoded_segments}{trailing}" if encoded_segments else f"{base}/"


def _sanitize_json_key(key: Any) -> str:
    if isinstance(key, str):
        return key
    if key is None:
        return "null"
    if isinstance(key, bool):
        return "true" if key else "false"
    return str(key)


def sanitize_json_value(value: Any) -> Any:
    """Replace non-finite floats with None recursively so allow_nan=False succeeds."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {
            _sanitize_json_key(k): sanitize_json_value(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_json_value(item) for item in value]
    return value
