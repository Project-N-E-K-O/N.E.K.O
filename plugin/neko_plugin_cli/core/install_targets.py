"""Target-directory rules shared by the package installer and unpacker."""

from __future__ import annotations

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


def create_target(target: Path, root: Path, *, label: str) -> Path:
    """Check ``target``, then create it at once so no link can be placed in between.

    Between the check and the first write another process could replace the
    target with a link. Creating the directory right after the check closes that
    gap: a directory that already exists here was not made by this call, so it
    is reported as a conflict rather than written through.
    """
    resolved = check_target(target, root, label=label)
    resolved.mkdir(parents=True, exist_ok=False)
    return resolved
