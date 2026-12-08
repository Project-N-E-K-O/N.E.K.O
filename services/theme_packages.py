"""Validate, store and render data-only theme packages."""

import asyncio
import hashlib
import io
import json
import re
import stat
import struct
import threading
import warnings
import zipfile
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image

from utils.file_utils import atomic_write_bytes, atomic_write_text

FORMAT_VERSION = 2
MAX_PACKAGE_BYTES = 8 * 1024 * 1024
_selection_changed = asyncio.Event()
_selection_changed_loop: asyncio.AbstractEventLoop | None = None


def selection_changed_event() -> asyncio.Event:
    global _selection_changed, _selection_changed_loop
    loop = asyncio.get_running_loop()
    if _selection_changed_loop is not loop:
        _selection_changed = asyncio.Event()
        _selection_changed_loop = loop
    return _selection_changed


def notify_selection_changed() -> None:
    global _selection_changed
    changed = selection_changed_event()
    _selection_changed = asyncio.Event()
    changed.set()


_MAX_TOTAL_BYTES = 24 * 1024 * 1024
_MAX_IMAGE_BYTES = 4 * 1024 * 1024
_MAX_JSON_BYTES = 128 * 1024
_MAX_WORKSHOP_JSON_BYTES = 8 * 1024
_MAX_ENTRIES = 300
_MAX_IMAGE_PIXELS = 16_000_000
_MAX_ANIMATED_IMAGE_FRAMES = 120
_MAX_ANIMATED_IMAGE_PIXELS = 64_000_000
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_UI_DIR = "assets/neko/ui/"
_UI_PATH = re.compile(_UI_DIR + r"([a-z][a-z0-9-]{0,47})\.json")
_ARCHIVE_DIRS = {"assets/", "assets/neko/", _UI_DIR, "images/"}
_IMAGE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,119}\.(?:png|jpe?g|webp|gif)", re.I)
_IMAGE_REF = re.compile(
    r"""url\((?:"images/([^"]+)"|'images/([^']+)'|images/([^\s()]+))\)"""
)
_IMAGE_FORMATS = {
    ".png": "PNG",
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".webp": "WEBP",
    ".gif": "GIF",
}
_COLOR_FUNCTION = re.compile(r"(rgba?|hsla?)\(\s*([0-9.,%\s+-]+)\)")
_HEX_COLOR = re.compile(r"#(?:[0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})", re.I)
_NUMBER = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|\.[0-9]+")
_GRADIENT = re.compile(r"linear-gradient\((.*)\)")
_STOP = re.compile(r"(?P<color>.*?)(?:\s+(?P<position>[0-9.]+)%)?")
_GRADIENTS = frozenset(
    {
        "--nts-chat-gradient",
        "--nts-chat-panel-gradient",
        "--nts-ai-bubble-gradient",
        "--nts-user-bubble-gradient",
        "--nts-text-gradient",
    }
)
_TOKEN_ALIASES = {"--nts-panel-gradient": "--nts-chat-panel-gradient"}
_GLASS_FILTERS = {"--nts-glass-filter", "--nts-bubble-glass-filter"}
_FILTER_TERM = re.compile(r"(blur|saturate|brightness|contrast)\(([0-9.]+)(px|%)\)")
_PULSE_SPEED = "--nts-panel-glow-speed"
_PULSE_STRENGTH = "--nts-panel-glow-pulse"
_PANEL_BLUR = "--nts-panel-glass-blur"
_GLASS_MOTION = {"--nts-glass-sheen", "--nts-glass-caustic"}
_GLASS_POINTER = {"--nts-glass-specular", "--nts-ambient-glow"}
_GLASS_NOISE = "--nts-glass-noise"
_GLASS_LIGHTING = _GLASS_MOTION | _GLASS_POINTER | {_GLASS_NOISE}
_ADVANCED_EFFECTS = (
    _GLASS_FILTERS | _GLASS_LIGHTING | {_PULSE_SPEED, _PULSE_STRENGTH, _PANEL_BLUR}
)
_WORKSHOP_COMPACT_INPUT_TEXT = "--chat-theme-workshop-compact-input-text"
_PANEL_DEPTH = {
    "--nts-panel-edge-gradient": "--chat-theme-panel-edge",
    "--nts-panel-inner-glow": "--chat-theme-panel-inner",
    "--nts-glass-lens": "--chat-theme-glass-lens",
    "--nts-glass-thickness": "--chat-theme-glass-thickness",
    "--nts-glass-dispersion": "--chat-theme-glass-dispersion",
}
_COLORS = frozenset(
    {
        "--nts-accent",
        "--nts-chat-bg",
        "--nts-chat-panel-bg",
        "--nts-ai-bubble-bg",
        "--nts-ai-bubble-text",
        "--nts-user-bubble-bg",
        "--nts-user-bubble-text",
        "--nts-tool-bubble-bg",
        "--nts-tool-bubble-text",
        "--nts-topbar-bg",
        "--nts-topbar-text",
        "--nts-glass-tint",
        "--nts-panel-glow-color",
        "--nts-chrome-surface",
        "--nts-chrome-ink",
        "--nts-input-bg",
        "--nts-input-text",
        "--nts-input-border",
        "--nts-input-placeholder",
        "--nts-send-bg",
        "--nts-send-text",
        "--nts-ai-bubble-border",
        "--nts-user-bubble-border",
        "--nts-button-bg",
        "--nts-button-text",
        "--nts-button-hover-bg",
        "--nts-code-bg",
        "--nts-code-text",
        "--nts-image-bg",
        "--nts-status-bg",
        "--nts-status-text",
        "--nts-panel-bg",
        "--nts-panel-text",
        "--nts-panel-text-sub",
        "--nts-panel-border",
        "--nts-panel-border-color",
        "--nts-popover-bg",
        "--nts-popover-text",
        "--nts-popover-border",
        "--nts-modal-bg",
        "--nts-modal-text",
        "--nts-overlay-bg",
        "--nts-rec-bg",
        "--nts-rec-text",
        "--nts-rec-border",
        "--nts-chip-bg",
        "--nts-chip-text",
        "--nts-link",
        "--nts-highlight",
        "--nts-accent-bg",
        "--nts-scrollbar-thumb",
        "--nts-scrollbar-track",
        "--nts-panel-glass-tint",
        "--nts-glass-highlight",
        "--nts-glass-rim",
        "--nts-bubble-glass-tint",
    }
)
_CHOICES = {
    "--nts-chat-bg-fit": frozenset({"cover", "contain"}),
    "--nts-chat-bg-position": frozenset({"center", "top", "bottom", "left", "right"}),
    "--nts-chat-bg-repeat": frozenset({"no-repeat", "repeat", "repeat-x", "repeat-y"}),
    "--nts-corner-style": frozenset({"round", "continuous"}),
    "--nts-bubble-veil": frozenset({"0", "1"}),
}
_LIMITS = {
    "--nts-chat-opacity": ("", 1),
    "--nts-bubble-radius": ("px", 40),
    "--nts-shell-radius": ("px", 40),
    "--nts-chat-panel-radius": ("px", 40),
    "--nts-radius": ("px", 40),
    "--nts-ai-bubble-border-width": ("px", 4),
    "--nts-user-bubble-border-width": ("px", 4),
    "--nts-panel-glow-strength": ("", 1),
    "--nts-panel-glow-size": ("px", 64),
    "--nts-panel-border-width": ("px", 4),
    "--nts-card-radius": ("px", 40),
    "--nts-popover-radius": ("px", 40),
    "--nts-modal-radius": ("px", 40),
    "--nts-rec-radius": ("px", 40),
    "--nts-chat-top-fade": ("", 1),
    "--nts-chat-bg-image-brightness": ("", 1),
    "--nts-panel-corner-glow": ("", 1),
    "--nts-panel-sheen": ("", 1),
    **dict.fromkeys(_PANEL_DEPTH, ("", 1)),
    **dict.fromkeys(_GLASS_LIGHTING, ("", 1)),
    _PULSE_STRENGTH: ("", 1),
}
_BLUR_KEY = "--nts-chat-blur"
_IMAGE_KEY = "--nts-chat-bg-image"
_TYPOGRAPHY = {"--nts-font-family", "--nts-font-size", "--nts-line-height"}
_SHADOW_KEY = "--nts-shadow"
_FONT_NAME = r"[\w.-]+(?: +[\w.-]+)*"
_FONT_IDENT = r"(?:--|-?[^\W\d])[\w-]*"
_FONT_FAMILY = re.compile(
    rf"""{_FONT_IDENT}(?: +{_FONT_IDENT})*|"{_FONT_NAME}"|'{_FONT_NAME}'"""
)
_RESERVED_FONT_NAMES = {
    "default",
    "inherit",
    "initial",
    "revert",
    "revert-layer",
    "unset",
}
_FONT_SIZE = re.compile(r"([0-9.]+)(px|rem|em)")
_SHADOW_LENGTH = re.compile(r"(-?[0-9.]+)(px|rem|em)")
_AT_TOP_LEVEL = r"(?![^()]*\))"
_TOKENS = (
    _COLORS
    | _CHOICES.keys()
    | _LIMITS.keys()
    | _GRADIENTS
    | _TYPOGRAPHY
    | _GLASS_FILTERS
    | {
        _BLUR_KEY,
        _IMAGE_KEY,
        _SHADOW_KEY,
        _PULSE_SPEED,
        _PANEL_BLUR,
    }
)
# Resource names and fields are the pack contract. The CSS names stay internal to the renderer.
_UI_RESOURCES = {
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
        "blur": _BLUR_KEY,
        "tint": "--nts-glass-tint",
        "shadow": _SHADOW_KEY,
        "image": _IMAGE_KEY,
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
    "chrome": {
        "accent": "--nts-accent",
        "surface": "--nts-chrome-surface",
        "text": "--nts-chrome-ink",
    },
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
    "tool-bubble": {
        "background": "--nts-tool-bubble-bg",
        "text": "--nts-tool-bubble-text",
    },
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
    "attachment": {"background": "--nts-image-bg", "radius": "--nts-card-radius"},
    "status": {"background": "--nts-status-bg", "text": "--nts-status-text"},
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
    "dialog": {
        "background": "--nts-modal-bg",
        "text": "--nts-modal-text",
        "overlay": "--nts-overlay-bg",
        "radius": "--nts-modal-radius",
    },
    "recommendation": {
        "background": "--nts-rec-bg",
        "text": "--nts-rec-text",
        "border": "--nts-rec-border",
        "radius": "--nts-rec-radius",
    },
    "chip": {"background": "--nts-chip-bg", "text": "--nts-chip-text"},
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
        "glow_pulse": _PULSE_STRENGTH,
        "glow_period": _PULSE_SPEED,
        "corner_glow": "--nts-panel-corner-glow",
        "edge_gradient": "--nts-panel-edge-gradient",
        "sheen": "--nts-panel-sheen",
        "inner_glow": "--nts-panel-inner-glow",
        "lens": "--nts-glass-lens",
        "thickness": "--nts-glass-thickness",
        "dispersion": "--nts-glass-dispersion",
        "panel_blur": _PANEL_BLUR,
        "bubble_filter": "--nts-bubble-glass-filter",
        "sweep": "--nts-glass-sheen",
        "noise": _GLASS_NOISE,
        "specular": "--nts-glass-specular",
        "ambient": "--nts-ambient-glow",
        "caustic": "--nts-glass-caustic",
    },
}
_store_lock = threading.Lock()


