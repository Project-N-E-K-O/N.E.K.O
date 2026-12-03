# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Host-managed storage for ``.neko-theme`` theme packages.

The host (not the editor plugin) owns the whole lifecycle of a theme package:

* :func:`import_package` validates the zip, computes a content id, unpacks it
  once into ``<app_docs>/themes/<theme_id>/`` and compiles the snapshot that
  ``GET /api/appearance/theme.json`` serves.
* Background images are stored content-addressed under ``themes/assets/``
  and served by sha256 from ``GET /api/appearance/bg/<image_id>``.
* Importing the same package bytes again is idempotent: the stored copy is
  reused and only the active pointer moves.

All writes are synchronous and file-scoped; the FastAPI layer calls this
module via :func:`asyncio.to_thread` so validation never blocks the loop.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from app.main_server import theme_material
from utils.config_manager import get_config_manager

# ---------------------------------------------------------------------------
# Limits (package surface)
# ---------------------------------------------------------------------------

SCHEMA_VERSION = 1
SNAPSHOT_VERSION = 1

MAX_PACKAGE_BYTES = 32 * 1024 * 1024
MAX_THEME_JSON_BYTES = 8 * 1024
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_PACKAGE_ENTRIES = 8
MAX_SNAPSHOT_BYTES = 64 * 1024  # defensive read cap; real snapshots are ~6-8KiB

THEME_JSON_NAME = "theme.json"
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif")
IMAGE_MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
_BACKGROUND_IMAGE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_IMAGE_ID_RE = re.compile(r"^[0-9a-f]{64}$")

#: Gradient slots a package may fill. They are semantic host names (window,
#: message panel, bubbles), not studio CSS variables, so a package never has to
#: know how the host paints.
GRADIENT_SLOTS = ("surface", "panel", "assistant_bubble", "user_bubble")
GRADIENT_MIN_STOPS = 2
GRADIENT_MAX_STOPS = 6

THEME_DIRECTORY_NAME = "themes"

# ---------------------------------------------------------------------------
# Package models
# ---------------------------------------------------------------------------


