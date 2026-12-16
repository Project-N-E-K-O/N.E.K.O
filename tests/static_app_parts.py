import json
from pathlib import Path
from typing import Any

MANIFEST_FILENAME = "parts-manifest.json"


def _load_manifest_part_paths(directory: Path) -> tuple[Path, ...] | None:
    manifest_path = directory / MANIFEST_FILENAME
    if not manifest_path.is_file():
        return None
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict) and isinstance(data.get("parts"), list), (
        f"invalid parts manifest format in {manifest_path}"
    )
    raw_parts = data["parts"]
    assert raw_parts, f"parts manifest must not be empty: {manifest_path}"
    seen: set[str] = set()
    resolved: list[Path] = []
    for entry in raw_parts:
        assert isinstance(entry, str) and entry.endswith(".js"), (
            f"invalid part filename {entry!r} in {manifest_path}"
        )
        assert Path(entry).name == entry and "/" not in entry and "\\" not in entry, (
            f"manifest part must be a flat filename, got {entry!r} in {manifest_path}"
        )
        assert entry not in seen, f"duplicate part {entry!r} in {manifest_path}"
        seen.add(entry)
        part_path = directory / entry
        assert part_path.is_file(), f"manifest part missing on disk: {part_path}"
        resolved.append(part_path)
    disk_names = {path.name for path in directory.glob("*.js")}
    unlisted = sorted(disk_names - seen)
    assert not unlisted, f"unlisted JavaScript parts in {directory}: {unlisted}"
    return tuple(resolved)


def js_part_paths(directory: Path) -> tuple[Path, ...]:
    manifest_paths = _load_manifest_part_paths(directory)
    if manifest_paths is not None:
        return manifest_paths
    part_paths = tuple(sorted(directory.glob("*.js")))
    assert part_paths, f"no JavaScript parts found under {directory}"
    return part_paths


def read_js_parts(
    directory: Path,
    *,
    encoding: str = "utf-8",
    contract_view: bool = True,
) -> str:
    source = "\n".join(
        path.read_text(encoding=encoding).replace("\r\n", "\n")
        for path in js_part_paths(directory)
    )
    if contract_view:
        # Parts share promoted bindings through a closure-captured `I` object.
        # Static contracts continue to assert the original identifier-level
        # behavior; runtime harnesses load the real files via add_js_parts().
        return source.replace("I.", "")
    return source


def read_path_or_parts(path: Path, *, encoding: str = "utf-8") -> str:
    if path.is_dir():
        return read_js_parts(path, encoding=encoding)
    return path.read_text(encoding=encoding)


def add_js_parts(page: Any, directory: Path) -> None:
    for part_path in js_part_paths(directory):
        page.add_script_tag(path=str(part_path))
