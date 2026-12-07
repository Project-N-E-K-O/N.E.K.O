"""N.E.K.O native Theme Package v2 encoding (stdlib only).

This module deliberately has no dependency on N.E.K.O internals.  Its mapping
mirrors the native package parser's public resource contract; the integration
test imports that parser to keep the two in sync.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import zipfile
from pathlib import PurePosixPath
from typing import Any, Callable

FORMAT = "neko-theme-package-v2"
RESOURCE_DIR = "assets/neko/ui"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")
MAX_BYTES = 8 * 1024 * 1024
MAX_ENTRIES = 300
MAX_UNCOMPRESSED = 24 * 1024 * 1024
MAX_IMAGE = 4 * 1024 * 1024
SAFE_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

# field -> CSS custom property consumed by the native stylesheet.
UI_FIELDS: dict[str, dict[str, str]] = {
    "chat": {
        "background": "--nts-chat-bg", "panel_background": "--nts-chat-panel-bg",
        "gradient": "--nts-chat-gradient", "panel_gradient": "--nts-chat-panel-gradient",
        "shell_radius": "--nts-shell-radius", "panel_radius": "--nts-chat-panel-radius",
        "corner_style": "--nts-corner-style", "top_fade": "--nts-chat-top-fade",
        "opacity": "--nts-chat-opacity", "blur": "--nts-chat-blur",
        "tint": "--nts-glass-tint", "shadow": "--nts-shadow", "image": "--nts-chat-bg-image",
        "image_fit": "--nts-chat-bg-fit", "image_position": "--nts-chat-bg-position",
        "image_repeat": "--nts-chat-bg-repeat", "image_brightness": "--nts-chat-bg-image-brightness",
        "glow_color": "--nts-panel-glow-color", "glow_strength": "--nts-panel-glow-strength",
        "glow_size": "--nts-panel-glow-size",
    },
    "composer": {
        "background": "--nts-input-bg", "text": "--nts-input-text",
        "border": "--nts-input-border", "placeholder": "--nts-input-placeholder",
        "radius": "--nts-radius",
    },
    "send": {"background": "--nts-send-bg", "text": "--nts-send-text"},
    "topbar": {"background": "--nts-topbar-bg", "text": "--nts-topbar-text"},
    "chrome": {"accent": "--nts-accent", "surface": "--nts-chrome-surface", "text": "--nts-chrome-ink"},
    "bubbles": {"radius": "--nts-bubble-radius", "veil": "--nts-bubble-veil"},
    "assistant-bubble": {
        "background": "--nts-ai-bubble-bg", "text": "--nts-ai-bubble-text",
        "gradient": "--nts-ai-bubble-gradient", "border": "--nts-ai-bubble-border",
        "border_width": "--nts-ai-bubble-border-width",
    },
    "user-bubble": {
        "background": "--nts-user-bubble-bg", "text": "--nts-user-bubble-text",
        "gradient": "--nts-user-bubble-gradient", "border": "--nts-user-bubble-border",
        "border_width": "--nts-user-bubble-border-width",
    },
    "tool-bubble": {"background": "--nts-tool-bubble-bg", "text": "--nts-tool-bubble-text"},
    "typography": {
        "family": "--nts-font-family", "size": "--nts-font-size",
        "line_height": "--nts-line-height",
    },
    "tool-button": {
        "background": "--nts-button-bg", "text": "--nts-button-text",
        "hover": "--nts-button-hover-bg",
    },
    "code": {"background": "--nts-code-bg", "text": "--nts-code-text"},
    "status": {"background": "--nts-status-bg", "text": "--nts-status-text"},
    "chip": {"background": "--nts-chip-bg", "text": "--nts-chip-text"},
    "attachment": {"background": "--nts-image-bg", "radius": "--nts-card-radius"},
    "panel": {
        "background": "--nts-panel-bg", "text": "--nts-panel-text",
        "muted_text": "--nts-panel-text-sub", "separator": "--nts-panel-border",
        "border": "--nts-panel-border-color", "border_width": "--nts-panel-border-width",
    },
    "popover": {
        "background": "--nts-popover-bg", "text": "--nts-popover-text",
        "border": "--nts-popover-border", "radius": "--nts-popover-radius",
    },
    "recommendation": {
        "background": "--nts-rec-bg", "text": "--nts-rec-text",
        "border": "--nts-rec-border", "radius": "--nts-rec-radius",
    },
    "dialog": {
        "background": "--nts-modal-bg", "text": "--nts-modal-text",
        "overlay": "--nts-overlay-bg", "radius": "--nts-modal-radius",
    },
    "message": {
        "link": "--nts-link", "highlight": "--nts-highlight",
        "text_gradient": "--nts-text-gradient", "accent_background": "--nts-accent-bg",
    },
    "scrollbar": {"thumb": "--nts-scrollbar-thumb", "track": "--nts-scrollbar-track"},
    "glass": {
        "panel_tint": "--nts-panel-glass-tint", "highlight": "--nts-glass-highlight",
        "rim": "--nts-glass-rim", "bubble_tint": "--nts-bubble-glass-tint",
        "filter": "--nts-glass-filter", "glow_pulse": "--nts-panel-glow-pulse",
        "glow_period": "--nts-panel-glow-speed", "corner_glow": "--nts-panel-corner-glow",
        "edge_gradient": "--nts-panel-edge-gradient", "sheen": "--nts-panel-sheen",
        "inner_glow": "--nts-panel-inner-glow", "lens": "--nts-glass-lens",
        "thickness": "--nts-glass-thickness", "dispersion": "--nts-glass-dispersion",
        "panel_blur": "--nts-panel-glass-blur", "bubble_filter": "--nts-bubble-glass-filter",
        "sweep": "--nts-glass-sheen", "noise": "--nts-glass-noise",
        "specular": "--nts-glass-specular", "ambient": "--nts-ambient-glow",
        "caustic": "--nts-glass-caustic",
    },
}
TOKEN_TO_FIELD = {
    token: (resource, field)
    for resource, fields in UI_FIELDS.items()
    for field, token in fields.items()
}


def _load_image(value: Any, loader: Callable[[str], bytes | None]) -> tuple[str | None, bytes | None]:
    if not isinstance(value, str):
        return None, None
    match = re.search(r'url\(\s*["\']?(data:image/[^"\')]+)["\']?\s*\)', value, re.I)
    if not match and value.lstrip().lower().startswith("data:image/"):
        match = re.fullmatch(r"(data:image/[^,]+,[A-Za-z0-9+/=\s]+)", value.strip(), re.I)
    if match:
        source = match.group(1)
        header, _, payload = source.partition(",")
        mime = header[5:].split(";", 1)[0].lower()
        suffix = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}.get(mime)
        if not suffix:
            raise ValueError("背景图 data URL 的 MIME 不受支持")
        raw = base64.b64decode(payload, validate=True)
        if len(raw) > MAX_IMAGE:
            raise ValueError("背景图超过 4 MiB 上限")
        return None, raw
    basename = value.replace("\\", "/").rsplit("/", 1)[-1]
    if not basename or not basename.lower().endswith(IMAGE_SUFFIXES):
        return None, None
    raw = loader(basename)
    if raw is None:
        return None, None
    if len(raw) > MAX_IMAGE:
        raise ValueError("背景图超过 4 MiB 上限")
    return basename, raw


def _image_suffix(payload: bytes) -> str:
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if payload.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if payload.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if payload.startswith(b"RIFF") and payload[8:12] == b"WEBP":
        return ".webp"
    raise ValueError("不支持的图片内容")


def _native_value(token: str, value: str) -> str | None:
    """Translate studio-only CSS conveniences to the native package subset."""
    value = value.strip()
    if len(value) > 256:
        return None
    if token in {"--nts-chat-gradient", "--nts-chat-panel-gradient",
                 "--nts-ai-bubble-gradient", "--nts-user-bubble-gradient",
                 "--nts-text-gradient"} and value.lower().startswith("radial-gradient("):
        # The native parser accepts linear gradients only. Preserve the stops in
        # a deterministic vertical gradient instead of emitting an invalid file.
        body = value[value.find("(") + 1:value.rfind(")")]
        value = f"linear-gradient(180deg, {body})"
    if token in {"--nts-glass-filter", "--nts-bubble-glass-filter"}:
        if value == "none":
            return value
        terms = []
        for term in value.split():
            match = re.fullmatch(r"([a-z-]+)\(([0-9.]+)(px|%)\)", term)
            if not match:
                continue
            name, number, unit = match.groups()
            if name not in {"blur", "saturate", "brightness", "contrast"}:
                continue
            maximum = 24 if name == "blur" else 400
            amount = min(float(number), maximum)
            rendered = str(int(amount)) if amount.is_integer() else str(amount)
            terms.append(f"{name}({rendered}{unit})")
        return " ".join(terms) if terms else "none"
    if token in {"--nts-chat-blur", "--nts-panel-glass-blur"}:
        match = re.fullmatch(r"blur\(\s*([0-9.]+)px\s*\)", value)
        if match:
            amount = min(float(match.group(1)), 24)
            rendered = str(int(amount)) if amount.is_integer() else str(amount)
            return f"blur({rendered}px)"
    return value


def encode_package(
    theme: dict[str, Any],
    *,
    image_loader: Callable[[str], bytes | None],
    package_id: str = "",
    author: str = "N.E.K.O Theme Studio",
    description: str = "",
    version: str = "1.0.0",
) -> dict[str, Any]:
    """Return the UI's portable native-package download contract."""
    light = dict(theme.get("vars") or {})
    dark = dict(theme.get("dark_vars") or {})
    resources: dict[str, dict[str, dict[str, str]]] = {}
    images: dict[str, bytes] = {}
    for resource, fields in UI_FIELDS.items():
        modes: dict[str, dict[str, str]] = {"light": {}, "dark": {}}
        for field, token in fields.items():
            for mode, values in (("light", light), ("dark", dark)):
                value = values.get(token)
                if not isinstance(value, str) or not value.strip():
                    continue
                if token == "--nts-chat-bg-image":
                    name, payload = _load_image(value, image_loader)
                    if payload is None:
                        continue
                    suffix = _image_suffix(payload)
                    name = name or f"background-{hashlib.sha256(payload).hexdigest()[:16]}{suffix}"
                    if not name.lower().endswith(suffix):
                        name = str(PurePosixPath(name).with_suffix(suffix))
                    images[name] = payload
                    modes[mode][field] = f"images/{name}"
                else:
                    native = _native_value(token, value)
                    if native is not None:
                        modes[mode][field] = native
        if modes["light"] or modes["dark"]:
            resources[resource] = modes

    slug_source = package_id or theme.get("name") or "theme"
    slug = re.sub(r"[^a-z0-9_-]+", "-", str(slug_source).strip().lower()).strip("-") or "theme"
    manifest = {
        "format_version": 2,
        "id": f"neko-theme-studio-{slug}"[:64],
        "name": str(theme.get("name") or "Theme")[:80],
        "author": str(author)[:80],
        "version": str(version)[:32],
        "description": str(description or "Created with N.E.K.O Theme Studio")[:500],
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for resource, modes in sorted(resources.items()):
            if not SAFE_NAME.match(resource):
                raise ValueError(f"非法资源名：{resource}")
            archive.writestr(
                f"{RESOURCE_DIR}/{resource}.json",
                json.dumps(modes, ensure_ascii=False, separators=(",", ":")),
            )
        for name, payload in sorted(images.items()):
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", name) or not name.lower().endswith(IMAGE_SUFFIXES):
                raise ValueError(f"非法图片名：{name}")
            archive.writestr(f"images/{name}", payload)
    payload = buffer.getvalue()
    if len(payload) > MAX_BYTES:
        raise ValueError("原生主题包超过 8 MiB 上限")
    return {
        "filename": f"{slug}.neko-theme", "package_b64": base64.b64encode(payload).decode("ascii"),
        "sha256": hashlib.sha256(payload).hexdigest(), "size": len(payload),
        "format": FORMAT, "requires_native_import": True,
    }


def decode_package(data: bytes | str) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Read a native v2 package into a portable studio palette."""
    if isinstance(data, str):
        try:
            data = base64.b64decode(data, validate=True)
        except ValueError as exc:
            raise ValueError("原生主题包不是合法 Base64") from exc
    if len(data) > MAX_BYTES:
        raise ValueError("原生主题包超过 8 MiB 上限")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError("不是有效的 ZIP 主题包") from exc
    light: dict[str, str] = {}
    dark: dict[str, str] = {}
    images: dict[str, bytes] = {}
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ENTRIES:
            raise ValueError("主题包条目过多")
        if sum(info.file_size for info in infos) > MAX_UNCOMPRESSED:
            raise ValueError("主题包解压后过大")
        entries: dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in PurePosixPath(name).parts or ":" in name:
                raise ValueError(f"主题包含非法路径：{name}")
            if name in entries:
                raise ValueError(f"主题包有重复文件：{name}")
            entries[name] = info
        try:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        except KeyError as exc:
            raise ValueError("主题包缺少 manifest.json") from exc
        if manifest.get("format_version") != 2:
            raise ValueError("只支持 format_version=2 的原生主题包")
        for name, info in entries.items():
            if name.startswith("images/"):
                basename = name.rsplit("/", 1)[-1]
                if not basename.lower().endswith(IMAGE_SUFFIXES):
                    continue
                payload = archive.read(info)
                if len(payload) > MAX_IMAGE:
                    raise ValueError("主题图片超过 4 MiB 上限")
                images[basename] = payload
            elif name.startswith(f"{RESOURCE_DIR}/") and name.endswith(".json"):
                resource = name[len(RESOURCE_DIR) + 1:-5]
                if resource not in UI_FIELDS:
                    continue
                doc = json.loads(archive.read(info).decode("utf-8"))
                for mode, target in (("light", light), ("dark", dark)):
                    values = doc.get(mode) if isinstance(doc, dict) else None
                    if not isinstance(values, dict):
                        continue
                    for field, token in UI_FIELDS[resource].items():
                        value = values.get(field)
                        if isinstance(value, str) and value.strip():
                            target[token] = value.strip()
    return {
        "schema": 1, "name": str(manifest.get("name") or "Imported theme"),
        "author": str(manifest.get("author") or ""),
        "description": str(manifest.get("description") or ""),
        "vars": light, "dark_vars": dark,
    }, images
