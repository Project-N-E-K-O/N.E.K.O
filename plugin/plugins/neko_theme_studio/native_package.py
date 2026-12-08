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
        "background": "--nts-chat-bg",
        "panel_background": "--nts-chat-panel-bg",
        "gradient": "--nts-chat-gradient",
        "panel_gradient": "--nts-chat-panel-gradient",
        "shell_radius": "--nts-shell-radius",
        "panel_radius": "--nts-chat-panel-radius",
        "corner_style": "--nts-corner-style",
        "top_fade": "--nts-chat-top-fade",
        "opacity": "--nts-chat-opacity",
        "blur": "--nts-chat-blur",
        "tint": "--nts-glass-tint",
        "shadow": "--nts-shadow",
        "image": "--nts-chat-bg-image",
        "image_fit": "--nts-chat-bg-fit",
        "image_position": "--nts-chat-bg-position",
        "image_repeat": "--nts-chat-bg-repeat",
        "image_brightness": "--nts-chat-bg-image-brightness",
        "glow_color": "--nts-panel-glow-color",
        "glow_strength": "--nts-panel-glow-strength",
        "glow_size": "--nts-panel-glow-size",
    },
    "composer": {
        "background": "--nts-input-bg",
        "text": "--nts-input-text",
        "border": "--nts-input-border",
        "placeholder": "--nts-input-placeholder",
        "radius": "--nts-radius",
    },
    "send": {"background": "--nts-send-bg", "text": "--nts-send-text"},
    "topbar": {"background": "--nts-topbar-bg", "text": "--nts-topbar-text"},
    "chrome": {"accent": "--nts-accent", "surface": "--nts-chrome-surface", "text": "--nts-chrome-ink"},
    "bubbles": {"radius": "--nts-bubble-radius", "veil": "--nts-bubble-veil"},
    "assistant-bubble": {
        "background": "--nts-ai-bubble-bg",
        "text": "--nts-ai-bubble-text",
        "gradient": "--nts-ai-bubble-gradient",
        "border": "--nts-ai-bubble-border",
        "border_width": "--nts-ai-bubble-border-width",
    },
    "user-bubble": {
        "background": "--nts-user-bubble-bg",
        "text": "--nts-user-bubble-text",
        "gradient": "--nts-user-bubble-gradient",
        "border": "--nts-user-bubble-border",
        "border_width": "--nts-user-bubble-border-width",
    },
    "tool-bubble": {"background": "--nts-tool-bubble-bg", "text": "--nts-tool-bubble-text"},
    "typography": {
        "family": "--nts-font-family",
        "size": "--nts-font-size",
        "line_height": "--nts-line-height",
    },
    "tool-button": {
        "background": "--nts-button-bg",
        "text": "--nts-button-text",
        "hover": "--nts-button-hover-bg",
    },
    "code": {"background": "--nts-code-bg", "text": "--nts-code-text"},
    "status": {"background": "--nts-status-bg", "text": "--nts-status-text"},
    "chip": {"background": "--nts-chip-bg", "text": "--nts-chip-text"},
    "attachment": {"background": "--nts-image-bg", "radius": "--nts-card-radius"},
    "panel": {
        "background": "--nts-panel-bg",
        "text": "--nts-panel-text",
        "muted_text": "--nts-panel-text-sub",
        "separator": "--nts-panel-border",
        "border": "--nts-panel-border-color",
        "border_width": "--nts-panel-border-width",
    },
    "popover": {
        "background": "--nts-popover-bg",
        "text": "--nts-popover-text",
        "border": "--nts-popover-border",
        "radius": "--nts-popover-radius",
    },
    "recommendation": {
        "background": "--nts-rec-bg",
        "text": "--nts-rec-text",
        "border": "--nts-rec-border",
        "radius": "--nts-rec-radius",
    },
    "dialog": {
        "background": "--nts-modal-bg",
        "text": "--nts-modal-text",
        "overlay": "--nts-overlay-bg",
        "radius": "--nts-modal-radius",
    },
    "message": {
        "link": "--nts-link",
        "highlight": "--nts-highlight",
        "text_gradient": "--nts-text-gradient",
        "accent_background": "--nts-accent-bg",
    },
    "scrollbar": {"thumb": "--nts-scrollbar-thumb", "track": "--nts-scrollbar-track"},
    "glass": {
        "panel_tint": "--nts-panel-glass-tint",
        "highlight": "--nts-glass-highlight",
        "rim": "--nts-glass-rim",
        "bubble_tint": "--nts-bubble-glass-tint",
        "filter": "--nts-glass-filter",
        "glow_pulse": "--nts-panel-glow-pulse",
        "glow_period": "--nts-panel-glow-speed",
        "corner_glow": "--nts-panel-corner-glow",
        "edge_gradient": "--nts-panel-edge-gradient",
        "sheen": "--nts-panel-sheen",
        "inner_glow": "--nts-panel-inner-glow",
        "lens": "--nts-glass-lens",
        "thickness": "--nts-glass-thickness",
        "dispersion": "--nts-glass-dispersion",
        "panel_blur": "--nts-panel-glass-blur",
        "bubble_filter": "--nts-bubble-glass-filter",
        "sweep": "--nts-glass-sheen",
        "noise": "--nts-glass-noise",
        "specular": "--nts-glass-specular",
        "ambient": "--nts-ambient-glow",
        "caustic": "--nts-glass-caustic",
    },
}
TOKEN_TO_FIELD = {token: (resource, field) for resource, fields in UI_FIELDS.items() for field, token in fields.items()}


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