class ThemePackageError(ValueError):
    """A portable error code for the host import UI."""


@dataclass(frozen=True)
class ThemePackage:
    info: dict
    light: dict[str, str]
    dark: dict[str, str]
    images: dict[str, tuple[bytes, str]]
    ignored_fields: int = 0

    def stylesheet(self, effects_enabled: bool = False) -> str:
        def rule(selector, palette):
            declarations = []
            for key, value in palette.items():
                if key in _ADVANCED_EFFECTS and not effects_enabled:
                    continue
                if key == _IMAGE_KEY and value != "none":
                    value = f'url("/api/theme-packages/image/{self.info["sha256"]}/{value}")'
                declarations.append(f"{key}:{value}")
            if "--nts-chat-opacity" in palette:
                declarations.append(
                    "--neko-chat-opacity-factor:var(--nts-chat-opacity)!important"
                )
            if "--nts-chat-bg" in palette and "--nts-ai-bubble-text" in palette:
                declarations.append(
                    "--chat-theme-compact-text:var(--nts-ai-bubble-text)"
                )
            if "--nts-text-gradient" in palette:
                declarations.append("--chat-theme-gradient-text:transparent")
            if "--nts-scrollbar-track" in palette:
                declarations.append('--chat-theme-scroll-track-content:""')
            if palette.get("--nts-corner-style") == "continuous":
                declarations.append("--chat-theme-corner-shape:squircle")
            if (
                palette.get(_IMAGE_KEY, "none") != "none"
                and "--nts-chat-bg-image-brightness" in palette
            ):
                declarations.append(
                    "--chat-theme-image-shade:var(--chat-theme-brightness-overlay)"
                )
            if palette.get("--nts-bubble-veil") == "0":
                declarations.extend(
                    (
                        "--chat-theme-bubble-veil:transparent",
                        "--chat-theme-bubble-filter:none",
                    )
                )
            panel_depth = [
                f"var({name})"
                for key, name in _PANEL_DEPTH.items()
                if float(palette.get(key, "0")) > 0
            ]
            if panel_depth:
                declarations.append("--chat-theme-panel-depth:" + ",".join(panel_depth))
            if (
                effects_enabled
                and float(palette.get(_PULSE_STRENGTH, "0")) > 0
                and "--nts-panel-glow-color" in palette
            ):
                declarations.extend(
                    (
                        "--chat-theme-glow-animation:neko-package-glow",
                        '--chat-theme-glow-content:""',
                        "--chat-theme-animated-panel-shadow:var(--chat-theme-panel-outline,inset 0 0 transparent)",
                    )
                )
            if effects_enabled:
                lighting = {
                    key for key in _GLASS_LIGHTING if float(palette.get(key, "0")) > 0
                }
                if lighting:
                    declarations.append('--chat-theme-glass-content:""')
                if lighting & _GLASS_MOTION:
                    declarations.append("--chat-theme-glass-motion:neko-package-glass")
                if lighting & _GLASS_POINTER:
                    declarations.append("--chat-theme-pointer-light:1")
                if _GLASS_NOISE in lighting:
                    declarations.append(
                        "--chat-theme-noise-image:"
                        + _noise_image(float(palette[_GLASS_NOISE]))
                    )
            if "--nts-send-bg" in palette or "--nts-send-text" in palette:
                declarations.append("--chat-theme-send-image-display:none")
                declarations.append("--chat-theme-send-glyph-display:block")
                declarations.append("--chat-theme-send-glyph:var(--nts-send-text,#fff)")
            return f"{selector}{{{';'.join(declarations)}}}"

        return "\n".join(
            (
                rule(':root:not([data-theme="dark"])', self.light),
                rule(':root[data-theme="dark"]', self.dark),
            )
        )


