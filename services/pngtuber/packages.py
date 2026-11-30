#!/usr/bin/env python3
"""Safely unpack built-in PNGTuber assets for production frontend builds."""

from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import math
import time
import logging
import re
import shutil
import stat
import uuid
import zipfile
from pathlib import Path, PurePosixPath


from .publish import publication_lock, recover_publication


PROJECT_ROOT = Path(__file__).resolve().parents[2]
PACKS_ROOT = PROJECT_ROOT / "frontend" / "pngtuber-packs"
OUTPUT_ROOT = PROJECT_ROOT / "static" / "pngtuber"
MANIFEST_PATH = PACKS_ROOT / "manifest.json"
IMAGE_EXTENSIONS = {".png", ".gif", ".jpg", ".jpeg", ".webp"}
MAX_FILE_SIZE = 50 * 1024 * 1024
MAX_PACKAGE_SIZE = 250 * 1024 * 1024
MAX_ARCHIVE_FILES = 1000
MAX_ARCHIVE_PARTS = 32
MAX_COMBINED_SIZE = 2 * 1024 * 1024 * 1024
MAX_COMBINED_FILES = 10000
CHUNK_SIZE = 1024 * 1024
READY_MARKER = ".builtin-pack-sha256"
logger = logging.getLogger(__name__)


def _safe_relative_path(raw_path: str) -> PurePosixPath | None:
    normalized = (raw_path or "").replace("\\", "/")
    if (
        not normalized
        or normalized.startswith("/")
        or re.match(r"^[a-zA-Z]:", normalized)
    ):
        return None
    path = PurePosixPath(normalized)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        return None
    for part in path.parts:
        if part.endswith((".", " ")) or re.search(r'[<>:"|?*#\x00-\x1f]', part):
            return None
        stem = part.split(".", 1)[0].rstrip(" ").upper()
        if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9\u00b9\u00b2\u00b3]|LPT[1-9\u00b9\u00b2\u00b3]|CONIN\$|CONOUT\$", stem):
            return None
    return path


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as file:
        value = json.load(file)
    if not isinstance(value, dict):
        raise ValueError(f"JSON root must be an object: {path}")
    return value


def _validate_image(path: Path) -> None:
    fingerprint = path.stat()
    _decode_image(path.resolve(), (fingerprint.st_dev, fingerprint.st_ino, fingerprint.st_size,
                                  fingerprint.st_mtime_ns, fingerprint.st_ctime_ns))


@lru_cache(maxsize=8192)
def _decode_image(path: Path, fingerprint: tuple) -> None:
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            image.load()
    except PermissionError:
        raise
    except (OSError, ValueError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError) as error:
        raise ValueError(f"invalid PNGTuber image: {path.name}") from error


def _validate_compatibility_pngs(package_dir: Path) -> None:
    from PIL import Image

    root = package_dir.resolve()
    for relative in ("idle.png", "assets/idle-first.png"):
        path = root / relative
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"missing or unsafe compatibility PNG: {relative}")
        _validate_image(path)
        with Image.open(path) as image:
            if image.format != "PNG":
                raise ValueError(f"invalid compatibility PNG: {relative}")


