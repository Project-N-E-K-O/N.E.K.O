"""Explicit registration point for installed role features."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .runtime import RoleRuntime


async def backfill_startup_character_uids(config_manager, iter_managers):
    """Run the existing startup backfill under the caller's character mutation lock."""
    from main_logic.role_runtime import settings

    original = dict(iter_managers()) if settings.enabled() else {}
    if not await config_manager.abackfill_character_uids() or not original or not settings.enabled():
        return

    from collections import Counter
    from copy import deepcopy

    from main_logic.role_runtime.runtime import get_runtime
    from utils.config_manager.reserved_schema import get_character_uid, set_reserved

    # Managers took their own snapshots before startup backfill. Read once, then
    # enumerate live managers after the await, including already active sessions.
    _, _, _, profiles, *_ = await config_manager.aget_character_data()
    ids = {name: get_character_uid(row) for name, row in profiles.items() if isinstance(row, dict)}
    counts = Counter(ids.values())
    for name, manager in iter_managers():
        uid = ids.get(name)
        if not uid or counts[uid] != 1 or original.get(name) is not manager:
            continue
        if getattr(manager, "_role_runtime", None) is not None:
            continue
        previous = getattr(manager, "character_basic_config", None)
        row = previous.get(name) if isinstance(previous, dict) else None
        if getattr(manager, "lanlan_name", None) != name or not isinstance(row, dict) or get_character_uid(row):
            continue
        # Retain live settings and never mutate an older shared config snapshot.
        refreshed = deepcopy(row)
        set_reserved(refreshed, "character_uid", uid)
        manager.character_basic_config = {**previous, name: refreshed}
        manager._window_initial_uid = uid
        manager._window_registry_uid = uid
        get_runtime(manager)


def install_reviews(owner: RoleRuntime):
    """Compose the built-in judgment domains for one role."""
    from . import game_issue, life_planning, stage_time, supervisor

    return supervisor.install(owner, domains=(stage_time.install, game_issue.install, life_planning.install))


def install(owner: RoleRuntime) -> None:
    """Called once after publishing the manager's owner, before its first use."""
    from . import (
        expression,
        install_game,
        install_life,
        install_stage,
        install_viewing,
        install_work,
    )

    expression.install(owner)
    install_reviews(owner)
    install_work.install(owner)
    install_life.install(owner)
    install_stage.install(owner)
    install_game.install(owner)
    install_viewing.install(owner)