def _noise_image(strength: float) -> str:
    opacity = f"{0.18 * strength:.4f}"
    return (
        'url("data:image/svg+xml,%3Csvg xmlns=%27http://www.w3.org/2000/svg%27 width=%2780%27 '
        "height=%2780%27%3E%3Cfilter id=%27n%27%3E%3CfeTurbulence type=%27fractalNoise%27 "
        "baseFrequency=%27.85%27 numOctaves=%272%27 stitchTiles=%27stitch%27/%3E%3C/filter%3E"
        "%3Crect width=%2780%27 height=%2780%27 filter=%27url(%23n)%27 opacity=%27"
        + opacity
        + '%27/%3E%3C/svg%3E")'
    )


def _json_object(data: bytes) -> dict:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ThemePackageError("invalid")
            result[key] = value
        return result

    try:
        result = json.loads(data.decode("utf-8"), object_pairs_hook=unique)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ThemePackageError("invalid") from exc
    if not isinstance(result, dict):
        raise ThemePackageError("invalid")
    return result


def _manifest(data: bytes, digest: str) -> dict:
    manifest = _json_object(data)
    version = manifest.get("format_version")
    if type(version) is not int or version < 1:
        raise ThemePackageError("invalid")
    if version > FORMAT_VERSION:
        raise ThemePackageError("newer")
    pack_id = manifest.get("id")
    if not isinstance(pack_id, str) or not _ID.fullmatch(pack_id):
        raise ThemePackageError("invalid")
    info = {"format_version": version, "sha256": digest, "id": pack_id}
    for key, limit in (
        ("name", 120),
        ("author", 120),
        ("version", 64),
        ("description", 1024),
    ):
        value = manifest.get(key)
        if (
            not isinstance(value, str)
            or len(value) > limit
            or any(
                (ord(ch) < 32 and ch != "\n") or 0xD800 <= ord(ch) <= 0xDFFF
                for ch in value
            )
        ):
            raise ThemePackageError("invalid")
        if key in {"name", "version"} and not value.strip():
            raise ThemePackageError("invalid")
        info[key] = value.strip()
    return info


