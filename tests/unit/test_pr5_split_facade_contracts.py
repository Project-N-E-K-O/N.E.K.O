"""Regression guards for facade late-binding and global-state routing across split Games/Market/Launcher modules."""

from __future__ import annotations

from collections import OrderedDict
import inspect
import typing

import launcher_core._runtime_lifecycle as launcher_lifecycle
import launcher_core.runtime as launcher_facade
import main_routers.game_router._drawing_guess_words as dg_words
import main_routers.game_router._runtime_chat as gr_chat
import main_routers.game_router.drawing_guess as dg_facade
import main_routers.game_router.runtime as gr_facade
import plugin.server.routes._market_bridge_oauth as mb_oauth
import plugin.server.routes.market_bridge as mb_facade


def _route_table(router) -> list[tuple[str, tuple[str, ...]]]:
    return [
        (str(getattr(r, "path", "")), tuple(sorted(getattr(r, "methods", None) or ())))
        for r in router.routes
    ]


_EXPECTED_DG_ROUTES: list[tuple[str, tuple[str, ...]]] = [
    ("/api/game/drawing_guess/round/start", ("POST",)),
    ("/api/game/drawing_guess/ai-draw", ("POST",)),
    ("/api/game/drawing_guess/ai-draw/review", ("POST",)),
    ("/api/game/drawing_guess/input", ("POST",)),
    ("/api/game/drawing_guess/live", ("POST",)),
    ("/api/game/drawing_guess/choose-word", ("POST",)),
    ("/api/game/drawing_guess/timeout", ("POST",)),
    ("/api/game/drawing_guess/vision-guess", ("POST",)),
]

_EXPECTED_GR_ROUTES: list[tuple[str, tuple[str, ...]]] = [
    ("/api/game/{game_type}/vision/analyze", ("POST",)),
    ("/api/game/logs", ("GET",)),
    ("/api/game/logs/view", ("GET",)),
    ("/api/game/logs/enable", ("POST",)),
    ("/api/game/logs", ("POST",)),
    ("/api/game/{game_type}/leaderboard", ("GET",)),
    ("/api/game/{game_type}/leaderboard", ("POST",)),
    ("/api/game/{game_type}/chat", ("POST",)),
    ("/api/game/{game_type}/passive-guard", ("POST",)),
    ("/api/game/{game_type}/route/start", ("POST",)),
    ("/api/game/{game_type}/route/state", ("GET",)),
    ("/api/game/route/active", ("GET",)),
    ("/api/game/{game_type}/route/drain", ("POST",)),
    ("/api/game/{game_type}/protocol", ("POST",)),
    ("/api/game/{game_type}/context/read", ("POST",)),
    ("/api/game/{game_type}/memory/submit", ("POST",)),
    ("/api/game/{game_type}/route/voice-transcript", ("POST",)),
    ("/api/game/{game_type}/route/heartbeat", ("POST",)),
    ("/api/game/{game_type}/route/end", ("POST",)),
    ("/api/game/{game_type}/mirror-assistant", ("POST",)),
    ("/api/game/{game_type}/speak", ("POST",)),
    ("/api/game/{game_type}/speech/preload", ("POST",)),
    ("/api/game/{game_type}/realtime-context", ("POST",)),
    ("/api/game/{game_type}/end", ("POST",)),
    ("/api/game/{game_type}/quick-lines", ("POST",)),
    ("/api/game/{game_type}/characters", ("GET",)),
    ("/api/game/{game_type}/character", ("GET",)),
]

_EXPECTED_MB_ROUTES: list[tuple[str, tuple[str, ...]]] = [
    ("/market/catalog/api/v1/plugins", ("GET",)),
    ("/market/catalog/api/v1/plugins/{plugin_id}/versions", ("GET",)),
    ("/market/catalog/api/v1/plugins/{plugin_id}/readme", ("GET",)),
    ("/market/catalog/api/v1/plugins/{plugin_id}/comments", ("GET",)),
    ("/market/catalog/api/v1/plugins/{plugin_id}", ("GET",)),
    ("/market/catalog/api/v1/zones", ("GET",)),
    ("/market/feedback", ("GET",)),
    ("/market/feedback/mark-read", ("POST",)),
    ("/market/conversations/plugins/{plugin_id}/comments", ("GET",)),
    ("/market/conversations/plugins/{plugin_id}/comments/messages", ("POST",)),
    ("/market/conversations/plugins/{plugin_id}/issues", ("GET",)),
    ("/market/conversations/plugins/{plugin_id}/issues/{issue_id}", ("GET",)),
    ("/market/conversations/plugins/{plugin_id}/issues/{issue_id}/messages", ("GET",)),
    ("/market/conversations/plugins/{plugin_id}/issues/{issue_id}/{action}", ("POST",)),
    ("/market/feedback/avatars", ("POST",)),
    ("/market/submissions/mine", ("GET",)),
    ("/market/publication-requests/{plugin_id}", ("GET",)),
    ("/market/submissions/preflight", ("POST",)),
    ("/market/submissions/repository-preview", ("POST",)),
    ("/market/submissions/drafts", ("POST",)),
    ("/market/submissions/{submission_id}/draft", ("PUT",)),
    ("/market/submissions/{submission_id}/submit", ("POST",)),
    ("/market/submissions/{submission_id}/revision", ("POST",)),
    ("/market/submissions/{submission_id}/workspace", ("GET",)),
    ("/market/submissions/{submission_id}/withdraw", ("POST",)),
    ("/market/status", ("GET",)),
    ("/market/download-preferences", ("GET",)),
    ("/market/download-preferences", ("PUT",)),
    ("/market/download-history/reset", ("POST",)),
    ("/market/override-confirmation", ("POST",)),
    ("/market/takeover-confirmation", ("POST",)),
    ("/market/install", ("POST",)),
    ("/market/upgrade-preview", ("POST",)),
    ("/market/tasks/by-request/{request_id}", ("GET",)),
    ("/market/tasks/{task_id}", ("GET",)),
    ("/market/tasks/{task_id}/confirm-upgrade", ("POST",)),
    ("/market/tasks/{task_id}/cancel", ("POST",)),
    ("/market/installed", ("GET",)),
    ("/market/token-exchange", ("POST",)),
    ("/market/bridge-token", ("GET",)),
    ("/market/pair-code", ("POST",)),
    ("/market/oauth/start", ("POST",)),
    ("/market/oauth/callback", ("GET",)),
    ("/market/oauth/status", ("GET",)),
    ("/market/oauth/account-summary", ("GET",)),
    ("/market/oauth/complete", ("POST",)),
    ("/market/oauth/logout", ("POST",)),
]