_NATIVE_NUMBER = r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
_LENGTH_TOKENS = frozenset(
    {
        "--nts-bubble-radius",
        "--nts-shell-radius",
        "--nts-chat-panel-radius",
        "--nts-radius",
        "--nts-ai-bubble-border-width",
        "--nts-user-bubble-border-width",
        "--nts-panel-glow-size",
        "--nts-panel-border-width",
        "--nts-card-radius",
        "--nts-popover-radius",
        "--nts-modal-radius",
        "--nts-rec-radius",
    }
)
_RATIO_TOKENS = frozenset(
    {
        "--nts-chat-opacity",
        "--nts-chat-top-fade",
        "--nts-chat-bg-image-brightness",
        "--nts-panel-glow-strength",
        "--nts-panel-corner-glow",
        "--nts-panel-sheen",
        "--nts-panel-edge-gradient",
        "--nts-panel-inner-glow",
        "--nts-glass-lens",
        "--nts-glass-thickness",
        "--nts-glass-dispersion",
        "--nts-glass-sheen",
        "--nts-glass-noise",
        "--nts-glass-specular",
        "--nts-ambient-glow",
        "--nts-glass-caustic",
        "--nts-panel-glow-pulse",
    }
)
_GRADIENT_TOKENS = frozenset(
    {
        "--nts-chat-gradient",
        "--nts-chat-panel-gradient",
        "--nts-ai-bubble-gradient",
        "--nts-user-bubble-gradient",
        "--nts-text-gradient",
    }
)
_FILTER_TOKENS = frozenset({"--nts-glass-filter", "--nts-bubble-glass-filter"})
_BLUR_TOKENS = frozenset({"--nts-chat-blur", "--nts-panel-glass-blur"})
_CHOICE_VALUES = {
    "--nts-chat-bg-fit": {"cover", "contain"},
    "--nts-chat-bg-position": {"center", "top", "bottom", "left", "right"},
    "--nts-chat-bg-repeat": {"no-repeat", "repeat", "repeat-x", "repeat-y"},
    "--nts-corner-style": {"round", "continuous"},
}
_COLOR_FIELDS = frozenset(
    {
        "background",
        "panel_background",
        "text",
        "border",
        "accent",
        "surface",
        "ink",
        "tint",
        "glow_color",
        "placeholder",
        "hover",
        "link",
        "highlight",
        "accent_background",
        "thumb",
        "track",
        "panel_tint",
        "rim",
        "bubble_tint",
        "overlay",
        "muted_text",
        "separator",
    }
)


def _number_text(amount: float) -> str:
    """Render a finite number in the native parser's non-exponent grammar."""
    rendered = f"{amount:.6f}".rstrip("0").rstrip(".")
    return "0" if rendered in {"", "-0"} else rendered


def _split_top_level(value: str, separator: str) -> list[str]:
    parts: list[str] = []
    start = depth = 0
    for index, character in enumerate(value):
        if character == "(":
            depth += 1
        elif character == ")":
            depth -= 1
        elif character == separator and depth == 0:
            parts.append(value[start:index])
            start = index + 1
    parts.append(value[start:])
    return parts