def _read_entry(archive: zipfile.ZipFile, entry: zipfile.ZipInfo, limit: int) -> bytes:
    if entry.file_size > limit:
        raise ThemePackageError("tooLarge")
    with archive.open(entry) as stream:
        data = stream.read(limit + 1)
    if len(data) != entry.file_size:
        raise ThemePackageError("invalid")
    return data


def _read_archive(data: bytes) -> dict[str, bytes]:
    result = {}
    seen = set()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if (
                len(entries) > _MAX_ENTRIES
                or sum(item.file_size for item in entries) > _MAX_TOTAL_BYTES
            ):
                raise ThemePackageError("tooLarge")
            has_manifest = any(entry.filename == "manifest.json" for entry in entries)
            for entry in entries:
                name = entry.orig_filename
                if (
                    name != entry.filename
                    or name.casefold() in seen
                    or entry.flag_bits & 1
                    or entry.compress_type
                    not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                ):
                    raise ThemePackageError("invalid")
                seen.add(name.casefold())
                kind = stat.S_IFMT(entry.external_attr >> 16)
                allowed_dir = has_manifest and name in _ARCHIVE_DIRS
                if allowed_dir and entry.is_dir() and kind in {0, stat.S_IFDIR}:
                    continue
                if kind not in {0, stat.S_IFREG}:
                    raise ThemePackageError("invalid")
                if name in {
                    "manifest.json",
                    "theme.json",
                    "README.txt",
                } or _UI_PATH.fullmatch(name):
                    limit = _MAX_JSON_BYTES
                elif _IMAGE.fullmatch(name.removeprefix("images/")):
                    limit = _MAX_IMAGE_BYTES
                else:
                    raise ThemePackageError("invalid")
                result[name] = _read_entry(archive, entry, limit)
    except (
        OSError,
        RuntimeError,
        EOFError,
        UnicodeError,
        zipfile.BadZipFile,
        zlib.error,
    ) as exc:
        raise ThemePackageError("invalid") from exc
    return result


def _verify_png_frame_count(data: bytes, frames: int, default_image: bool) -> None:
    # Pillow reads APNG's declared count. Check it against the frame controls
    # without decoding any frames.
    offset = 8  # PNG signature
    frame_controls = 0
    while offset + 12 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, offset)
        if kind == b"IEND":
            if frames != max(1, frame_controls + default_image):
                raise ThemePackageError("invalid")
            return
        if kind == b"fcTL":
            frame_controls += 1
        offset += length + 12  # Length, chunk type and CRC
    raise ThemePackageError("invalid")


