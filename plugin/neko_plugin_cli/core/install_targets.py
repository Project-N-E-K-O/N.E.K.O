"""Target-directory rules shared by the package installer and unpacker."""

from __future__ import annotations

import shutil
from pathlib import Path

from plugin.neko_plugin_cli.core.fs_links import is_link


def check_target(target: Path, root: Path, *, label: str) -> Path:
    """Return ``target`` resolved, after refusing a link at it or a path outside ``root``.

    A link planted at the target defeats ``exists()`` when it is dangling, and
    ``resolve()`` then points every extracted member elsewhere. It is refused
    outright, so a link to a free name inside the root is not followed either.
    """
    if is_link(target) or target.exists():
        raise FileExistsError(f"{label} already exists: {target.name}")
    resolved = target.resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError:
        raise ValueError(f"{label} resolves outside {root.name}: {target.name}") from None
    return resolved


class CreatedTargets:
    """The directories one operation created, so a failure can undo exactly those.

    A directory is recorded as soon as it has been created, never earlier, so
    the undo never removes a directory the operation did not make. A target
    that is already recorded is reused instead of created again: the plugin
    directory and the profile directory are the same one when both roots are
    the same and the names match.
    """

    def __init__(self) -> None:
        self._created: set[Path] = set()

    def __contains__(self, target: Path) -> bool:
        return target in self._created

    def create(self, target: Path, root: Path, *, label: str) -> Path:
        """Check ``target`` and create it at once, unless this operation already did."""
        if target in self._created:
            return target
        resolved = check_target(target, root, label=label)
        # Creating the directory right after the check leaves no gap in which a
        # link could replace the checked target. A directory that exists here
        # was not made by this operation and is reported as a conflict.
        resolved.mkdir(parents=True, exist_ok=False)
        self._created.add(resolved)
        return resolved

    def undo(self) -> None:
        """Remove what this operation created; nothing else is touched."""
        for created in self._created:
            shutil.rmtree(created, ignore_errors=True)
        self._created.clear()