def _validate_package(package_dir: Path) -> None:
    model = _read_json(package_dir / "model.json")
    if model.get("model_type") != "pngtuber":
        raise ValueError("model.json model_type must be pngtuber")
    config = model.get("pngtuber")
    if not isinstance(config, dict):
        raise ValueError("model.json pngtuber config is missing")

    checked_images = set()
    def validate_image(relative):
        path = package_dir / relative.as_posix()
        if path not in checked_images:
            _validate_image(path)
            checked_images.add(path)

    for key, value in config.items():
        if not key.endswith("_image") or not value:
            continue
        relative = _safe_relative_path(value) if isinstance(value, str) else None
        if relative is None or relative.suffix.lower() not in IMAGE_EXTENSIONS:
            raise ValueError(f"invalid PNGTuber image path: {key}")
        if not (package_dir / relative.as_posix()).is_file():
            raise ValueError(f"missing PNGTuber image: {value}")
        validate_image(relative)

    metadata_name = config.get("layered_metadata") or config.get("metadata")
    metadata_relative = (
        _safe_relative_path(metadata_name) if isinstance(metadata_name, str) else None
    )
    if metadata_relative is None or metadata_relative.suffix.lower() != ".json":
        raise ValueError("invalid layered metadata path")
    metadata = _read_json(package_dir / metadata_relative.as_posix())
    layers = metadata.get("layers")
    if not isinstance(layers, list) or not layers:
        raise ValueError("layered metadata contains no layers")
    for layer in layers:
        image_name = layer.get("image") if isinstance(layer, dict) else None
        relative = (
            _safe_relative_path(image_name) if isinstance(image_name, str) else None
        )
        if relative is None or relative.suffix.lower() not in IMAGE_EXTENSIONS:
            raise ValueError("invalid layered image path")
        if not (package_dir / relative.as_posix()).is_file():
            raise ValueError(f"missing layered image: {image_name}")
        validate_image(relative)

    tracks = metadata.get("tracked_animations", {})
    if not isinstance(tracks, dict):
        raise ValueError("invalid tracked animations")
    reviewed = metadata.get("reviewed_actions")
    if isinstance(reviewed, dict) and reviewed.get("version") == 1:
        count = metadata.get("state_count")
        groups, catalog = reviewed.get("groups"), metadata.get("state_catalog")
        if type(count) is not int or count < 1 or not isinstance(groups, dict) or not isinstance(catalog, list):
            raise ValueError("invalid reviewed metadata")
        if len(catalog) != count or any(not isinstance(row, dict) for row in catalog):
            raise ValueError("invalid reviewed catalog")
        indices = [row.get("state_index") for row in catalog]
        if any(type(i) is not int for i in indices) or sorted(indices) != list(range(count)):
            raise ValueError("invalid reviewed catalog")
        if any(str(i) not in tracks for i in range(count)):
            raise ValueError("missing reviewed track")
        for values in groups.values():
            if not isinstance(values, list) or any(type(i) is not int or not 0 <= i < count for i in values) or len(set(values)) != len(values):
                raise ValueError("invalid reviewed group")
        for track in tracks.values():
            _validate_reviewed_track(track)
        idle = groups.get("idle")
        if not isinstance(idle, list) or not idle or any(tracks[str(i)].get("playback") != "loop" for i in idle):
            raise ValueError("invalid reviewed idle group")
    for track in [metadata.get("tracked_animation"), *tracks.values()]:
        if track is None:
            continue
        if not isinstance(track, dict) or not isinstance(track.get("frames"), list):
            raise ValueError("invalid tracked animation frames")
        for frame in track["frames"]:
            if not isinstance(frame, dict):
                raise ValueError("invalid tracked frame")
            names = [frame.get("image")]
            if frame.get("mouth_patch") is not None:
                patch = frame["mouth_patch"]
                names.append(patch.get("image") if isinstance(patch, dict) else None)
            for name in names:
                relative = _safe_relative_path(name) if isinstance(name, str) else None
                if relative is None or relative.suffix.lower() not in IMAGE_EXTENSIONS:
                    raise ValueError("invalid tracked image path")
                if not (package_dir / relative.as_posix()).is_file():
                    raise ValueError(f"missing tracked image: {name}")
                validate_image(relative)


def _validate_reviewed_track(track):
    def finite(value):
        try:
            return type(value) in (int, float) and math.isfinite(value)
        except OverflowError:
            return False
    if not isinstance(track, dict) or not isinstance(track.get("frames"), list) or not 1 <= len(track["frames"]) <= 2000:
        raise ValueError("invalid reviewed frames")
    if track.get("playback") not in ("once", "loop"):
        raise ValueError("invalid reviewed playback")
    end = 0
    for frame in track["frames"]:
        if not isinstance(frame, dict) or not finite(frame.get("time_ms")) or frame["time_ms"] < 0 or not math.isclose(frame["time_ms"], end, rel_tol=0, abs_tol=1e-6) or not finite(frame.get("duration_ms")) or frame["duration_ms"] <= 0:
            raise ValueError("invalid reviewed timeline")
        if any(not finite(frame.get(key)) for key in ("x", "y")):
            raise ValueError("invalid reviewed mouth position")
        end += frame["duration_ms"]
        if not finite(end):
            raise ValueError("invalid reviewed cumulative duration")
    if not finite(track.get("duration_ms")) or track["duration_ms"] <= 0 or not math.isclose(track["duration_ms"], end, rel_tol=0, abs_tol=1e-6):
        raise ValueError("invalid reviewed duration")
    if track.get("lipsync") is not False:
        crop = track.get("mouth_crop")
        if not isinstance(crop, list) or len(crop) != 4 or not all(finite(v) for v in crop) or min(crop[:2]) < 0 or min(crop[2:]) <= 0:
            raise ValueError("invalid reviewed mouth crop")