def _image(data: bytes, name: str) -> tuple[bytes, str]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                expected = _IMAGE_FORMATS[Path(name).suffix.lower()]
                canvas_pixels = image.width * image.height
                if image.format != expected or canvas_pixels > _MAX_IMAGE_PIXELS:
                    raise ThemePackageError("invalid")
                frames = getattr(image, "n_frames", 1)
                if frames > 1 and (
                    frames > _MAX_ANIMATED_IMAGE_FRAMES
                    or canvas_pixels * frames > _MAX_ANIMATED_IMAGE_PIXELS
                ):
                    raise ThemePackageError("tooLarge")
                default_image = bool(image.info.get("default_image", False))
                image.verify()
                if expected == "PNG":
                    _verify_png_frame_count(data, frames, default_image)
    except ThemePackageError:
        raise
    except (
        OSError,
        SyntaxError,
        ValueError,
        IndexError,
        struct.error,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise ThemePackageError("invalid") from exc
    return data, Image.MIME[expected]


def _color(value: str) -> bool:
    if value == "transparent" or _HEX_COLOR.fullmatch(value):
        return True
    match = _COLOR_FUNCTION.fullmatch(value)
    if not match:
        return False
    function, arguments = match.groups()
    parts = [part.strip() for part in arguments.split(",")]
    if len(parts) != len(function):
        return False
    if (
        function.startswith("rgb")
        and len({part.endswith("%") for part in parts[:3]}) != 1
    ):
        return False
    for i, part in enumerate(parts):
        percent = part.endswith("%")
        number = part.removesuffix("%")
        if not _NUMBER.fullmatch(number):
            return False
        if i == 3:
            maximum = 100 if percent else 1
        elif function.startswith("hsl"):
            if percent != (i > 0):
                return False
            maximum = 100 if percent else 360
        else:
            maximum = 100 if percent else 255
        if float(number) > maximum:
            return False
    return True


def _gradient(value: str) -> bool:
    if value == "none":
        return True
    match = _GRADIENT.fullmatch(value)
    if not match:
        return False
    stops = re.split(r",\s*" + _AT_TOP_LEVEL, match[1])
    if stops[0].endswith("deg"):
        angle = stops.pop(0).strip().removesuffix("deg")
        if not _NUMBER.fullmatch(angle) or float(angle) > 360:
            return False
    if not 2 <= len(stops) <= 8:
        return False
    for stop in stops:
        color, position = _STOP.fullmatch(stop.strip()).groups()
        if not _color(color) or (
            position is not None
            and (not _NUMBER.fullmatch(position) or float(position) > 100)
        ):
            return False
    return True


def _typography(key: str, value: str) -> bool:
    if key == "--nts-font-family":
        names = (part.strip() for part in value.split(","))
        return all(
            _FONT_FAMILY.fullmatch(name) and name.lower() not in _RESERVED_FONT_NAMES
            for name in names
        )
    if key == "--nts-line-height":
        return bool(_NUMBER.fullmatch(value) and 0.8 <= float(value) <= 3)
    match = _FONT_SIZE.fullmatch(value)
    if not match or not _NUMBER.fullmatch(match[1]):
        return False
    return (
        8 <= float(match[1]) <= 32 if match[2] == "px" else 0.5 <= float(match[1]) <= 2
    )


def _shadow(value: str) -> bool:
    if value == "none":
        return True
    layers = re.split("," + _AT_TOP_LEVEL, value)
    if len(layers) > 4:
        return False
    for layer in layers:
        parts = re.split(r"\s+" + _AT_TOP_LEVEL, layer.strip())
        lengths = []
        decorations = set()
        lengths_complete = False
        for part in parts:
            match = _SHADOW_LENGTH.fullmatch(part)
            if part == "0":
                if lengths_complete:
                    return False
                lengths.append(0.0)
            elif match and _NUMBER.fullmatch(match[1].removeprefix("-")):
                if lengths_complete:
                    return False
                lengths.append(float(match[1]))
                if abs(lengths[-1]) > (96 if match[2] == "px" else 6):
                    return False
            else:
                lengths_complete = bool(lengths)
                kind = "inset" if part == "inset" else "color"
                if kind in decorations or (kind == "color" and not _color(part)):
                    return False
                decorations.add(kind)
        if not 2 <= len(lengths) <= 4 or (len(lengths) >= 3 and lengths[2] < 0):
            return False
    return True


def _palette(
    raw: object,
    images: dict,
    ignored: set[str],
    *,
    extra_colors: frozenset[str] = frozenset(),
) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ThemePackageError("invalid")
    result = {}
    for name, value in raw.items():
        key = _TOKEN_ALIASES.get(name, name)
        if name != key and key in raw:
            continue
        if key not in _TOKENS and key not in extra_colors:
            ignored.add(key)
            continue
        if not isinstance(value, str) or len(value) > 256:
            raise ThemePackageError("invalid")
        value = value.strip()
        if key in _COLORS or key in extra_colors:
            valid = _color(value)
        elif key in _GRADIENTS:
            if value == "none":
                continue
            valid = _gradient(value)
        elif key in {_BLUR_KEY, _PANEL_BLUR}:
            blur = re.fullmatch(r"blur\(\s*([0-9.]+)px\s*\)", value)
            valid = value == "none" or (
                blur and _NUMBER.fullmatch(blur[1]) and float(blur[1]) <= 24
            )
        elif key in _GLASS_FILTERS:
            valid = _glass_filter(value)
        elif key == _PULSE_SPEED:
            limit = re.fullmatch(r"([0-9.]+)(ms|s)", value)
            valid = (
                limit
                and _NUMBER.fullmatch(limit[1])
                and (2 <= float(limit[1]) / (1000 if limit[2] == "ms" else 1) <= 60)
            )
        elif key in _CHOICES:
            valid = value in _CHOICES[key]
        elif key in _LIMITS:
            unit, limit = _LIMITS[key]
            number = value.removesuffix(unit)
            valid = (
                value.endswith(unit)
                and _NUMBER.fullmatch(number)
                and float(number) <= limit
            )
        elif key in _TYPOGRAPHY:
            valid = _typography(key, value)
        elif key == _SHADOW_KEY:
            valid = _shadow(value)
        else:
            reference = _IMAGE_REF.fullmatch(value)
            if reference:
                value = next(item for item in reference.groups() if item is not None)
                valid = value in images
            else:
                valid = value == "none"
        if not valid:
            raise ThemePackageError("invalid")
        result[key] = value
    return result


def _glass_filter(value: str) -> bool:
    if value == "none":
        return True
    names = set()
    for part in value.split():
        match = _FILTER_TERM.fullmatch(part)
        if not match:
            return False
        name, number, unit = match.groups()
        if name in names or not _NUMBER.fullmatch(number):
            return False
        expected_unit, maximum = ("px", 24) if name == "blur" else ("%", 400)
        if unit != expected_unit or float(number) > maximum:
            return False
        names.add(name)
    return bool(names)


def _resource_palettes(
    entries: dict[str, bytes], ignored: set[str]
) -> tuple[dict, dict]:
    palettes = {"light": {}, "dark": {}}
    for path, raw in entries.items():
        match = _UI_PATH.fullmatch(path)
        if match is None:
            continue
        fields = _UI_RESOURCES.get(match[1])
        if fields is None:
            ignored.add(path)
            continue
        for mode, overrides in _json_object(raw).items():
            if mode not in palettes:
                ignored.add(f"{path}:{mode}")
                continue
            if not isinstance(overrides, dict):
                raise ThemePackageError("invalid")
            for field, value in overrides.items():
                key = fields.get(field)
                if key is None:
                    ignored.add(f"{path}:{field}")
                    continue
                if key == _IMAGE_KEY and value != "none":
                    if (
                        not isinstance(value, str)
                        or not value.startswith("images/")
                        or not _IMAGE.fullmatch(value[7:])
                    ):
                        raise ThemePackageError("invalid")
                    value = f'url("{value}")'
                palettes[mode][key] = value
    return palettes["light"], palettes["dark"]


def _workshop_fields(
    raw: object, fields: dict, ignored: set[str], section: str
) -> dict:
    if not isinstance(raw, dict):
        raise ThemePackageError("invalid")
    ignored.update(
        f"{section}.{name}"
        for name, value in raw.items()
        if name not in fields and value is not None
    )
    return {key: raw[name] for name, key in fields.items() if raw.get(name) is not None}


def _workshop_number(value: object, lower: float, upper: float) -> str:
    if type(value) not in (int, float) or not lower <= value <= upper:
        raise ThemePackageError("invalid")
    return f"{value:.6f}".rstrip("0").rstrip(".") if value else "0"


def _workshop_gradient(raw: object) -> str:
    if not isinstance(raw, dict) or set(raw) != {"angle", "stops"}:
        raise ThemePackageError("invalid")
    if type(raw["angle"]) is not int:
        raise ThemePackageError("invalid")
    angle = _workshop_number(raw["angle"], 0, 360)
    stops = raw["stops"]
    if not isinstance(stops, list) or not 2 <= len(stops) <= 6:
        raise ThemePackageError("invalid")
    values = []
    previous = 0
    for stop in stops:
        if not isinstance(stop, list) or len(stop) != 2:
            raise ThemePackageError("invalid")
        color, position = stop
        if not isinstance(color, str) or not _HEX_COLOR.fullmatch(color):
            raise ThemePackageError("invalid")
        _workshop_number(position, previous, 1)
        values.append(f"{color} {_workshop_number(position * 100, 0, 100)}%")
        previous = position
    return f"linear-gradient({angle}deg, {', '.join(values)})"


def _workshop_chrome(raw: object, ignored: set[str]) -> dict:
    chrome = _workshop_fields(
        raw,
        {
            name: name
            for name in (
                "radii",
                "shadow",
                "surfaces",
                "bubble_text",
                "font",
                "borders",
            )
        },
        ignored,
        "chrome",
    )
    result = {}
    if "radii" in chrome:
        radius = _workshop_fields(
            chrome["radii"],
            {
                "bubble": "--nts-bubble-radius",
                "window": "--nts-shell-radius",
                "panel": "--nts-chat-panel-radius",
                "control": "--nts-radius",
            },
            ignored,
            "chrome.radii",
        )
        result.update(
            {
                key: _workshop_number(value, 0, 40) + "px"
                for key, value in radius.items()
            }
        )
    if "shadow" in chrome:
        shadow = _workshop_fields(
            chrome["shadow"],
            {name: name for name in ("x", "y", "blur", "spread", "color")},
            ignored,
            "chrome.shadow",
        )
        color = shadow.get("color")
        if not isinstance(color, str) or not _HEX_COLOR.fullmatch(color):
            raise ThemePackageError("invalid")
        lengths = [
            _workshop_number(shadow.get(key, 0), -40, 40) + "px"
            for key in ("x", "y", "spread")
        ]
        lengths.insert(2, _workshop_number(shadow.get("blur", 0), 0, 80) + "px")
        result["--nts-shadow"] = " ".join((*lengths, color))
    if "surfaces" in chrome:
        surfaces = _workshop_fields(
            chrome["surfaces"],
            {
                "composer": "composer",
                "topbar": "topbar",
                "send": "send",
            },
            ignored,
            "chrome.surfaces",
        )
        for name, surface in surfaces.items():
            fields = _UI_RESOURCES[name]
            mapping = {"bg": fields["background"], "text": fields["text"]}
            if name == "composer":
                mapping["border"] = fields["border"]
            result.update(
                _workshop_fields(surface, mapping, ignored, f"chrome.surfaces.{name}")
            )
    if "borders" in chrome:
        borders = _workshop_fields(
            chrome["borders"],
            {
                "assistant_bubble": "assistant-bubble",
                "user_bubble": "user-bubble",
            },
            ignored,
            "chrome.borders",
        )
        for name, border in borders.items():
            fields = _UI_RESOURCES[name]
            values = _workshop_fields(
                border,
                {
                    "color": fields["border"],
                    "width": fields["border_width"],
                },
                ignored,
                f"chrome.borders.{name}",
            )
            if fields["border"] not in values:
                raise ThemePackageError("invalid")
            values[fields["border_width"]] = (
                _workshop_number(values.get(fields["border_width"], 1), 0, 4) + "px"
            )
            result.update(values)
    if "bubble_text" in chrome:
        result.update(
            _workshop_fields(
                chrome["bubble_text"],
                {
                    "assistant": "--nts-ai-bubble-text",
                    "user": "--nts-user-bubble-text",
                },
                ignored,
                "chrome.bubble_text",
            )
        )
    if "font" in chrome:
        font = _workshop_fields(
            chrome["font"], _UI_RESOURCES["typography"], ignored, "chrome.font"
        )
        if "--nts-font-size" in font:
            font["--nts-font-size"] = (
                _workshop_number(font["--nts-font-size"], 11, 20) + "px"
            )
        line_height = font.get("--nts-line-height")
        if type(line_height) in (int, float):
            font["--nts-line-height"] = str(line_height)
        result.update(font)
    return result


def _workshop_palette(raw: object, ignored: set[str]) -> dict:
    palette = _workshop_fields(
        raw,
        {
            "accent": "--nts-accent",
            "surface": "--nts-chat-bg",
            "text": "text",
            "assistant_bubble": "--nts-ai-bubble-bg",
            "user_bubble": "--nts-user-bubble-bg",
            "tint": "--nts-glass-tint",
            "panel_opacity": "--nts-chat-opacity",
            "blur_px": _BLUR_KEY,
            "background_image": _IMAGE_KEY,
            "gradients": "gradients",
            "chrome": "chrome",
        },
        ignored,
        "palette",
    )
    color = palette.pop("text", None)
    if color is not None:
        palette.update({"--nts-ai-bubble-text": color, "--nts-user-bubble-text": color})
    if "--nts-chat-opacity" in palette:
        palette["--nts-chat-opacity"] = _workshop_number(
            palette["--nts-chat-opacity"], 0, 1
        )
    if _BLUR_KEY in palette:
        blur = palette[_BLUR_KEY]
        if type(blur) is not int or not 0 <= blur <= 24:
            raise ThemePackageError("invalid")
        palette[_BLUR_KEY] = f"blur({blur}px)" if blur else "none"
    if _IMAGE_KEY in palette:
        filename = palette[_IMAGE_KEY]
        if not isinstance(filename, str) or not _IMAGE.fullmatch(filename):
            raise ThemePackageError("invalid")
        palette[_IMAGE_KEY] = f'url("images/{filename}")'
    if "gradients" in palette:
        gradients = _workshop_fields(
            palette.pop("gradients"),
            {
                "surface": "--nts-chat-gradient",
                "panel": "--nts-chat-panel-gradient",
                "assistant_bubble": "--nts-ai-bubble-gradient",
                "user_bubble": "--nts-user-bubble-gradient",
            },
            ignored,
            "palette.gradients",
        )
        palette.update(
            {key: _workshop_gradient(value) for key, value in gradients.items()}
        )
    if "chrome" in palette:
        palette.update(_workshop_chrome(palette.pop("chrome"), ignored))
    if color is not None and "--nts-input-text" not in palette:
        if "--nts-input-bg" in palette:
            palette["--nts-input-text"] = color
        elif "--nts-chat-bg" in palette:
            # Only the compact composer uses the general surface behind the field.
            palette[_WORKSHOP_COMPACT_INPUT_TEXT] = color
    return palette


def _workshop_info(theme: dict, digest: str) -> dict:
    version = theme.get("schema_version")
    if type(version) is not int or version < 1:
        raise ThemePackageError("invalid")
    if version > 1:
        raise ThemePackageError("newer")
    return _manifest(
        json.dumps(
            {
                "format_version": 1,
                "id": f"workshop-{digest[:40]}",
                "name": theme.get("name"),
                "author": "",
                "version": "1",
                "description": "",
            }
        ).encode(),
        digest,
    )


def _workshop_package(entries: dict[str, bytes], digest: str) -> ThemePackage:
    raw = entries.get("theme.json", b"")
    if len(raw) > _MAX_WORKSHOP_JSON_BYTES:
        raise ThemePackageError("tooLarge")
    if any(name != "theme.json" and not _IMAGE.fullmatch(name) for name in entries):
        raise ThemePackageError("invalid")
    theme = _json_object(raw)
    info = _workshop_info(theme, digest)
    ignored = set()
    _workshop_fields(
        theme,
        {name: name for name in ("schema_version", "name", "light", "dark")},
        ignored,
        "theme",
    )
    images = {
        name: _image(raw, name) for name, raw in entries.items() if name != "theme.json"
    }
    extra_colors = frozenset({_WORKSHOP_COMPACT_INPUT_TEXT})
    light = _palette(
        _workshop_palette(theme.get("light"), ignored),
        images,
        ignored,
        extra_colors=extra_colors,
    )
    dark = _palette(
        _workshop_palette(theme.get("dark"), ignored),
        images,
        ignored,
        extra_colors=extra_colors,
    )
    if set(images) != {
        palette[_IMAGE_KEY] for palette in (light, dark) if _IMAGE_KEY in palette
    }:
        raise ThemePackageError("invalid")
    return ThemePackage(info, light, dark, images, len(ignored))


def parse_package(data: bytes) -> ThemePackage:
    if len(data) > MAX_PACKAGE_BYTES:
        raise ThemePackageError("tooLarge")
    entries = _read_archive(data)
    digest = hashlib.sha256(data).hexdigest()
    if "manifest.json" not in entries:
        return _workshop_package(entries, digest)
    if any(_IMAGE.fullmatch(name) for name in entries):
        raise ThemePackageError("invalid")
    info = _manifest(entries.get("manifest.json", b""), digest)
    images = {
        path[7:]: _image(item, path)
        for path, item in entries.items()
        if path.startswith("images/")
    }
    ignored = set()
    if info["format_version"] == 1:
        if any(path.startswith(_UI_DIR) for path in entries):
            raise ThemePackageError("invalid")
        theme = _json_object(entries.get("theme.json", b""))
        light, dark = theme.get("vars"), theme.get("dark_vars")
        materials = theme.get("materials")
        if materials and materials != {"enabled": False}:
            ignored.add("materials")
    else:
        if "theme.json" in entries:
            raise ThemePackageError("invalid")
        light, dark = _resource_palettes(entries, ignored)
    light = _palette(light, images, ignored)
    dark = _palette(dark, images, ignored)
    return ThemePackage(info, light, dark, images, len(ignored))


@lru_cache(maxsize=1)
def _load(path: Path, digest: str, size: int, mtime_ns: int) -> ThemePackage:
    if size > MAX_PACKAGE_BYTES:
        raise ThemePackageError("tooLarge")
    with path.open("rb") as stream:
        package = parse_package(stream.read(MAX_PACKAGE_BYTES + 1))
    if package.info["sha256"] != digest:
        raise ThemePackageError("invalid")
    return package


class ThemePackageStore:
    def __init__(self, root: Path):
        self.root = root

    def install(self, data: bytes, expected_digest: str) -> dict:
        package = parse_package(data)
        digest = package.info["sha256"]
        if digest != expected_digest:
            raise ThemePackageError("changed")
        atomic_write_bytes(self.root / f"{digest}.zip", data)
        return package.info

    def install_and_activate(
        self, data: bytes, expected_digest: str, effects_enabled: bool = False
    ) -> dict:
        with _store_lock:
            package = parse_package(data)
            digest = package.info["sha256"]
            if digest != expected_digest:
                raise ThemePackageError("changed")
            atomic_write_bytes(self.root / f"{digest}.zip", data)
            selection = digest + "\n1" if effects_enabled else digest
            atomic_write_text(self.root / "active", selection)
            return {**package.info, "effects_enabled": effects_enabled}

    def get(self, digest: str) -> ThemePackage:
        if not _DIGEST.fullmatch(digest):
            raise ThemePackageError("invalid")
        path = self.root / f"{digest}.zip"
        info = path.stat()
        return _load(path, digest, info.st_size, info.st_mtime_ns)

    def installed(self) -> list[dict]:
        packages = []
        for path in self.root.glob("*.zip"):
            if not _DIGEST.fullmatch(path.stem):
                continue
            try:
                with path.open("rb") as stream:
                    if path.stat().st_size > MAX_PACKAGE_BYTES:
                        continue
                    with zipfile.ZipFile(stream) as archive:
                        if "manifest.json" in archive.namelist():
                            entry = archive.getinfo("manifest.json")
                            info = _manifest(
                                _read_entry(archive, entry, _MAX_JSON_BYTES), path.stem
                            )
                        else:
                            entry = archive.getinfo("theme.json")
                            theme = _json_object(
                                _read_entry(archive, entry, _MAX_WORKSHOP_JSON_BYTES)
                            )
                            info = _workshop_info(theme, path.stem)
                        packages.append(info)
            except (
                ThemePackageError,
                OSError,
                KeyError,
                RuntimeError,
                EOFError,
                zipfile.BadZipFile,
                zlib.error,
            ):
                continue
        return sorted(
            packages, key=lambda item: (item["name"].casefold(), item["sha256"])
        )

    def active_selection(self) -> tuple[ThemePackage | None, bool]:
        try:
            with (self.root / "active").open(encoding="ascii") as stream:
                digest, _, effects = stream.read(67).partition("\n")
            if digest:
                return self.get(digest), effects == "1"
        except (OSError, UnicodeError, ThemePackageError):
            pass
        return None, False

    def active(self) -> ThemePackage | None:
        return self.active_selection()[0]

    def set_active_package(
        self, digest: str | None, effects_enabled: bool = False
    ) -> None:
        with _store_lock:
            if digest is not None:
                self.get(digest)
            selection = digest + "\n1" if digest and effects_enabled else digest or ""
            atomic_write_text(self.root / "active", selection)
