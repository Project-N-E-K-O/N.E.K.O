"""Composition and the built-in player's per-character handoff."""

from __future__ import annotations

from . import expression
from .viewing import Viewing


def install(owner) -> None:
    if owner.component("viewing") is None:
        view = owner.attach("viewing", Viewing(owner))
        view.unregister = expression.register(owner, "viewing", view.prepare, priority=60)