def _native_color(value: str) -> bool:
    if value == "transparent" or re.fullmatch(
        r"#(?:[0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})",
        value,
        re.I,
    ):
        return True
    match = re.fullmatch(r"(rgba?|hsla?)\(([0-9.,%\s+-]+)\)", value)
    if not match:
        return False
    function, arguments = match.groups()
    parts = [part.strip() for part in arguments.split(",")]
    if len(parts) != len(function):
        return False
    if function.startswith("rgb") and len({part.endswith("%") for part in parts[:3]}) != 1:
        return False
    for index, part in enumerate(parts):
        percent = part.endswith("%")
        raw = part.removesuffix("%")
        if not re.fullmatch(_NATIVE_NUMBER, raw):
            return False
        if index == 3:
            maximum = 100 if percent else 1
        elif function.startswith("hsl"):
            if percent != (index > 0):
                return False
            maximum = 100 if percent else 360
        else:
            maximum = 100 if percent else 255
        if float(raw) > maximum:
            return False
    return True


def _native_length(value: str, maximum: float) -> str | None:
    match = re.fullmatch(rf"(-?{_NATIVE_NUMBER})(px|rem|em)?", value, re.I)
    if not match:
        return None
    amount = float(match.group(1))
    if (match.group(2) or "").lower() in {"rem", "em"}:
        amount *= 16
    return _number_text(min(max(amount, 0), maximum)) + "px"


def _native_shadow(value: str) -> str:
    if value == "none":
        return value
    layers = _split_top_level(value, ",")
    if len(layers) > 4:
        raise ValueError("--nts-shadow: native packages accept at most four layers")
    rendered_layers = []
    for layer in layers:
        lengths = 0
        decorations: set[str] = set()
        rendered = []
        for part in re.split(r"\s+(?![^()]*\))", layer.strip()):
            if part == "0":
                rendered.append("0")
                lengths += 1
                continue
            match = re.fullmatch(rf"(-?{_NATIVE_NUMBER})(px|rem|em)", part, re.I)
            if match:
                amount = float(match.group(1)) * (16 if match.group(2).lower() in {"rem", "em"} else 1)
                amount = min(abs(amount), 96)
                if lengths == 2:
                    amount = max(amount, 0)
                rendered.append(_number_text(amount) + "px")
                lengths += 1
                continue
            if part == "inset" and "inset" not in decorations:
                rendered.append(part)
                decorations.add("inset")
                continue
            if _native_color(part) and "color" not in decorations:
                rendered.append(part)
                decorations.add("color")
                continue
            raise ValueError(f"--nts-shadow: unsupported native value {part!r}")
        if not 2 <= lengths <= 4:
            raise ValueError("--nts-shadow: native shadows need two to four lengths")
        rendered_layers.append(" ".join(rendered))
    return ", ".join(rendered_layers)