def test_pr5_split_facades_preserve_identity_and_route_tables() -> None:
    """Keep re-exported helpers identical and preserve exact ordered route tables on facade routers."""
    assert dg_facade._normalize_locale is dg_words._normalize_locale
    assert gr_facade._parse_control_instructions is gr_chat._parse_control_instructions
    assert mb_facade._verify_token is mb_oauth._verify_token
    assert launcher_facade.cleanup_servers is launcher_lifecycle.cleanup_servers

    assert _route_table(dg_facade.router) == _EXPECTED_DG_ROUTES
    assert _route_table(gr_facade.router) == _EXPECTED_GR_ROUTES
    assert _route_table(mb_facade.router) == _EXPECTED_MB_ROUTES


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

    # 4. Game router runtime facade monkeypatches reach extracted _runtime_chat
    isolated_windows: OrderedDict[str, list[float]] = OrderedDict()
    monkeypatch.setattr(gr_facade, "_badminton_chat_rate_windows", isolated_windows)
    monkeypatch.setattr(gr_facade, "_BADMINTON_CHAT_RATE_MAX", 1)
    assert gr_facade._check_badminton_chat_rate("Lan", "sid-rate-1") is True
    assert gr_facade._check_badminton_chat_rate("Lan", "sid-rate-1") is False

    # 5. Drawing Guess prompt & key facade monkeypatches reach extracted helpers
    monkeypatch.setattr(dg_facade, "get_drawing_guess_scene_premise", lambda event: f"patched:{event}")
    assert dg_facade._drawing_guess_scene_premise("demo") == "patched:demo"
    monkeypatch.setattr(dg_facade, "build_drawing_guess_plan_system_prompt", lambda **kwargs: "patched-plan-prompt")
    sys_prompt, _ = dg_facade._build_drawing_guess_plan_prompts(
        word=dg_facade.WORDS[0],
        locale="en",
        lanlan_name="Lan",
        master_name="Master",
        lanlan_prompt="",
    )
    assert sys_prompt == "patched-plan-prompt"
    sentinel_inbox = object()
    monkeypatch.setattr(dg_facade, "_TAKEOVER_CALLBACK_INBOX_KEY", "_custom_inbox_key")
    monkeypatch.setattr(
        dg_facade,
        "_get_active_game_route_state",
        lambda name, gt: {"session_id": "s1", "_custom_inbox_key": sentinel_inbox},
    )
    _, inbox = dg_facade._drawing_guess_live_inbox({"lanlan_name": "Lan", "session_id": "s1"})
    assert inbox is sentinel_inbox

    # 6. Launcher Event/Process facade monkeypatches reach extracted start_server
    created_events: list[str] = []
    started_procs: list[dict] = []

    class _FakeProcess:
        def __init__(self, *, target, args, daemon, kwargs=None):
            self.pid = 424242
            started_procs.append({"target": target, "args": args, "daemon": daemon, "kwargs": kwargs})

        def start(self):
            started_procs[-1]["started"] = True

    def _fake_event():
        tok = f"ev-{len(created_events)}"
        created_events.append(tok)
        return tok

    monkeypatch.setattr(launcher_facade, "check_port", lambda port: False)
    monkeypatch.setattr(launcher_facade, "Event", _fake_event)
    monkeypatch.setattr(launcher_facade, "Process", _FakeProcess)
    fake_server = {"name": "Memory Server", "module": "memory_server", "port": 59999}
    assert launcher_facade.start_server(fake_server) is True
    assert created_events == ["ev-0", "ev-1", "ev-2", "ev-3"]
    assert len(started_procs) == 1 and started_procs[0]["started"] is True
    assert started_procs[0]["target"] is launcher_facade.run_memory_server


def test_pr5_split_facade_functions_resolve_runtime_type_hints() -> None:
    """Ensure runtime typing.get_type_hints() succeeds across all split facade exports."""
    import types

    # market_bridge deliberately keeps httpx under TYPE_CHECKING so plugin.server.http_app
    # stays lazy-loaded at startup (enforced by test_package_lazy_exports_dir.py).
    lazy_httpx_stub = types.SimpleNamespace(AsyncClient=object, HTTPError=Exception)
    for facade in (dg_facade, gr_facade, mb_facade, launcher_facade):
        pkg_prefix = facade.__name__.rsplit(".", 1)[0]
        localns = {"httpx": lazy_httpx_stub} if facade is mb_facade else None
        checked = 0
        for name, obj in vars(facade).items():
            if inspect.isfunction(obj) and getattr(obj, "__module__", "").startswith(pkg_prefix):
                checked += 1
                hints = typing.get_type_hints(obj, localns=localns)
                assert isinstance(hints, dict), f"{facade.__name__}.{name} returned non-dict hints"
        assert checked > 0
