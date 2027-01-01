"""Prepare the offline tutorial voices. Run with uv run --no-sync python scripts/tutorial_audio.py."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import tarfile
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
PACKS = ROOT / "assets/tutorial-audio"
STATIC = ROOT / "static"
LANGUAGES = ("en", "es", "ja", "ko", "pt", "ru", "zh-CN", "zh-TW")
# The plugin-manager's cross-window guide still needs these five recordings.
GUIDE_LOCALES = {"zh-CN": "zh", "en": "en", "ja": "ja", "ko": "ko", "ru": "ru"}
GUIDE_NAMES = (
    "有了它们，我不光能看.mp3",
    "喵！现在是人家的教学.mp3",
    "真是的，又在乱动鼠标.mp3",
    "最后警告一次喵！你要.mp3",
    "人家已经忍你很久了！.mp3",
)
MAX_FILE = 4 * 1024 * 1024


def inventory(static: Path) -> dict[str, list[str]]:
    """Derive the allowed archive members from the shipped dialogue, never the directory contents."""
    by_language = {}
    common_keys = None
    for lang in LANGUAGES:
        dialogue = static / f"tutorial/yui15/dialogue/{lang}.json"
        lines = json.loads(dialogue.read_text(encoding="utf-8"))
        if not isinstance(lines, dict) or not lines or any(not re.fullmatch(r"[012]-[0-9]{3,4}", k) for k in lines):
            raise ValueError(f"Invalid tutorial voice keys: {dialogue}")
        if common_keys is None:
            common_keys = lines.keys()
        if lines.keys() != common_keys:
            raise ValueError(f"Different tutorial voice keys in {lang}: {lines.keys() ^ common_keys}")
        paths = [f"assets/tutorial/yui15/{lang}/{key}.mp3" for key in lines]
        paths.append(f"tutorial/encounter/voices/{lang}.js")
        if lang in GUIDE_LOCALES:
            paths.extend(f"assets/tutorial/guide-audio/{GUIDE_LOCALES[lang]}/{name}" for name in GUIDE_NAMES)
        by_language[lang] = sorted(paths)
    return by_language


def write_if_changed(target: Path, data: bytes, *, check: bool) -> bool:
    if target.is_file() and target.stat().st_size == len(data) and target.read_bytes() == data:
        return False
    if check:
        raise ValueError(f"Missing or outdated tutorial resource: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    fp = NamedTemporaryFile(dir=target.parent, delete=False)
    temp = Path(fp.name)
    try:
        with fp:
            fp.write(data)
        temp.chmod(0o644)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return True


def encode(static: Path, names: list[str]) -> bytes:
    """Stable member ordering, permissions and timestamps keep unchanged packs out of diffs."""
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0, compresslevel=6) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT, encoding="utf-8") as archive:
            for name in names:
                path = static / name
                if not path.is_file() or path.is_symlink() or not 0 < path.stat().st_size <= MAX_FILE:
                    raise ValueError(f"Missing or invalid tutorial recording: {path}")
                member = tarfile.TarInfo(name)
                member.size = path.stat().st_size
                with path.open("rb") as fp:
                    archive.addfile(member, fp)
    return out.getvalue()


def decode(data: bytes, names: list[str]) -> dict[str, bytes]:
    """Only read the expected regular files. No filesystem paths come from a tar header."""
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz", encoding="utf-8", errors="strict") as archive:
        for member in archive:
            name = member.name
            if (name not in names or name in files or member.type != tarfile.REGTYPE
                    or member.sparse is not None or not 0 < member.size <= MAX_FILE):
                raise ValueError(f"Invalid tutorial archive member: {name!r}")
            with archive.extractfile(member) as fp:
                files[name] = fp.read()
    if files.keys() != set(names):
        raise ValueError(f"Missing tutorial archive members: {set(names) - files.keys()}")
    return files


def prepare(static: Path = STATIC, packs: Path = PACKS, *, pack: bool = False, check: bool = False) -> int:
    manifest = packs / "manifest.json"
    expected = inventory(static)
    if pack:
        archives = {f"{lang}.tar.gz": encode(static, names) for lang, names in expected.items()}
        for lang, names in expected.items():
            decode(archives[lang + ".tar.gz"], names)
        hashes = {name: hashlib.sha256(data).hexdigest() for name, data in archives.items()}
        changed = sum(write_if_changed(packs / name, data, check=False) for name, data in archives.items())
        write_if_changed(manifest, (json.dumps(hashes, indent=2) + "\n").encode(), check=False)
        return changed

    hashes = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(hashes, dict) or hashes.keys() != {lang + ".tar.gz" for lang in LANGUAGES}:
        raise ValueError(f"Invalid tutorial pack manifest: {manifest}")
    # Validate the entire set before replacing any output. An invalid source
    # must fail the build even if a previous extraction is still present.
    files = {}
    for lang, names in expected.items():
        name = lang + ".tar.gz"
        data = (packs / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != hashes[name]:
            raise ValueError(f"Tutorial pack checksum mismatch: {name}")
        files.update(decode(data, names))
    root = static.resolve()
    for directory in {Path(name).parent for name in files}:
        if (static / directory).resolve() != root / directory:
            raise ValueError(f"Invalid tutorial directory: {directory}")
    for name in files:
        if (static / name).is_symlink():
            raise ValueError(f"Invalid tutorial output: {name}")
    return sum(write_if_changed(static / name, data, check=check) for name, data in files.items())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--pack", action="store_true", help="Rebuild archives from reviewed recordings")
    modes.add_argument("--check", action="store_true", help="Validate source and output without writing")
    parser.add_argument("--static-root", type=Path, default=STATIC, help="Static directory of the build to verify")
    args = parser.parse_args()
    if args.static_root != STATIC and not args.check:
        parser.error("--static-root requires --check")
    changed = prepare(args.static_root, pack=args.pack, check=args.check)
    print(f"[tutorial-audio] verified {len(LANGUAGES)} languages, updated {changed} files")


if __name__ == "__main__":
    main()
