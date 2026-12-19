"""Unpack a bundled Live2D model with UTF-8 names on every build host."""

from __future__ import annotations

import shutil
import sys
import tarfile
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory


def unpack_model(archive: Path, destination: Path) -> None:
    """Publish a fresh model directory only after all its files were read."""
    model = destination.name
    if not model or archive.name != f"{model}.tar.gz" or destination.exists():
        raise ValueError(f"Expected a matching archive and a new model directory: {destination}")

    # The shipped archives store UTF-8 directly in ustar headers. System tar
    # can reject those names on Windows even after switching the console to UTF-8.
    with tarfile.open(archive, "r:gz", encoding="utf-8", errors="strict") as bundle:
        with TemporaryDirectory(dir=destination.parent) as temporary:
            root = Path(temporary) / model
            for entry in bundle:
                parts = entry.name.split("/")
                if (
                    parts[0] != model
                    or "\\" in entry.name
                    or ":" in entry.name
                    or any(
                        not part or part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                        for part in parts
                    )
                    or not (entry.isdir() or entry.isfile())
                ):
                    raise ValueError(f"Invalid Live2D archive entry: {entry.name!r}")
                target = root.joinpath(*parts[1:])
                if entry.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                # As with tar -m, keep fresh mtimes for the launcher's marker.
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.extractfile(entry) as source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
            if not (root / f"{model}.moc3").is_file():
                raise ValueError(f"Missing Live2D model in {archive}")
            root.rename(destination)


if __name__ == "__main__":
    unpack_model(Path(sys.argv[1]), Path(sys.argv[2]))
