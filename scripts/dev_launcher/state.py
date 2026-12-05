"""Persist what a previous run could not finish.

A failed ``uv sync`` or frontend build must be retried on the next launch even
though the checkout already moved to the new commit (a plain diff would be empty
and the step would look unnecessary). The record lives next to the config file,
never inside the checkout.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

from .config import LauncherConfig


@dataclasses.dataclass
class LaunchState:
    deps_pending: bool = False
    frontend_pending: bool = False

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
        return cls(
            deps_pending=bool(raw.get("deps_pending")),
            frontend_pending=bool(raw.get("frontend_pending")),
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
    """``dev_launcher.toml`` -> ``dev_launcher.state.json``; None without a config file."""
    if config.config_path is None:
        return None
    return config.config_path.with_name(config.config_path.stem + ".state.json")
