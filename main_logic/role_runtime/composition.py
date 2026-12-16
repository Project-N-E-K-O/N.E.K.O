"""Explicit registration point for installed role features."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .runtime import RoleRuntime


def install(owner: RoleRuntime) -> None:
    """Called once after publishing the manager's owner, before its first use."""
