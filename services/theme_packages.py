"""Validate, store and render data-only theme packages."""

import hashlib
import io
import json
import re
import stat
import threading
import warnings
import zipfile
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image

from utils.file_utils import atomic_write_bytes, atomic_write_text

FORMAT_VERSION = 1
MAX_PACKAGE_BYTES = 8 * 1024 * 1024
_MAX_TOTAL_BYTES = 24 * 1024 * 1024
_MAX_IMAGE_BYTES = 4 * 1024 * 1024
_MAX_JSON_BYTES = 128 * 1024
_MAX_ENTRIES = 300
_MAX_IMAGE_PIXELS = 16_000_000
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_IMAGE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,119}\.(?:png|jpe?g|webp|gif)", re.I)
_IMAGE_REF = re.compile(r"""url\((?:"images/([^"]+)"|'images/([^']+)'|images/([^\s()]+))\)""")
_IMAGE_FORMATS = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP", ".gif": "GIF"}
_COLOR_FUNCTION = re.compile(r"(rgba?|hsla?)\(\s*([0-9.,%\s+-]+)\)")
_HEX_COLOR = re.compile(r"#(?:[0-9a-f]{3}|[0-9a-f]{4}|[0-9a-f]{6}|[0-9a-f]{8})", re.I)
_NUMBER = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?|\.[0-9]+")
_GRADIENT = re.compile(r"linear-gradient\((.*)\)")
_STOP = re.compile(r"(?P<color>.*?)(?:\s+(?P<position>[0-9.]+)%)?")
_GRADIENTS = frozenset({"--nts-ai-bubble-gradient", "--nts-user-bubble-gradient"})
_COLORS = frozenset({
    "--nts-accent", "--nts-chat-bg", "--nts-ai-bubble-bg", "--nts-ai-bubble-text",
    "--nts-user-bubble-bg", "--nts-user-bubble-text", "--nts-tool-bubble-bg",
    "--nts-tool-bubble-text", "--nts-topbar-bg", "--nts-topbar-text",
    "--nts-glass-tint",
    "--nts-chrome-surface", "--nts-chrome-ink",
})
_CHOICES = {
    "--nts-chat-bg-fit": frozenset({"cover", "contain"}),
    "--nts-chat-bg-position": frozenset({"center", "top", "bottom", "left", "right"}),
    "--nts-chat-bg-repeat": frozenset({"no-repeat", "repeat", "repeat-x", "repeat-y"}),
}
_LIMITS = {
    "--nts-chat-opacity": ("", 1),
    "--nts-bubble-radius": ("px", 32),
}
_BLUR_KEY = "--nts-chat-blur"
_IMAGE_KEY = "--nts-chat-bg-image"
_TOKENS = _COLORS | _CHOICES.keys() | _LIMITS.keys() | _GRADIENTS | {_BLUR_KEY, _IMAGE_KEY}
_store_lock = threading.Lock()


class ThemePackageError(ValueError):
    """A portable error code for the host import UI."""