def parts_fingerprint(parts: list[dict]) -> str:
    """Bind part names, checksums and declared sizes to one installation marker."""
    return hashlib.sha256(
        json.dumps(parts, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _archive_parts(model: dict) -> list[dict]:
    if not isinstance(model.get("archive_sha256"), str):
        raise ValueError("invalid built-in PNGTuber archive hash")
    parts = model.get("archives")
    if parts is None:
        parts = [
            {
                key: (model.get(key).lower() if key == "archive_sha256" and isinstance(model.get(key), str) else model.get(key))
                for key in ("archive", "archive_sha256", "archive_size", "file_count", "unpacked_size")
                if key != "archive_size" or key in model
            }
        ]
    else:
        if not isinstance(parts, list) or not 1 <= len(parts) <= MAX_ARCHIVE_PARTS:
            raise ValueError("invalid built-in PNGTuber archive parts")
        if any(not isinstance(part, dict) for part in parts):
            raise ValueError("invalid archive part")
        normalized_parts = [
            dict(part, archive_sha256=part["archive_sha256"].lower())
            if isinstance(part.get("archive_sha256"), str) else dict(part)
            for part in parts
        ]
        if str(model.get("archive_sha256") or "").lower() not in {
            parts_fingerprint(parts), parts_fingerprint(normalized_parts)
        }:
            raise ValueError("archive parts fingerprint mismatch")
        if model.get("archive") != parts[0].get("archive"):
            raise ValueError("first archive does not match manifest")
    parts = [
        dict(part, archive_sha256=part["archive_sha256"].lower())
        if isinstance(part.get("archive_sha256"), str) else dict(part)
        for part in parts
    ]
    seen = set()
    for part in parts:
        name = part.get("archive")
        path = _safe_relative_path(name) if isinstance(name, str) else None
        if (
            path is None
            or len(path.parts) != 1
            or path.suffix != ".zip"
            or name != path.as_posix()
        ):
            raise ValueError("invalid built-in PNGTuber archive name")
        if name.casefold() in seen:
            raise ValueError("duplicate archive part")
        seen.add(name.casefold())
        if not isinstance(part.get("archive_sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", part["archive_sha256"]):
            raise ValueError("invalid built-in PNGTuber archive hash")
        count, size = part.get("file_count"), part.get("unpacked_size")
        if (
            type(count) is not int
            or type(size) is not int
            or not 1 <= count <= MAX_ARCHIVE_FILES
            or not 0 <= size <= MAX_PACKAGE_SIZE
        ):
            raise ValueError("archive limits exceeded")
    count = sum(part["file_count"] for part in parts)
    size = sum(part["unpacked_size"] for part in parts)
    if count > MAX_COMBINED_FILES or size > MAX_COMBINED_SIZE:
        raise ValueError("combined archive limits exceeded")
    if model.get("file_count") != count or model.get("unpacked_size") != size:
        raise ValueError("archive totals do not match manifest")
    return parts


def _unpack_model(
    model: dict, packs_root: Path = PACKS_ROOT, output_root: Path = OUTPUT_ROOT
) -> Path:
    folder = model.get("folder")
    folder_path = _safe_relative_path(folder) if isinstance(folder, str) else None
    if (
        folder_path is None
        or len(folder_path.parts) != 1
        or folder != folder_path.as_posix()
    ):
        raise ValueError("invalid built-in PNGTuber folder")
    folder_name = folder_path.name
    compatibility_pngs = re.fullmatch(r"yui-chibi(?:-[0-9a-f]{16})?", folder_name, re.IGNORECASE) is not None

    parts = _archive_parts(model)
    expected_hash = parts[0]["archive_sha256"] if model.get("archives") is None else model["archive_sha256"].lower()

    target_dir = output_root / folder_name
    backup_dir = output_root / f".{folder_name}.backup"
    if backup_dir.is_symlink() or target_dir.is_symlink():
        raise ValueError("unsafe installed package directory")
    if backup_dir.exists():
        if target_dir.exists():
            _cleanup_backup(backup_dir)
        else:
            _rename_installed_directory(backup_dir, target_dir)
    marker = target_dir / READY_MARKER
    existing_files = (
        sum(
            1
            for path in target_dir.rglob("*")
            if path.is_file() and path.name != READY_MARKER
        )
        if target_dir.is_dir()
        else 0
    )
    try:
        if (marker.is_file() and (target_dir / "model.json").is_file()
                and existing_files == model.get("file_count")
                and marker.read_text(encoding="utf-8").strip() == expected_hash):
            if compatibility_pngs:
                _validate_compatibility_pngs(target_dir)
            _validate_package(target_dir)
            print(f"[build_frontend] PNGTuber {folder} up to date, skip")
            return target_dir
    except (ValueError, OSError):
        pass  # An unreadable marker or damaged installation must be rebuilt.

    for part in parts:
        source_archive = packs_root / part["archive"]
        if (
            not source_archive.is_file()
            or _sha256_file(source_archive) != part["archive_sha256"]
        ):
            raise ValueError(f"archive missing or checksum failed: {source_archive}")
        if (
            "archive_size" in part
            and source_archive.stat().st_size != part["archive_size"]
        ):
            raise ValueError(f"archive size mismatch: {source_archive}")

    output_root.mkdir(parents=True, exist_ok=True)
    temp_dir = output_root / f".{folder_name}.{uuid.uuid4().hex}.tmp"
    temp_dir.mkdir()
    try:
        seen: set[str] = set()
        for part in parts:
            source_archive = packs_root / part["archive"]
            with zipfile.ZipFile(source_archive) as archive:
                infos = [info for info in archive.infolist() if not info.is_dir()]
                unpacked_size = sum(info.file_size for info in infos)
                if len(infos) > MAX_ARCHIVE_FILES or unpacked_size > MAX_PACKAGE_SIZE:
                    raise ValueError(f"archive limits exceeded: {part['archive']}")
                if (
                    part.get("file_count") != len(infos)
                    or part.get("unpacked_size") != unpacked_size
                ):
                    raise ValueError(
                        f"archive does not match manifest: {part['archive']}"
                    )

                for info in infos:
                    relative = _safe_relative_path(info.filename)
                    unix_mode = info.external_attr >> 16
                    if relative is None or stat.S_IFMT(unix_mode) == stat.S_IFLNK:
                        raise ValueError(f"unsafe archive path: {info.filename}")
                    normalized = relative.as_posix().casefold()
                    if normalized in seen or info.file_size > MAX_FILE_SIZE:
                        raise ValueError(f"invalid archive member: {info.filename}")
                    seen.add(normalized)
                    destination = (temp_dir / relative.as_posix()).resolve()
                    destination.relative_to(temp_dir.resolve())
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(info) as source, destination.open("xb") as output:
                        shutil.copyfileobj(source, output, CHUNK_SIZE)
        if compatibility_pngs:
            _validate_compatibility_pngs(temp_dir)
        _validate_package(temp_dir)
        (temp_dir / READY_MARKER).write_text(expected_hash, encoding="utf-8")
        if target_dir.exists():
            _rename_installed_directory(target_dir, backup_dir)
        try:
            _rename_installed_directory(temp_dir, target_dir)
        except Exception:
            if backup_dir.exists() and not target_dir.exists():
                _rename_installed_directory(backup_dir, target_dir)
            raise
        if backup_dir.exists():
            _cleanup_backup(backup_dir)
        print(f"[build_frontend] PNGTuber {folder} unpacked")
        return target_dir
    finally:
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)


def _rename_installed_directory(source: Path, target: Path, *, timeout: float = 1.0) -> None:
    """Allow transient Windows reader handles to close before directory replacement."""
    deadline = time.monotonic() + timeout
    delay = 0.01
    while True:
        try:
            source.rename(target)
            return
        except PermissionError as error:
            remaining = deadline - time.monotonic()
            if getattr(error, "winerror", None) not in {5, 32, 33} or remaining <= 0:
                raise
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 0.1)


def _cleanup_backup(path: Path):
    try:
        shutil.rmtree(path)
    except OSError as error:
        logger.warning("Installed PNGTuber retained; backup cleanup deferred: %s", error)


def _install_entry(model: dict, packs_root: Path, output_root: Path) -> Path:
    folder = model.get("folder")
    relative = _safe_relative_path(folder) if isinstance(folder, str) else None
    if relative is None or len(relative.parts) != 1 or folder != relative.as_posix():
        raise ValueError("invalid built-in PNGTuber folder")
    with publication_lock(output_root / folder, "install"):
        if output_root.is_dir():
            for path in output_root.glob(f".{folder}.*.tmp"):
                if re.fullmatch(r"\." + re.escape(folder) + r"\.[0-9a-f]{32}\.tmp", path.name) and not path.is_symlink() and path.is_dir() and time.time() - path.stat().st_mtime > 86400:
                    path.resolve().relative_to(output_root.resolve())
                    _cleanup_backup(path)
        return _unpack_model(model, packs_root, output_root)


def _manifest_models(path: Path) -> list[dict]:
    manifest = _read_json(path)
    models = manifest.get("models")
    if manifest.get("version") != 1 or not isinstance(models, list) or any(not isinstance(m, dict) for m in models):
        raise ValueError("invalid built-in PNGTuber manifest")
    return models


def unpack_model(model: dict, packs_root: Path = PACKS_ROOT, output_root: Path = OUTPUT_ROOT) -> Path:
    with publication_lock(packs_root, "publish", immutable=packs_root.resolve() == PACKS_ROOT.resolve()):
        recover_publication(packs_root)
        # A caller may have read this entry before a concurrent publication or recovery.
        manifest = packs_root / "manifest.json"
        if manifest.is_file():
            models = _manifest_models(manifest)
            listed = next((entry for entry in models if entry.get("folder") == model.get("folder")), None)
            if listed is None:
                raise ValueError("model no longer listed in built-in manifest")
            if listed != model:
                raise ValueError("requested model does not match current built-in manifest; reload the manifest")
        return _install_entry(model, packs_root, output_root)


def unpack_private_model(model: dict, staging_root: Path, output_root: Path) -> Path:
    """Install from a private download stage, which has no concurrent publisher."""
    return _install_entry(model, staging_root, output_root)


def check_optional_build_outputs(catalog: Path, output_root: Path, builtin_models: list[dict]) -> None:
    """Reject optional source assets without deleting local models or edits."""
    if not catalog.is_file():
        return
    rows = _manifest_models(catalog)
    builtin_folders = {model["folder"].casefold() for model in builtin_models}
    root = output_root.resolve()
    targets = []
    for row in rows:
        folder = row["package"]["folder"]
        if not isinstance(folder, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", folder):
            raise ValueError("invalid optional PNGTuber folder")
        if folder.casefold() in builtin_folders:
            raise ValueError("optional PNGTuber overlaps built-in model")
        target = root / folder
        if target.is_symlink() or target.resolve() != target.absolute():
            raise ValueError("unsafe optional PNGTuber build output")
        target.resolve().relative_to(root)
        name = re.escape(folder) + r"(?:-[0-9a-f]{16})?"
        artifacts = re.compile(rf"(?:{name}|\.{name}\.backup|\.{name}\.[0-9a-f]{{32}}\.tmp)", re.IGNORECASE)
        for path in root.iterdir() if root.is_dir() else ():
            if artifacts.fullmatch(path.name):
                if path.is_symlink() or path.resolve() != path.absolute():
                    raise ValueError("unsafe optional PNGTuber build output")
                targets.append(path)
    for target in targets:
        if target.exists():
            raise ValueError(
                f"Optional PNGTuber source resources preserved at {target}. "
                "Move them outside static/pngtuber (for example, to the user PNGTuber "
                "resource directory), and update any character references before rebuilding. "
                "The build will not delete local model files automatically."
            )


def main() -> None:
    # Recovery, manifest read and consumption belong to one non-reentrant publication lock.
    with publication_lock(PACKS_ROOT, "publish", immutable=True):
        recover_publication(PACKS_ROOT)
        models = _manifest_models(MANIFEST_PATH)
        check_optional_build_outputs(OUTPUT_ROOT.parent / "pngtuber-catalog.json", OUTPUT_ROOT, models)
        for model in models:
            _install_entry(model, PACKS_ROOT, OUTPUT_ROOT)
