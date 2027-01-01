"""Package reviewed offline media or verify an existing delivery, via uv run."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import stat
import subprocess
from pathlib import Path
from typing import BinaryIO
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


def manifest(folder: Path | None) -> tuple[Path, list[str]]:
    # Share the exact allowlist and credential checks with the film audit.
    audit = Path(__file__).resolve().parents[2] / "experiments/yui-everyday/shoot/audit.cjs"
    command = ["node", str(audit), "--manifest"]
    if folder is not None:
        command.append(str(folder.resolve(strict=True)))
    checked = subprocess.run(command, stdout=subprocess.PIPE, check=True)
    result = json.loads(checked.stdout)
    root = Path(result["root"]).resolve(strict=True)
    names = result["files"]
    scripts = result["sha256"]
    locales = ("zh-CN", "zh-TW", "en", "ja", "ko", "es", "pt", "ru")
    cuts = ("a", "b", "daily", "live", "meet", "first")
    fixed_files = {
        "index.html", "first-minute.html", "listening.html", "stage.html",
        "found.png", "props.png", "days/index.html",
    }
    for lang in locales:
        fixed_files.update((f"forms/{lang}.js", f"voices/{lang}.js"))
        fixed_files.update(f"clips/{lang}-{cut}.mp4" for cut in cuts)
        fixed_files.update(f"days/{lang}-week{week}.html" for week in (1, 2))
    refs = {name for name in names if name.startswith("days/assets/")}
    if (
        not scripts
        or refs != set(scripts)
        or set(names) != fixed_files | refs
        or len(set(names)) != len(names)
    ):
        raise ValueError("Incomplete release manifest")
    for name in names:
        source = root / name
        if not source.is_relative_to(root) or not source.is_file() or source.resolve(strict=True) != source:
            raise ValueError(f"Invalid release entry {name}")
        if name in scripts:
            expected = scripts[name]
            if not re.fullmatch(r"[0-9a-f]{64}", expected) or name != f"days/assets/{expected[:24]}.js":
                raise ValueError(f"Invalid chapter script manifest entry {name}")
            with source.open("rb") as stream:
                if digest(stream).hex() != expected:
                    raise ValueError(f"Chapter script changed after preflight {name}")
    return root, names


def digest(stream: BinaryIO) -> bytes:
    return hashlib.file_digest(stream, "sha256").digest()


def verify(root: Path, names: list[str], stream: BinaryIO) -> None:
    # Read directly from the ZIP. No temporary extraction or execution.
    stream.seek(0)
    if stream.read(4) != b"PK\x03\x04":
        raise ValueError("Unexpected executable or preamble")
    stream.seek(-22, 2)
    if stream.read(4) != b"PK\x05\x06":
        raise ValueError("Unexpected data after ZIP")
    with ZipFile(stream) as archive:
        if archive.comment or archive.namelist() != names:
            raise ValueError("Unexpected archive entries or comments")
        for item in archive.infolist():
            name = item.filename
            source = root / name
            mode = item.external_attr >> 16
            if (
                item.comment
                or item.extra
                or item.flag_bits & 1
                or stat.S_ISLNK(mode)
                or item.file_size != source.stat().st_size
            ):
                raise ValueError(f"Unexpected ZIP metadata in {name}")
            with archive.open(item) as packed, source.open("rb") as original:
                actual = digest(packed)
                if actual != digest(original):
                    raise ValueError(f"Content mismatch in {name}")
                if name.startswith("days/assets/") and name != f"days/assets/{actual.hex()[:24]}.js":
                    raise ValueError(f"Wrong chapter script in {name}")


def package(folder: Path | None, output: Path) -> None:
    if output.exists():
        raise FileExistsError(output)
    root, names = manifest(folder)
    if output.resolve().is_relative_to(root):
        raise ValueError("Save the ZIP outside the release folder")
    # Exclusive creation protects earlier deliveries even across concurrent runs.
    with output.open("x+b") as stream:
        with ZipFile(stream, "w") as archive:
            for name in names:
                source = root / name
                method = ZIP_STORED if source.suffix in (".mp4", ".png") else ZIP_DEFLATED
                archive.write(source, name, compress_type=method)
        verify(root, names, stream)
    print(f"Verified {len(names)} local files, {output.stat().st_size:,} bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path, nargs="?")
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check the release and, if supplied, an existing ZIP without writing.",
    )
    args = parser.parse_args()
    if args.check:
        root, names = manifest(args.folder)
        if args.output is not None:
            with args.output.open("rb") as stream:
                verify(root, names, stream)
        print(f"Verified {len(names)} files")
    elif args.folder is None or args.output is None:
        parser.error("an input directory and a new ZIP filename are required")
    else:
        package(args.folder, args.output)