@dataclass(frozen=True)
class ThemePackage:
    info: dict
    light: dict[str, str]
    dark: dict[str, str]
    images: dict[str, tuple[bytes, str]]

    def stylesheet(self) -> str:
        def rule(selector, palette):
            declarations = []
            for key, value in palette.items():
                if key == _IMAGE_KEY and value != "none":
                    value = f'url("/api/theme-packages/image/{self.info["sha256"]}/{value}")'
                declarations.append(f"{key}:{value}")
            if "--nts-chat-opacity" in palette:
                declarations.append("--neko-chat-opacity-factor:var(--nts-chat-opacity)!important")
            if "--nts-chat-bg" in palette and "--nts-ai-bubble-text" in palette:
                declarations.append("--chat-theme-compact-text:var(--nts-ai-bubble-text)")
            return f"{selector}{{{';'.join(declarations)}}}"

        return "\n".join((
            rule(':root:not([data-theme="dark"])', self.light),
            rule(':root[data-theme="dark"]', self.dark),
        ))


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
    for key, limit in (("name", 120), ("author", 120), ("version", 64), ("description", 1024)):
        value = manifest.get(key)
        if not isinstance(value, str) or len(value) > limit or any(
            (ord(ch) < 32 and ch != "\n") or 0xD800 <= ord(ch) <= 0xDFFF for ch in value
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
            if len(entries) > _MAX_ENTRIES or sum(item.file_size for item in entries) > _MAX_TOTAL_BYTES:
                raise ThemePackageError("tooLarge")
            for entry in entries:
                name = entry.orig_filename
                if (
                    name != entry.filename or name.casefold() in seen or entry.flag_bits & 1
                    or entry.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
                ):
                    raise ThemePackageError("invalid")
                seen.add(name.casefold())
                kind = stat.S_IFMT(entry.external_attr >> 16)
                if name == "images/" and entry.is_dir() and kind in {0, stat.S_IFDIR}:
                    continue
                if kind not in {0, stat.S_IFREG}:
                    raise ThemePackageError("invalid")
                if name in {"manifest.json", "theme.json", "README.txt"}:
                    limit = _MAX_JSON_BYTES
                elif name.startswith("images/") and _IMAGE.fullmatch(name[7:]):
                    limit = _MAX_IMAGE_BYTES
                else:
                    raise ThemePackageError("invalid")
                result[name] = _read_entry(archive, entry, limit)
    except (OSError, RuntimeError, EOFError, UnicodeError, zipfile.BadZipFile, zlib.error) as exc:
        raise ThemePackageError("invalid") from exc
    return result


def _image(data: bytes, name: str) -> tuple[bytes, str]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                expected = _IMAGE_FORMATS[Path(name).suffix.lower()]
                if image.format != expected or image.width * image.height > _MAX_IMAGE_PIXELS:
                    raise ThemePackageError("invalid")
                image.verify()
    except (OSError, SyntaxError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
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
    if function.startswith("rgb") and len({part.endswith("%") for part in parts[:3]}) != 1:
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
    stops = re.split(r",\s*(?![^()]*\))", match[1])
    if stops[0].endswith("deg"):
        angle = stops.pop(0).strip().removesuffix("deg")
        if not _NUMBER.fullmatch(angle) or float(angle) > 360:
            return False
    if not 2 <= len(stops) <= 8:
        return False
    for stop in stops:
        color, position = _STOP.fullmatch(stop.strip()).groups()
        if not _color(color) or (position is not None and (
            not _NUMBER.fullmatch(position) or float(position) > 100
        )):
            return False
    return True


def _palette(raw: object, images: dict) -> dict[str, str]:
    if not isinstance(raw, dict):
        raise ThemePackageError("invalid")
    result = {}
    for key, value in raw.items():
        if key not in _TOKENS:
            continue
        if not isinstance(value, str) or len(value) > 256:
            raise ThemePackageError("invalid")
        value = value.strip()
        if key in _COLORS:
            valid = _color(value)
        elif key in _GRADIENTS:
            if value == "none":
                continue
            valid = _gradient(value)
        elif key == _BLUR_KEY:
            blur = re.fullmatch(r"blur\(\s*([0-9.]+)px\s*\)", value)
            valid = value == "none" or (blur and _NUMBER.fullmatch(blur[1]) and float(blur[1]) <= 24)
        elif key in _CHOICES:
            valid = value in _CHOICES[key]
        elif key in _LIMITS:
            unit, limit = _LIMITS[key]
            number = value.removesuffix(unit)
            valid = value.endswith(unit) and _NUMBER.fullmatch(number) and float(number) <= limit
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


def parse_package(data: bytes) -> ThemePackage:
    if len(data) > MAX_PACKAGE_BYTES:
        raise ThemePackageError("tooLarge")
    entries = _read_archive(data)
    digest = hashlib.sha256(data).hexdigest()
    info = _manifest(entries.get("manifest.json", b""), digest)
    theme = _json_object(entries.get("theme.json", b""))
    images = {path[7:]: _image(item, path) for path, item in entries.items() if path.startswith("images/")}
    return ThemePackage(info, _palette(theme.get("vars"), images), _palette(theme.get("dark_vars"), images), images)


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
                        entry = archive.getinfo("manifest.json")
                        packages.append(_manifest(_read_entry(archive, entry, _MAX_JSON_BYTES), path.stem))
            except (ThemePackageError, OSError, KeyError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error):
                continue
        return sorted(packages, key=lambda item: (item["name"].casefold(), item["sha256"]))

    def active(self) -> ThemePackage | None:
        try:
            with (self.root / "active").open(encoding="ascii") as stream:
                digest = stream.read(65)
            return self.get(digest) if digest else None
        except (OSError, UnicodeError, ThemePackageError):
            return None

    def set_active_package(self, digest: str | None) -> None:
        with _store_lock:
            if digest is not None:
                self.get(digest)
            atomic_write_text(self.root / "active", digest or "")
