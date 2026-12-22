"""Read workspace dependency versions without relying on a local npm installation."""

import json
from pathlib import Path, PurePosixPath


def locked_workspace_version(
    workspace: str, dependency: str, *, root: Path = Path(__file__).resolve().parents[2]
) -> str:
    """Resolve a direct production dependency from the nearest npm lock entry."""
    packages = json.loads((root / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    directory = PurePosixPath(workspace)
    manifest = json.loads((root / directory / "package.json").read_text(encoding="utf-8"))
    required = manifest["dependencies"][dependency]
    assert packages[workspace]["dependencies"][dependency] == required, (
        f"{workspace} dependency {dependency} differs from the root lockfile"
    )
    # A nested copy masks a hoisted one. Do not search other workspaces or
    # fall through a present but incomplete entry to an unrelated version.
    for ancestor in (directory, *directory.parents):
        key = (ancestor / "node_modules" / dependency).as_posix()
        if key in packages:
            version = packages[key].get("version")
            assert isinstance(version, str) and version, f"Missing version at {key}"
            return version
    raise AssertionError(f"No locked {dependency} accessible from {workspace}")