class ThemePalette(BaseModel):
    """One mode of a theme: colors, optional image reference, optional gradients.

    Flat colours alone make the 100+ preset library look alike, because most
    presets carry their identity in a window/panel/bubble gradient. A palette
    may therefore ship structured gradients under the semantic slots in
    :data:`GRADIENT_SLOTS`; the host validates them here and compiles its own
    CSS, so no studio variable name is part of the public format.
    """

    model_config = ConfigDict(strict=True, extra="forbid")

    accent: str | None = None
    surface: str | None = None
    text: str | None = None
    assistant_bubble: str | None = None
    user_bubble: str | None = None
    tint: str | None = None
    panel_opacity: float | None = None
    bubble_opacity: float | None = None
    blur_px: int | None = None
    background_image: str | None = None
    gradients: dict[str, ThemeGradient] | None = None
    chrome: ThemeChrome | None = None

    @field_validator("accent", "surface", "text", "assistant_bubble", "user_bubble", "tint")
    @classmethod
    def _validate_color(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _COLOR_RE.match(value):
            raise ValueError("invalid color")
        return value

    @field_validator("panel_opacity", "bubble_opacity")
    @classmethod
    def _validate_opacity(cls, value: float | None) -> float | None:
        if value is None:
            return None
        if value < 0.0 or value > 1.0 or value != value or value in (float("inf"), float("-inf")):
            raise ValueError("opacity out of range")
        return value

    @field_validator("blur_px")
    @classmethod
    def _validate_blur(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if value < 0 or value > 24:
            raise ValueError("blur out of range")
        return value

    @field_validator("gradients", mode="before")
    @classmethod
    def _validate_gradients(cls, value: Any) -> dict[str, ThemeGradient] | None:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise ValueError("gradients must be an object")
        unknown = sorted(set(value) - set(GRADIENT_SLOTS))
        if unknown:
            raise ValueError("unknown gradient slot")
        parsed: dict[str, ThemeGradient] = {}
        for slot in GRADIENT_SLOTS:
            if slot in value:
                parsed[slot] = ThemeGradient.from_payload(value[slot])
        return parsed or None

    @field_validator("chrome", mode="before")
    @classmethod
    def _validate_chrome(cls, value: Any) -> ThemeChrome | None:
        if value is None:
            return None
        return ThemeChrome.from_payload(value)

    @field_validator("background_image")
    @classmethod
    def _validate_background_image(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if value == THEME_JSON_NAME or not _BACKGROUND_IMAGE_RE.match(value):
            raise ValueError("invalid background image name")
        return value


class ThemeMaterial(BaseModel):
    """The material section: just a preset and a quality tier."""

    model_config = ConfigDict(strict=True, extra="forbid")

    preset: str
    quality: str

    @field_validator("preset")
    @classmethod
    def _validate_preset(cls, value: str) -> str:
        if value not in theme_material.PRESET_IDS:
            raise ValueError("unknown material preset")
        return value

    @field_validator("quality")
    @classmethod
    def _validate_quality(cls, value: str) -> str:
        if value not in theme_material.QUALITY_MODES:
            raise ValueError("unknown material quality")
        return value


class ThemeGradientStop(BaseModel):
    """One colour stop: ``["#rrggbb(aa)", 0.55]``."""

    model_config = ConfigDict(strict=True)

    color: str
    offset: float

    @classmethod
    def from_pair(cls, pair: Any) -> "ThemeGradientStop":
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("gradient stop must be [color, offset]")
        color, offset = pair
        if not isinstance(color, str) or not _COLOR_RE.match(color):
            raise ValueError("invalid gradient stop colour")
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            raise ValueError("invalid gradient stop offset")
        value = float(offset)
        if value != value or value < 0.0 or value > 1.0:
            raise ValueError("gradient stop offset out of range")
        return cls(color=color, offset=value)


class ThemeGradient(BaseModel):
    """A linear gradient: an angle in degrees plus 2..6 colour stops."""

    model_config = ConfigDict(strict=True)

    angle: int
    stops: list[ThemeGradientStop]

    @classmethod
    def from_payload(cls, payload: Any) -> "ThemeGradient":
        if not isinstance(payload, dict):
            raise ValueError("gradient must be an object")
        angle = payload.get("angle")
        if isinstance(angle, bool) or not isinstance(angle, int) or angle < 0 or angle > 360:
            raise ValueError("invalid gradient angle")
        raw_stops = payload.get("stops")
        if not isinstance(raw_stops, list):
            raise ValueError("invalid gradient stops")
        if len(raw_stops) < GRADIENT_MIN_STOPS or len(raw_stops) > GRADIENT_MAX_STOPS:
            raise ValueError("gradient stop count out of range")
        stops = [ThemeGradientStop.from_pair(pair) for pair in raw_stops]
        previous = -1.0
        for stop in stops:
            if stop.offset < previous:
                raise ValueError("gradient stops must be ordered")
            previous = stop.offset
        return cls(angle=angle, stops=stops)


#: Chrome slots a package may fill. Radii, outlines and fills are semantic host
#: names for the same reason gradients are: the package describes *what* the
#: theme looks like, never how the host paints it.
CHROME_RADIUS_SLOTS = ("window", "panel", "bubble", "control")
CHROME_BORDER_SLOTS = ("panel", "assistant_bubble", "user_bubble")
CHROME_SURFACE_SLOTS = ("composer", "button", "send", "topbar")
CHROME_SURFACE_FIELDS = ("bg", "border", "text")
CHROME_SCROLLBAR_SLOTS = ("track", "thumb")
CHROME_BUBBLE_TEXT_SLOTS = ("user", "assistant")
RADIUS_MAX = 40.0
SHADOW_OFFSET_MAX = 40.0
SHADOW_BLUR_MAX = 80.0
BORDER_WIDTH_MAX = 4.0
FONT_SIZE_MIN = 11.0
FONT_SIZE_MAX = 20.0
_FONT_FAMILY_RE = re.compile(r"^[A-Za-z0-9 ,\"'-]{1,120}$")


def _bounded_number(value: Any, *, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("invalid number")
    number = float(value)
    if number != number or number < low or number > high:
        raise ValueError("number out of range")
    return number


def _checked_color(value: Any) -> str:
    if not isinstance(value, str) or not _COLOR_RE.match(value):
        raise ValueError("invalid color")
    return value


class ThemeBorder(BaseModel):
    """An outline a theme asks for: colour plus width in px."""

    model_config = ConfigDict(strict=True)

    color: str
    width: float

    @classmethod
    def from_payload(cls, payload: Any) -> "ThemeBorder":
        if not isinstance(payload, dict):
            raise ValueError("border must be an object")
        unknown = sorted(set(payload) - {"color", "width"})
        if unknown:
            raise ValueError("unknown border field")
        return cls(
            color=_checked_color(payload.get("color")),
            width=_bounded_number(payload.get("width", 1), low=0.0, high=BORDER_WIDTH_MAX),
        )


class ThemeShadow(BaseModel):
    """One elevation layer: offsets and blur in px plus a colour."""

    model_config = ConfigDict(strict=True)

    x: float
    y: float
    blur: float
    spread: float
    color: str

    @classmethod
    def from_payload(cls, payload: Any) -> "ThemeShadow":
        if not isinstance(payload, dict):
            raise ValueError("shadow must be an object")
        unknown = sorted(set(payload) - {"x", "y", "blur", "spread", "color"})
        if unknown:
            raise ValueError("unknown shadow field")
        return cls(
            x=_bounded_number(payload.get("x", 0), low=-SHADOW_OFFSET_MAX, high=SHADOW_OFFSET_MAX),
            y=_bounded_number(payload.get("y", 0), low=-SHADOW_OFFSET_MAX, high=SHADOW_OFFSET_MAX),
            blur=_bounded_number(payload.get("blur", 0), low=0.0, high=SHADOW_BLUR_MAX),
            spread=_bounded_number(payload.get("spread", 0), low=-SHADOW_OFFSET_MAX, high=SHADOW_OFFSET_MAX),
            color=_checked_color(payload.get("color")),
        )


class ThemeSurface(BaseModel):
    """Fill / outline / text colour of one control surface."""

    model_config = ConfigDict(strict=True)

    bg: str | None = None
    border: str | None = None
    text: str | None = None

    @classmethod
    def from_payload(cls, payload: Any) -> "ThemeSurface":
        if not isinstance(payload, dict):
            raise ValueError("surface must be an object")
        unknown = sorted(set(payload) - set(CHROME_SURFACE_FIELDS))
        if unknown:
            raise ValueError("unknown surface field")
        values = {field: _checked_color(payload[field]) for field in CHROME_SURFACE_FIELDS if payload.get(field) is not None}
        if not values:
            raise ValueError("empty surface")
        return cls(**values)


class ThemeFont(BaseModel):
    """The one typographic decision a theme makes."""

    model_config = ConfigDict(strict=True)

    size: float | None = None
    family: str | None = None

    @classmethod
    def from_payload(cls, payload: Any) -> "ThemeFont":
        if not isinstance(payload, dict):
            raise ValueError("font must be an object")
        unknown = sorted(set(payload) - {"size", "family"})
        if unknown:
            raise ValueError("unknown font field")
        size = payload.get("size")
        family = payload.get("family")
        if family is not None and (not isinstance(family, str) or not _FONT_FAMILY_RE.match(family)):
            raise ValueError("invalid font family")
        if size is None and family is None:
            raise ValueError("empty font")
        return cls(
            size=None if size is None else _bounded_number(size, low=FONT_SIZE_MIN, high=FONT_SIZE_MAX),
            family=family,
        )


class ThemeChrome(BaseModel):
    """Radii, elevation, outlines, control fills, scrollbar and font.

    Colours and gradients alone still leave the host's own chrome showing
    through: every preset states its corner radii, its shadow, its bubble and
    panel outlines, its composer / button / send / top bar fills, its scrollbar
    and -- for the serif presets -- a font family. Validated here under fixed
    bounds, painted by the host's own CSS.
    """

    model_config = ConfigDict(strict=True)

    radii: dict[str, float] | None = None
    shadow: ThemeShadow | None = None
    borders: dict[str, ThemeBorder] | None = None
    surfaces: dict[str, ThemeSurface] | None = None
    bubble_text: dict[str, str] | None = None
    scrollbar: dict[str, str] | None = None
    font: ThemeFont | None = None

    @classmethod
    def from_payload(cls, payload: Any) -> "ThemeChrome":
        if not isinstance(payload, dict):
            raise ValueError("chrome must be an object")
        unknown = sorted(
            set(payload) - {"radii", "shadow", "borders", "surfaces", "bubble_text", "scrollbar", "font"}
        )
        if unknown:
            raise ValueError("unknown chrome section")

        radii_payload = payload.get("radii")
        radii: dict[str, float] | None = None
        if radii_payload is not None:
            if not isinstance(radii_payload, dict):
                raise ValueError("radii must be an object")
            if set(radii_payload) - set(CHROME_RADIUS_SLOTS):
                raise ValueError("unknown radius slot")
            radii = {
                slot: _bounded_number(radii_payload[slot], low=0.0, high=RADIUS_MAX)
                for slot in CHROME_RADIUS_SLOTS
                if slot in radii_payload
            } or None

        borders_payload = payload.get("borders")
        borders: dict[str, ThemeBorder] | None = None
        if borders_payload is not None:
            if not isinstance(borders_payload, dict):
                raise ValueError("borders must be an object")
            if set(borders_payload) - set(CHROME_BORDER_SLOTS):
                raise ValueError("unknown border slot")
            borders = {
                slot: ThemeBorder.from_payload(borders_payload[slot])
                for slot in CHROME_BORDER_SLOTS
                if slot in borders_payload
            } or None

        surfaces_payload = payload.get("surfaces")
        surfaces: dict[str, ThemeSurface] | None = None
        if surfaces_payload is not None:
            if not isinstance(surfaces_payload, dict):
                raise ValueError("surfaces must be an object")
            if set(surfaces_payload) - set(CHROME_SURFACE_SLOTS):
                raise ValueError("unknown surface slot")
            surfaces = {
                slot: ThemeSurface.from_payload(surfaces_payload[slot])
                for slot in CHROME_SURFACE_SLOTS
                if slot in surfaces_payload
            } or None

        scrollbar_payload = payload.get("scrollbar")
        scrollbar: dict[str, str] | None = None
        if scrollbar_payload is not None:
            if not isinstance(scrollbar_payload, dict):
                raise ValueError("scrollbar must be an object")
            if set(scrollbar_payload) - set(CHROME_SCROLLBAR_SLOTS):
                raise ValueError("unknown scrollbar slot")
            scrollbar = {
                slot: _checked_color(scrollbar_payload[slot])
                for slot in CHROME_SCROLLBAR_SLOTS
                if slot in scrollbar_payload
            } or None

        bubble_text_payload = payload.get("bubble_text")
        bubble_text: dict[str, str] | None = None
        if bubble_text_payload is not None:
            if not isinstance(bubble_text_payload, dict):
                raise ValueError("bubble_text must be an object")
            if set(bubble_text_payload) - set(CHROME_BUBBLE_TEXT_SLOTS):
                raise ValueError("unknown bubble_text slot")
            bubble_text = {
                slot: _checked_color(bubble_text_payload[slot])
                for slot in CHROME_BUBBLE_TEXT_SLOTS
                if slot in bubble_text_payload
            } or None

        shadow_payload = payload.get("shadow")
        font_payload = payload.get("font")
        chrome = cls(
            radii=radii,
            shadow=None if shadow_payload is None else ThemeShadow.from_payload(shadow_payload),
            borders=borders,
            surfaces=surfaces,
            bubble_text=bubble_text,
            scrollbar=scrollbar,
            font=None if font_payload is None else ThemeFont.from_payload(font_payload),
        )
        if not any(
            (chrome.radii, chrome.shadow, chrome.borders, chrome.surfaces, chrome.bubble_text, chrome.scrollbar, chrome.font)
        ):
            raise ValueError("empty chrome")
        return chrome

    def to_public(self) -> dict[str, Any]:
        public: dict[str, Any] = {}
        if self.radii:
            public["radii"] = dict(self.radii)
        if self.shadow is not None:
            public["shadow"] = {
                "x": self.shadow.x,
                "y": self.shadow.y,
                "blur": self.shadow.blur,
                "spread": self.shadow.spread,
                "color": self.shadow.color,
            }
        if self.borders:
            public["borders"] = {
                slot: {"color": border.color, "width": border.width}
                for slot, border in self.borders.items()
            }
        if self.surfaces:
            public["surfaces"] = {
                slot: {field: getattr(surface, field) for field in CHROME_SURFACE_FIELDS if getattr(surface, field) is not None}
                for slot, surface in self.surfaces.items()
            }
        if self.bubble_text:
            public["bubble_text"] = dict(self.bubble_text)
        if self.scrollbar:
            public["scrollbar"] = dict(self.scrollbar)
        if self.font is not None:
            public["font"] = {
                field: getattr(self.font, field)
                for field in ("size", "family")
                if getattr(self.font, field) is not None
            }
        return public


class ThemeDocument(BaseModel):
    """The parsed ``theme.json`` of a package."""

    model_config = ConfigDict(strict=True, extra="forbid")

    schema_version: int
    name: str
    light: ThemePalette
    dark: ThemePalette
    material: ThemeMaterial | None = None

    @field_validator("schema_version")
    @classmethod
    def _validate_schema_version(cls, value: int) -> int:
        if value != SCHEMA_VERSION:
            raise ValueError("unsupported schema version")
        return value

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if not value or len(value) > 64:
            raise ValueError("invalid theme name")
        return value


class ThemeValidationError(ValueError):
    """A package failed validation. ``reason`` is a stable machine-readable code."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


# ---------------------------------------------------------------------------
# Storage layout
# ---------------------------------------------------------------------------


_ROOT_CACHE: tuple[str, Path] | None = None
# (mtime_ns, size) keyed caches: the theme files are append-only artifacts, so a
# changed stamp is the only way their content can change.
_INDEX_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
_ASSETS_INDEX_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
_SNAPSHOT_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any], bytes, str]] = {}


def _stat_key(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def theme_root() -> Path:
    """Directory holding every stored theme (created on demand)."""
    global _ROOT_CACHE
    base = str(get_config_manager().app_docs_dir)
    if _ROOT_CACHE is not None and _ROOT_CACHE[0] == base:
        root = _ROOT_CACHE[1]
    else:
        root = Path(base) / THEME_DIRECTORY_NAME
        _ROOT_CACHE = (base, root)
    if not root.is_dir():
        root.mkdir(parents=True, exist_ok=True)
    return root


def _index_path(root: Path) -> Path:
    return root / "index.json"


def _read_index(root: Path) -> dict[str, Any]:
    path = _index_path(root)
    key = str(path)
    stat = _stat_key(path)
    if stat is None:
        _INDEX_CACHE.pop(key, None)
        return {}
    cached = _INDEX_CACHE.get(key)
    if cached is not None and cached[0] == stat:
        return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    _INDEX_CACHE[key] = (stat, data)
    return data


def _write_index(root: Path, index: dict[str, Any]) -> None:
    path = _index_path(root)
    payload = json.dumps(index, ensure_ascii=False, separators=(",", ":"))
    path.write_text(payload, encoding="utf-8")
    stat = _stat_key(path)
    if stat is not None:
        _INDEX_CACHE[str(path)] = (stat, index)
    else:  # pragma: no cover - write succeeded but the stamp is gone
        _INDEX_CACHE.pop(str(path), None)


def _theme_dir(root: Path, theme_id: str) -> Path:
    return root / theme_id


def _snapshot_path(theme_dir: Path) -> Path:
    return theme_dir / "snapshot.json"


def _stored_theme_json_path(theme_dir: Path) -> Path:
    return theme_dir / "theme.json"


def _assets_dir(root: Path) -> Path:
    return root / "assets"


def _assets_index_path(assets_dir: Path) -> Path:
    return assets_dir / "index.json"


def _read_assets_index(assets_dir: Path) -> dict[str, dict[str, str]]:
    path = _assets_index_path(assets_dir)
    key = str(path)
    stat = _stat_key(path)
    if stat is None:
        _ASSETS_INDEX_CACHE.pop(key, None)
        return {}
    cached = _ASSETS_INDEX_CACHE.get(key)
    if cached is not None and cached[0] == stat:
        return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    _ASSETS_INDEX_CACHE[key] = (
        stat,
        {name: value for name, value in data.items() if isinstance(value, dict)},
    )
    return _ASSETS_INDEX_CACHE[key][1]


def _write_assets_index(assets_dir: Path, index: dict[str, dict[str, str]]) -> None:
    path = _assets_index_path(assets_dir)
    path.write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def _atomic_write(path: Path, data: bytes) -> None:
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_bytes(data)
    tmp_path.replace(path)


# ---------------------------------------------------------------------------
# Package validation
# ---------------------------------------------------------------------------


def _check_entry_name(name: str) -> None:
    if not name or name != name.strip():
        raise ThemeValidationError("bad_zip", "empty or padded entry name")
    if name != Path(name).name or Path(name).is_absolute():
        raise ThemeValidationError("bad_zip", f"entry not a flat file name: {name}")
    if "\\" in name or "\x00" in name:
        raise ThemeValidationError("bad_zip", f"invalid entry name: {name}")


def _validate_package(data: bytes) -> tuple[ThemeDocument, dict[str, bytes]]:
    """Validate package bytes; return the parsed document and entry payloads."""
    if not data:
        raise ThemeValidationError("not_a_theme_package", "empty package")
    if len(data) > MAX_PACKAGE_BYTES:
        raise ThemeValidationError("package_too_large", "package exceeds 32 MiB")

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise ThemeValidationError("not_a_theme_package", f"not a zip archive: {exc}") from exc

    with archive:
        infos = archive.infolist()
        if not infos:
            raise ThemeValidationError("bad_zip", "package has no entries")
        if len(infos) > MAX_PACKAGE_ENTRIES:
            raise ThemeValidationError("bad_zip", f"too many entries: {len(infos)}")
        entries: dict[str, bytes] = {}
        for info in infos:
            _check_entry_name(info.filename)
            if info.is_dir():
                raise ThemeValidationError("bad_zip", f"directory entry not allowed: {info.filename}")
            if info.filename in entries:
                raise ThemeValidationError("bad_zip", f"duplicate entry: {info.filename}")
            try:
                payload = archive.read(info)
            except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
                raise ThemeValidationError("bad_zip", f"unreadable entry {info.filename}: {exc}") from exc
            entries[info.filename] = payload

    if THEME_JSON_NAME not in entries:
        raise ThemeValidationError("theme_json_invalid", "missing theme.json")
    raw_theme_json = entries[THEME_JSON_NAME]
    if len(raw_theme_json) > MAX_THEME_JSON_BYTES:
        raise ThemeValidationError("theme_json_invalid", "theme.json exceeds 8 KiB")
    try:
        document = json.loads(raw_theme_json.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ThemeValidationError("theme_json_invalid", f"theme.json is not UTF-8 JSON: {exc}") from exc
    try:
        theme = ThemeDocument.model_validate(document)
    except Exception as exc:  # pydantic ValidationError
        raise ThemeValidationError("theme_json_invalid", f"theme.json failed schema: {exc}") from exc

    referenced: set[str] = set()
    for palette in (theme.light, theme.dark):
        image_name = palette.background_image
        if image_name is None:
            continue
        if image_name not in entries:
            raise ThemeValidationError("image_missing", f"referenced image missing: {image_name}")
        if image_name in referenced:
            continue
        referenced.add(image_name)
        payload = entries[image_name]
        if len(payload) > MAX_IMAGE_BYTES:
            raise ThemeValidationError("image_too_large", f"image exceeds 4 MiB: {image_name}")
        if Path(image_name).suffix.lower() not in IMAGE_EXTENSIONS:
            raise ThemeValidationError("unsupported_image", f"unsupported image type: {image_name}")

    extras = [name for name in entries if name != THEME_JSON_NAME and name not in referenced]
    if extras:
        raise ThemeValidationError("image_unreferenced", f"unreferenced entries: {', '.join(sorted(extras))}")

    return theme, entries


# ---------------------------------------------------------------------------
# Snapshot compilation
# ---------------------------------------------------------------------------


def _palette_public_fields(palette: ThemePalette) -> dict[str, Any]:
    """Palette fields the frontend loader understands (image name -> content id)."""
    fields: dict[str, Any] = {}
    for key in ("accent", "surface", "text", "assistant_bubble", "user_bubble", "tint"):
        value = getattr(palette, key)
        if value is not None:
            fields[key] = value
    for key in ("panel_opacity", "bubble_opacity", "blur_px"):
        value = getattr(palette, key)
        if value is not None:
            fields[key] = value
    if palette.gradients:
        fields["gradients"] = {
            slot: {
                "angle": gradient.angle,
                "stops": [[stop.color, stop.offset] for stop in gradient.stops],
            }
            for slot, gradient in palette.gradients.items()
        }
    if palette.chrome:
        fields["chrome"] = palette.chrome.to_public()
    return fields


def _build_snapshot(
    theme: ThemeDocument,
    image_ids: dict[str, str],
) -> dict[str, Any]:
    snapshot: dict[str, Any] = {"version": SNAPSHOT_VERSION}
    for mode in ("light", "dark"):
        fields = _palette_public_fields(getattr(theme, mode))
        image_name = getattr(theme, mode).background_image
        if image_name is not None:
            fields["background_image_id"] = image_ids[image_name]
        snapshot[mode] = fields
    if theme.material is not None:
        snapshot["material"] = theme_material.build_material(
            theme.material.preset, theme.material.quality
        )
    return snapshot


def _normalize_stored_theme_json(theme: ThemeDocument) -> dict[str, Any]:
    """Stored theme.json: same shape, image names replaced by content ids."""
    document: dict[str, Any] = {
        "schema_version": theme.schema_version,
        "name": theme.name,
    }
    for mode in ("light", "dark"):
        fields = _palette_public_fields(getattr(theme, mode))
        document[mode] = fields
    if theme.material is not None:
        document["material"] = {"preset": theme.material.preset, "quality": theme.material.quality}
    return document


# ---------------------------------------------------------------------------
# Public store API
# ---------------------------------------------------------------------------


def import_package(data: bytes) -> dict[str, Any]:
    """Validate and store a ``.neko-theme`` package; returns ``{theme_id, name}``.

    Idempotent: when a package with the same bytes is already stored the
    unpacked copy is reused and only the active pointer moves.
    """
    theme, entries = _validate_package(data)
    theme_id = hashlib.sha256(data).hexdigest()

    root = theme_root()
    theme_dir = _theme_dir(root, theme_id)
    if not _snapshot_path(theme_dir).is_file():
        # No staging directory dance: every file is written atomically and
        # snapshot.json is written last, so its existence marks a complete
        # theme. A partially written directory (interrupted import) simply
        # lacks snapshot.json and is fully rewritten by the next import.
        theme_dir.mkdir(parents=True, exist_ok=True)

        image_ids: dict[str, str] = {}
        assets_dir = _assets_dir(root)
        assets_index = _read_assets_index(assets_dir)
        assets_changed = False
        for image_name in sorted(
            name
            for name in entries
            if name != THEME_JSON_NAME
        ):
            payload = entries[image_name]
            image_id = hashlib.sha256(payload).hexdigest()
            image_ids[image_name] = image_id
            ext = Path(image_name).suffix.lower()
            target = assets_dir / f"{image_id}{ext}"
            if target.is_file():
                if image_id not in assets_index:
                    assets_index[image_id] = {"ext": ext, "mime": IMAGE_MIME_TYPES[ext]}
                    assets_changed = True
            else:
                assets_dir.mkdir(parents=True, exist_ok=True)
                _atomic_write(target, payload)
                assets_index[image_id] = {"ext": ext, "mime": IMAGE_MIME_TYPES[ext]}
                assets_changed = True

        stored = _normalize_stored_theme_json(theme)
        for mode in ("light", "dark"):
            image_name = getattr(theme, mode).background_image
            if image_name is not None:
                stored[mode]["background_image_id"] = image_ids[image_name]

        snapshot = _build_snapshot(theme, image_ids)

        _atomic_write(theme_dir / THEME_JSON_NAME, json.dumps(stored, ensure_ascii=False).encode("utf-8"))
        # snapshot.json last: its presence marks the theme directory complete.
        _atomic_write(
            _snapshot_path(theme_dir),
            json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        )
        if assets_changed:
            _write_assets_index(assets_dir, assets_index)

    index = _read_index(root)
    index["active"] = theme_id
    _write_index(root, index)
    return {"theme_id": theme_id, "name": theme.name}


def reset() -> None:
    """Clear the active theme (back to host default appearance)."""
    root = theme_root()
    index = _read_index(root)
    index["active"] = None
    _write_index(root, index)


def active_theme_id() -> str | None:
    root = theme_root()
    active = _read_index(root).get("active")
    if not isinstance(active, str) or not _IMAGE_ID_RE.match(active):
        return None
    if not _snapshot_path(_theme_dir(root, active)).is_file():
        return None
    return active


def _snapshot_payload(theme_id: str, path: Path) -> tuple[dict[str, Any], bytes, str] | None:
    """Parsed snapshot, its canonical JSON body and its ETag (cached per file stamp)."""
    key = str(path)
    stat = _stat_key(path)
    if stat is None:
        _SNAPSHOT_CACHE.pop(key, None)
        return None
    cached = _SNAPSHOT_CACHE.get(key)
    if cached is not None and cached[0] == stat:
        return cached[1], cached[2], cached[3]
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if len(raw) > MAX_SNAPSHOT_BYTES:
        return None
    try:
        snapshot = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(snapshot, dict) or snapshot.get("version") != SNAPSHOT_VERSION:
        return None
    body = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    etag = '"' + hashlib.sha256(body).hexdigest() + '"'
    _SNAPSHOT_CACHE[key] = (stat, snapshot, body, etag)
    return snapshot, body, etag


def active_snapshot() -> dict[str, Any] | None:
    """The compiled snapshot served by ``GET /api/appearance/theme.json``."""
    payload = active_snapshot_payload()
    return None if payload is None else payload[0]


def active_snapshot_payload() -> tuple[dict[str, Any], bytes, str] | None:
    """Snapshot plus the exact bytes/ETag the HTTP route needs."""
    theme_id = active_theme_id()
    if theme_id is None:
        return None
    return _snapshot_payload(theme_id, _snapshot_path(_theme_dir(theme_root(), theme_id)))


def list_themes() -> list[dict[str, Any]]:
    """Every stored theme: ``[{id, name, active}]``."""
    root = theme_root()
    active = active_theme_id()
    themes: list[dict[str, Any]] = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.name == "assets":
            continue
        if not _IMAGE_ID_RE.match(entry.name):
            continue
        if not _snapshot_path(entry).is_file():
            continue  # incomplete/partial import directory
        theme_json = entry / THEME_JSON_NAME
        try:
            data = json.loads(theme_json.read_text(encoding="utf-8"))
            name = data.get("name")
        except (OSError, ValueError):
            continue
        if not isinstance(name, str) or not name:
            continue
        themes.append({"id": entry.name, "name": name, "active": entry.name == active})
    return themes


def resolve_image_with_mime(image_id: str) -> tuple[Path, str] | None:
    """Absolute path and MIME type of a stored background image, or None."""
    if not _IMAGE_ID_RE.match(image_id):
        return None
    assets_dir = _assets_dir(theme_root())
    record = _read_assets_index(assets_dir).get(image_id)
    if not isinstance(record, dict):
        return None
    ext = record.get("ext")
    mime = record.get("mime")
    if ext not in IMAGE_EXTENSIONS or mime != IMAGE_MIME_TYPES.get(ext):
        return None
    path = (assets_dir / f"{image_id}{ext}").resolve()
    try:
        path.relative_to(assets_dir.resolve())
    except ValueError:
        return None
    if not path.is_file():
        return None
    return path, mime


def resolve_image(image_id: str) -> Path | None:
    """Absolute path of a stored background image (content-addressed), or None."""
    resolved = resolve_image_with_mime(image_id)
    return None if resolved is None else resolved[0]


def image_mime_type(image_id: str) -> str | None:
    """MIME type of a stored background image, or None."""
    if not _IMAGE_ID_RE.match(image_id):
        return None
    assets_index = _read_assets_index(_assets_dir(theme_root()))
    record = assets_index.get(image_id)
    if not isinstance(record, dict):
        return None
    mime = record.get("mime")
    ext = record.get("ext")
    if ext not in IMAGE_EXTENSIONS or mime != IMAGE_MIME_TYPES.get(ext):
        return None
    return mime
