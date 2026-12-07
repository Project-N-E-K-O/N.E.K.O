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


class StateLoadError(RuntimeError):
    """An existing state record could not be read safely."""


@dataclasses.dataclass
class LaunchState:
    deps_pending: bool = False
    frontend_pending: bool = False
    #: Per frontend project: an install still has to be (re)done.
    node_deps_pending: dict[str, bool] = dataclasses.field(default_factory=dict)
    #: HEAD before an update whose diff has not been turned into a saved plan yet.
    #: Cleared only after ``_record_plan`` persisted the work it owes.
    pending_update_base: str = ""
    #: Projects whose static bundles need a build once Vite stops serving them.
    #: None means an older record marked a build stale without naming the projects.
    deferred_build_projects: tuple[str, ...] | None = ()

    @property
    def static_build_stale(self) -> bool:
        return self.deferred_build_projects is None or bool(self.deferred_build_projects)

    @classmethod
    def load(cls, path: Path | None) -> LaunchState:
        if path is None:
            return cls()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError) as exc:
            raise StateLoadError(f"无法读取启动状态 {path}：{exc}") from exc
        if not isinstance(raw, dict):
            raise StateLoadError(f"启动状态格式不正确：{path}")
        # Missing keys are valid for older records; malformed values must not
        # silently discard outstanding work.
        node_pending = raw.get("node_deps_pending", {})
        deferred = raw.get("deferred_build_projects", [])
        if (
            not isinstance(node_pending, dict)
            or any(not isinstance(value, bool) for value in node_pending.values())
            or not isinstance(raw.get("pending_update_base", ""), str)
            or (
                deferred is not None
                and (not isinstance(deferred, list) or any(not isinstance(key, str) or not key for key in deferred))
            )
            or any(
                not isinstance(raw.get(key, False), bool)
                for key in ("deps_pending", "frontend_pending", "static_build_stale")
            )
        ):
            raise StateLoadError(f"启动状态格式不正确：{path}")
        if deferred == [] and raw.get("static_build_stale", False):
            deferred = None  # Older launchers did not record which project changed.
        return cls(
            deps_pending=raw.get("deps_pending", False),
            frontend_pending=raw.get("frontend_pending", False),
            node_deps_pending=node_pending,
            pending_update_base=raw.get("pending_update_base", ""),
            deferred_build_projects=None if deferred is None else tuple(deferred),
        )

    def save(self, path: Path | None) -> None:
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        raw = dataclasses.asdict(self)
        # Keep the coarse flag so a launcher downgraded to an older version
        # still knows that build mode owes a rebuild.
        raw["static_build_stale"] = self.static_build_stale
        temporary.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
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