def _native_value(token: str, value: str) -> str | None:
    """Translate studio conveniences, or reject values the host cannot parse."""
    value = value.strip()
    if len(value) > 256:
        raise ValueError(f"{token}: native package values are limited to 256 characters")
    if not value:
        return None
    if value.lower() in {"inherit", "initial", "revert", "revert-layer", "unset"}:
        raise ValueError(f"{token}: {value!r} is not a portable native value")

    if token in _GRADIENT_TOKENS:
        if value == "none":
            return value
        if not value.startswith("linear-gradient(") or not value.endswith(")"):
            raise ValueError(f"{token}: native packages accept linear gradients only")
        stops = _split_top_level(value[len("linear-gradient(") : -1], ",")
        if stops and stops[0].strip().endswith("deg"):
            angle = stops.pop(0).strip().removesuffix("deg")
            if not re.fullmatch(_NATIVE_NUMBER, angle) or float(angle) > 360:
                raise ValueError(f"{token}: invalid native gradient angle")
        if not 2 <= len(stops) <= 8:
            raise ValueError(f"{token}: native gradients need two to eight stops")
        for stop in stops:
            match = re.fullmatch(rf"(.+?)(?:\s+({_NATIVE_NUMBER})%)?", stop.strip())
            if (
                not match
                or not _native_color(match.group(1))
                or (match.group(2) is not None and float(match.group(2)) > 100)
            ):
                raise ValueError(f"{token}: invalid native gradient stop")
        return value

    if token in _FILTER_TOKENS:
        if value == "none":
            return value
        terms = []
        names = set()
        for term in value.split():
            match = re.fullmatch(r"([a-z-]+)\(([0-9.]+)(px|%)\)", term)
            name, number, unit = match.groups() if match else (None, None, None)
            if name not in {"blur", "saturate", "brightness", "contrast"}:
                raise ValueError(f"{token}: unsupported native filter term {term!r}")
            expected_unit, maximum = ("px", 24) if name == "blur" else ("%", 400)
            if name in names or unit != expected_unit or not re.fullmatch(_NATIVE_NUMBER, number):
                raise ValueError(f"{token}: invalid native filter term {term!r}")
            names.add(name)
            amount = min(float(number), maximum)
            terms.append(f"{name}({_number_text(amount)}{unit})")
        return " ".join(terms)

    if token in _BLUR_TOKENS:
        if value == "none":
            return value
        match = re.fullmatch(r"blur\(\s*([0-9.]+)px\s*\)", value)
        if not match or not re.fullmatch(_NATIVE_NUMBER, match.group(1)):
            raise ValueError(f"{token}: native blur must be blur(Npx) or none")
        return f"blur({_number_text(min(float(match.group(1)), 24))}px)"

    if token == "--nts-panel-glow-speed":
        match = re.fullmatch(rf"({_NATIVE_NUMBER})(ms|s)", value)
        if not match:
            raise ValueError(f"{token}: invalid native pulse period")
        seconds = float(match.group(1)) / (1000 if match.group(2) == "ms" else 1)
        return _number_text(min(max(seconds, 2), 60)) + "s"

    if token == "--nts-shadow":
        return _native_shadow(value)

    if token == "--nts-bubble-veil":
        if value in {"0", "1"}:
            return value
        if not re.fullmatch(_NATIVE_NUMBER, value):
            raise ValueError(f"{token}: native bubble veil must be 0 or 1")
        return "1" if float(value) >= 0.5 else "0"

    if token in _CHOICE_VALUES:
        if value not in _CHOICE_VALUES[token]:
            raise ValueError(f"{token}: unsupported native choice {value!r}")
        return value

    if token in _LENGTH_TOKENS:
        maximum = 64 if token == "--nts-panel-glow-size" else 4 if token.endswith("border-width") else 40
        rendered = _native_length(value, maximum)
        if rendered is None:
            raise ValueError(f"{token}: invalid native length")
        return rendered

    if token in _RATIO_TOKENS:
        percent = value.endswith("%")
        raw = value.removesuffix("%")
        if not re.fullmatch(_NATIVE_NUMBER, raw):
            raise ValueError(f"{token}: invalid native ratio")
        return _number_text(min(max(float(raw) / (100 if percent else 1), 0), 1))

    if token == "--nts-font-family":
        families = [part.strip() for part in value.split(",")]
        reserved = {"default", "inherit", "initial", "revert", "revert-layer", "unset"}
        families = [part for part in families if part.lower() not in reserved]
        if not families or any(
            not re.fullmatch(
                r'(?:--|-?[^\W\d])[\w-]*(?: +(?:--|-?[^\W\d])[\w-]*)*|"[\w.-]+(?: +[\w.-]+)*"|\'[\w.-]+(?: +[\w.-]+)*\'',
                part,
            )
            for part in families
        ):
            raise ValueError(f"{token}: invalid native font family")
        return ", ".join(families)

    if token == "--nts-font-size":
        match = re.fullmatch(rf"({_NATIVE_NUMBER})(px|rem|em)", value, re.I)
        if not match:
            raise ValueError(f"{token}: invalid native font size")
        amount = float(match.group(1)) * (16 if match.group(2).lower() in {"rem", "em"} else 1)
        return _number_text(min(max(amount, 8), 32)) + "px"

    if token == "--nts-line-height":
        percent = value.endswith("%")
        raw = value.removesuffix("%")
        if not re.fullmatch(_NATIVE_NUMBER, raw):
            raise ValueError(f"{token}: invalid native line height")
        amount = float(raw) / (100 if percent else 1)
        return _number_text(min(max(amount, 0.8), 3))

    resource, field = TOKEN_TO_FIELD[token]
    if field in _COLOR_FIELDS:
        if not _native_color(value):
            raise ValueError(f"{token}: unsupported native color {value!r}")
        return value
    raise ValueError(f"{token}: no native package representation")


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
        "filename": f"{slug}.neko-theme",
        "package_b64": base64.b64encode(payload).decode("ascii"),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size": len(payload),
        "format": FORMAT,
        "requires_native_import": True,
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
                resource = name[len(RESOURCE_DIR) + 1 : -5]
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
        "schema": 1,
        "name": str(manifest.get("name") or "Imported theme"),
        "author": str(manifest.get("author") or ""),
        "description": str(manifest.get("description") or ""),
        "vars": light,
        "dark_vars": dark,
    }, images
