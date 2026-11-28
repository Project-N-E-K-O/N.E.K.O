"""Regression guards for facade late-binding and global-state routing across split Games/Market/Launcher modules."""

from __future__ import annotations

import launcher_core._runtime_lifecycle as launcher_lifecycle
import launcher_core.runtime as launcher_facade
import main_routers.game_router._drawing_guess_words as dg_words
import main_routers.game_router._runtime_chat as gr_chat
import main_routers.game_router.drawing_guess as dg_facade
import main_routers.game_router.runtime as gr_facade
import plugin.server.routes._market_bridge_oauth as mb_oauth
import plugin.server.routes.market_bridge as mb_facade


def test_pr5_split_facades_preserve_identity_and_route_tables() -> None:
    """Keep re-exported helpers identical and preserve route counts on facade routers."""
    assert dg_facade._normalize_locale is dg_words._normalize_locale
    assert gr_facade._parse_control_instructions is gr_chat._parse_control_instructions
    assert mb_facade._verify_token is mb_oauth._verify_token
    assert launcher_facade.cleanup_servers is launcher_lifecycle.cleanup_servers

    assert len(dg_facade.router.routes) >= 8
    assert len(gr_facade.router.routes) >= 27
    assert len(mb_facade.router.routes) >= 44


def test_pr5_split_facade_monkeypatches_and_global_mutations_stay_bound(monkeypatch) -> None:
    """Verify facade monkeypatches and global-flag mutations reach extracted submodules."""
    # 1. Market bridge _ACCOUNT_SUMMARY_CACHE global mutation routes back to facade
    orig_cache = mb_facade._ACCOUNT_SUMMARY_CACHE
    try:
        mb_facade._store_account_summary(("k1", "u1", 1), mb_facade._unauthenticated_account_summary())
        assert mb_facade._ACCOUNT_SUMMARY_CACHE is not None
        assert mb_facade._ACCOUNT_SUMMARY_CACHE["key"] == ("k1", "u1", 1)
        mb_facade._clear_account_summary_cache()
        assert mb_facade._ACCOUNT_SUMMARY_CACHE is None
    finally:
        mb_facade._ACCOUNT_SUMMARY_CACHE = orig_cache

    # 2. Launcher facade global mutation reaches launcher_core.runtime._running_descendants
    orig_running = launcher_facade._running_descendants
    orig_known = launcher_facade._running_descendants_known
    orig_uninspected = launcher_facade._uninspected_servers
    try:
        monkeypatch.setattr(launcher_facade, "SERVERS", [])
        monkeypatch.setattr(launcher_facade, "_snapshot_server_descendants", lambda servers: [("sentinel", False)])
        launcher_facade._refresh_running_descendants()
        assert launcher_facade._running_descendants == [("sentinel", False)]
        assert launcher_facade._running_descendants_known is True
    finally:
        launcher_facade._running_descendants = orig_running
        launcher_facade._running_descendants_known = orig_known
        launcher_facade._uninspected_servers = orig_uninspected

    # 3. Drawing Guess facade monkeypatch on _drawing_guess_sessions reaches _cleanup_sessions
    fake_sessions = {"old:s1": {"updated_at": 0.0}}
    monkeypatch.setattr(dg_facade, "_drawing_guess_sessions", fake_sessions)
    dg_facade._cleanup_sessions(now=dg_facade.SESSION_TTL_SECONDS + 10.0)
    assert "old:s1" not in fake_sessions

    # 4. Game router runtime facade monkeypatch reaches extracted _runtime_chat
    monkeypatch.setattr(gr_facade, "_is_badminton_game_type", lambda g: g == "sentinel_game")
    assert gr_facade._check_badminton_chat_rate("Lan", "sid-1") is True
