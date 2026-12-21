from __future__ import annotations

from contextlib import contextmanager

from main_logic.core.takeover import TakeoverMixin
from main_routers import game_router
from main_routers.game_router import badminton_scores as gr_scores
from main_routers.game_router import runtime as gr_runtime
from utils import game_route_state


def gr_patch_all(monkeypatch, name, value, raising=True):
    """Patch the same object onto every submodule that holds the binding.

    Restores pre-split semantics: with monolithic game_router a single
    setattr hit the one namespace all flows resolved against; after the
    package split, from-import snapshots live in several submodules'
    globals, so patch them all with the same object."""
    from main_routers.game_router import (
        _shared, char_info, logs, memory_policy, game_context, pregame,
        visible_events, balance, badminton_scores, archive,
        route_lifecycle, session_pool, postgame, runtime,
        _runtime_chat, _runtime_external, _runtime_endpoints,
    )
    from main_routers.game_router import (
        drawing_guess, _drawing_guess_models, _drawing_guess_svg, _drawing_guess_words,
    )
    from services.game.drawing_guess import persona, plans, review, rounds, turns, vision

    from services.game.runtime import (
        archive as archive_service, chat, external, lifecycle, maintenance, organizer,
        passive_guard, pregame as pregame_service, protocol, startup, termination,
    )

    consumers = (
        game_router, _shared, char_info, logs, memory_policy, game_context, pregame,
        visible_events, balance, badminton_scores, archive,
        route_lifecycle, session_pool, postgame, runtime,
        _runtime_chat, _runtime_external, _runtime_endpoints,
        drawing_guess, _drawing_guess_models, _drawing_guess_svg, _drawing_guess_words,
    )
    services = (
        persona, plans, review, rounds, turns, vision,
        archive_service, chat, external, lifecycle, maintenance, organizer,
        passive_guard, pregame_service, protocol, startup, termination,
    )
    # Only shared bindings cross the boundary. A service implementation
    # can have the same name as a router wrapper but a different signature
    # (e.g. it also takes a session pool). Replacing that implementation
    # would bypass callers that saved the real wrapper before this patch.
    bindings = [getattr(module, name) for module in consumers if hasattr(module, name)]
    for module in consumers:
        if hasattr(module, name):
            monkeypatch.setattr(module, name, value)
    for module in services:
        if hasattr(module, name) and any(getattr(module, name) is item for item in bindings):
            monkeypatch.setattr(module, name, value)
    if not bindings and raising:
        raise AttributeError("no game_router submodule has %r" % name)


@contextmanager
def reset_game_route_state():
    sessions_snapshot = dict(gr_runtime._game_sessions)
    routes_snapshot = dict(gr_runtime._game_route_states)
    end_tombstones_snapshot = dict(gr_runtime._game_route_end_tombstones)
    badminton_score_sessions_snapshot = dict(gr_scores._badminton_recent_score_sessions)
    gr_runtime._game_sessions.clear()
    gr_runtime._game_route_states.clear()
    gr_runtime._game_route_end_tombstones.clear()
    gr_scores._badminton_recent_score_sessions.clear()
    # asyncio primitives bind to the loop once contended.  pytest creates
    # isolated loops, so retaining a registry entry across tests can make an
    # otherwise-correct concurrency test await a lock owned by a closed loop.
    game_route_state._route_state_locks.clear()
    game_route_state._route_supersede_locks.clear()
    try:
        yield
    finally:
        gr_runtime._game_sessions.clear()
        gr_runtime._game_sessions.update(sessions_snapshot)
        gr_runtime._game_route_states.clear()
        gr_runtime._game_route_states.update(routes_snapshot)
        gr_runtime._game_route_end_tombstones.clear()
        gr_runtime._game_route_end_tombstones.update(end_tombstones_snapshot)
        gr_scores._badminton_recent_score_sessions.clear()
        gr_scores._badminton_recent_score_sessions.update(badminton_score_sessions_snapshot)
        game_route_state._route_state_locks.clear()
        game_route_state._route_supersede_locks.clear()


class TakeoverManagerDouble(TakeoverMixin):
    """Manager double that carries the real takeover API.

    Takeover state is only written through ``TakeoverMixin``, so doubles that
    go through route start / rollback / end need the real methods; any other
    attribute a test needs is passed as a keyword.
    """

    def __init__(self, *, character_name="Lan", **attrs):
        self.lanlan_name = character_name
        self._takeover_token = None
        self._takeover_active = False
        self._takeover_input_dispatcher = None
        self._takeover_callback_sink = None
        self._callback_hold_sink = None
        self._callback_hold_token = None
        for name, value in attrs.items():
            setattr(self, name, value)


def mark_game_started(state, elapsed_ms=12_000):
    state["game_started"] = True
    state["game_started_elapsed_ms"] = elapsed_ms
    state["game_started_at"] = gr_runtime.time.time() - (elapsed_ms / 1000.0)
    return state


def set_soccer_game_memory_policy(
    state,
    enabled=True,
    *,
    player_interaction=None,
    event_reply=None,
    archive=None,
    postgame_context=None,
):
    state["soccer_game_memory_enabled"] = enabled
    state["soccer_game_memory_player_interaction_enabled"] = enabled if player_interaction is None else player_interaction
    state["soccer_game_memory_event_reply_enabled"] = enabled if event_reply is None else event_reply
    state["soccer_game_memory_archive_enabled"] = enabled if archive is None else archive
    state["soccer_game_memory_postgame_context_enabled"] = enabled if postgame_context is None else postgame_context
    state["game_memory_enabled"] = enabled
    return state
