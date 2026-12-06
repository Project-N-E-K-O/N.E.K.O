"""Persist what a previous run could not finish.

A failed ``uv sync``, frontend build, or ``npm ci`` must be retried on the next
launch even though the checkout already moved to the new commit (a plain diff
would be empty and the step would look unnecessary).

The record lives outside the checkout by default, or wherever ``[state].path``
points; when the config sits in the repository root the default file name is
ignored by ``.gitignore`` so the launcher never dirties the tree it is about to
update.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from pathlib import Path

from .config import LauncherConfig


@dataclasses.dataclass
class LaunchState:
    deps_pending: bool = False
    frontend_pending: bool = False
    #: Per frontend project: an install still has to be (re)done.
    node_deps_pending: dict[str, bool] = dataclasses.field(default_factory=dict)
    #: HEAD before an update whose diff has not been turned into a saved plan yet.
    #: Cleared only after ``_record_plan`` persisted the work it owes.
    pending_update_base: str = ""
    #: A static-build input changed while dev mode served it; a later build-mode
    #: run must rebuild even though the checkout no longer shows a diff.
    static_build_stale: bool = False

    @classmethod
    def load(cls, path: Path | None) -> LaunchState:
        if path is None:
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(raw, dict):
            return cls()
        node_pending = raw.get("node_deps_pending")
        if not isinstance(node_pending, dict):
            # Older state files have no such field; treat it as empty.
            node_pending = {}
        return cls(
            deps_pending=bool(raw.get("deps_pending")),
            frontend_pending=bool(raw.get("frontend_pending")),
            node_deps_pending={
                str(key): bool(value) for key, value in node_pending.items() if isinstance(key, str)
            },
            pending_update_base=str(raw.get("pending_update_base") or ""),
            static_build_stale=bool(raw.get("static_build_stale")),
        )

    def save(self, path: Path | None) -> None:
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(dataclasses.asdict(self), indent=2) + "\n", encoding="utf-8"
        )
        temporary.replace(path)


def state_path(config: LauncherConfig) -> Path | None:
    """``[state].path`` when configured, else ``<config>.state.json`` next to the config."""
    if config.state_path is not None:
        return config.state_path
    if config.config_path is None:
        return None
    return config.config_path.with_name(config.config_path.stem + ".state.json")


def repo_scoped_path(path: Path, repo: Path) -> Path:
    """A sibling of ``path`` reserved for one checkout: ``<stem>.<repo hash><suffix>``.

    One config reused through ``--repo`` would otherwise point every checkout at the
    same record, and a build that succeeds in one checkout would clear the pending
    build another checkout still owes.
    """
    key = os.path.normcase(str(repo.expanduser().resolve()))
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    return path.with_name(f"{path.stem}.{digest}{path.suffix}")
