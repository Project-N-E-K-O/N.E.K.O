"""Compare an actual server guess window with the current, timed work break."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from . import game_issue, supervisor
from .conflicts import GameConflict


@dataclass(frozen=True, slots=True)
class _Guess:
    scene: str
    started: float
    seconds: int


def observe(owner, scene: str | None, seconds: int, *, is_current: Callable[[], bool]) -> None:
    """The server supplies the live guess window, or None when the phase ends."""
    if owner is None or owner.component("reviews") is None:
        return
    games = owner.component("games")
    if games is None:
        return

    if games.guess is not None:
        if games.guess.scene == scene:
            return  # Repeated publication cannot restart this phase or its judgment.
        game_issue.withdraw_game_time(owner, games.guess.scene)
        games.guess = None
    if scene is None:
        return

    guess = games.guess = _Guess(scene, time.monotonic(), seconds)
    work = owner.component("work")
    if work is None or work.mode != "work" or work.quiet:
        return
    rest = work.timer.rest_window()
    if rest is None:
        return

    def current():
        if (not owner.current() or games.guess is not guess or work.mode != "work" or work.quiet
                or not is_current()):
            return False
        interval = work.timer.rest_window()
        return (interval is not None and interval.revision == rest.revision
                and interval.deadline == rest.deadline)

    issue = game_issue.from_game(GameConflict(
        scene_id=guess.scene, timer_revision=rest.revision, deadline=rest.deadline,
        phase_started=guess.started, phase_limit_s=guess.seconds, current=current,
    ))
    if issue is not None:
        supervisor.offer(owner, issue, source="specialist")
