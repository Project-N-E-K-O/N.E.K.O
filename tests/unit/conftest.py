"""Unit-test-scoped fixtures.

Why this file exists: `main_routers.shared_state._state` and the Steamworks
handle in `utils.steam_state` are process-global state. Unit tests mutate both
without a teardown hook. Tests that run later can otherwise observe a dangling
`ConfigManager` or a real Steamworks object left by an earlier test.

The `_reset_shared_state` fixture below snapshots these globals before each
unit test and restores them after, so cross-test pollution cannot happen.
Introduced in response to CodeRabbit review on PR #681 — flagged for
tests/unit/test_character_memory_regression.py and
tests/unit/test_cloudsave_autocloud_router.py, but applied globally
because the same leak pattern exists in every cloudsave/character test.

`_reset_steamworks_handle` covers the same class of leak for the process-global
Steamworks handle, which used to live in that very `_state` dict before #1270
moved it down to `utils.steam_state`. See that fixture's own docstring.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest


def _run_git_without_its_launcher() -> None:
    """Put the real git.exe of Git for Windows before its launcher on PATH.

    ``Git\\cmd\\git.exe`` and ``Git\\bin\\git.exe`` only start
    ``Git\\mingw64\\bin\\git.exe``: a second process for every command. The tests
    that work on real repositories start tens of thousands of them.
    """
    if sys.platform != "win32":
        return
    found = shutil.which("git")
    if found is None or Path(found).parent.name.lower() not in {"cmd", "bin"}:
        return
    real = Path(found).parent.parent / "mingw64" / "bin"
    if (real / "git.exe").is_file():
        os.environ["PATH"] = f"{real}{os.pathsep}{os.environ['PATH']}"


_run_git_without_its_launcher()


def _needs_game_route_reset(request) -> bool:
    """Apply game-route isolation to test_game_* modules or explicit marker users."""
    module_name = getattr(request.module, "__name__", "").split(".")[-1]
    return module_name.startswith("test_game_") or request.node.get_closest_marker("game_route") is not None


def _needs_icebreaker_route_reset(request) -> bool:
    module_name = getattr(request.module, "__name__", "").split(".")[-1]
    return module_name.startswith("test_icebreaker_") or request.node.get_closest_marker("icebreaker_route") is not None


@pytest.fixture(scope="module", autouse=True)
def _release_repo_ast_cache():
    """Drop the shared repo AST cache when a test module finishes.

    tests/repo_ast_cache.py exists because several structural guards each walk
    and re-parse every .py file in the repo; parsing the tree once costs about
    5s, and test_root_state_write_lock.py alone was paying it five times.

    Holding those trees is not free: a process that has scanned this repo carries
    737 MB of RSS for them (measured). Under `-n auto` on a 4-vCPU runner, four
    workers each retaining that for the rest of the session is memory the job
    cannot spare. The saving comes from guards *within one module* sharing a
    parse, so releasing at module teardown keeps all of it and lets the peak fall
    back between modules instead of accumulating.
    """
    yield
    from tests import repo_ast_cache

    repo_ast_cache.clear()


@pytest.fixture(autouse=True)
def _reset_shared_state():
    shared_state = sys.modules.get("main_routers.shared_state")
    had_shared_state = shared_state is not None
    snapshot = dict(shared_state._state) if had_shared_state else {}

    steam_state = sys.modules.get("utils.steam_state")
    had_steam_state = steam_state is not None
    steam_snapshot = (
        (
            steam_state._steamworks,
            steam_state._steamworks_initializer,
            steam_state._last_init_attempt_monotonic,
        )
        if had_steam_state
        else (None, None, 0.0)
    )

    main_server = sys.modules.get("app.main_server")
    had_main_server = main_server is not None
    main_server_steamworks = (
        getattr(main_server, "steamworks", None) if had_main_server else None
    )
    # on_startup() / runtime init flip these through ``global`` assignment; a
    # test that leaves limited mode on makes every later request through the
    # real ``main_server.app`` in the same worker answer 409.
    main_server_limited_mode = (
        (
            main_server._main_runtime_limited_mode_enabled,
            main_server._main_runtime_limited_mode_reason,
        )
        if had_main_server
        else (False, "")
    )

    try:
        yield
    finally:
        shared_state = sys.modules.get("main_routers.shared_state")
        if shared_state is not None:
            shared_state._state.clear()
            if had_shared_state:
                shared_state._state.update(snapshot)

        steam_state = sys.modules.get("utils.steam_state")
        if steam_state is not None:
            with steam_state._steamworks_lock:
                (
                    steam_state._steamworks,
                    steam_state._steamworks_initializer,
                    steam_state._last_init_attempt_monotonic,
                ) = steam_snapshot

        main_server = sys.modules.get("app.main_server")
        if main_server is not None:
            main_server.steamworks = (
                main_server_steamworks if had_main_server else None
            )
            (
                main_server._main_runtime_limited_mode_enabled,
                main_server._main_runtime_limited_mode_reason,
            ) = main_server_limited_mode


@pytest.fixture(autouse=True)
def _reset_steamworks_handle():
    """Restore the process-global Steamworks handle around every unit test.

    ``utils.steam_state`` owns the process-singleton Steamworks handle plus the
    lazy-init callback that ``main_routers.shared_state`` re-exports, and
    ``app/main_server/__init__.py`` keeps a module-global mirror of the same
    handle (``on_startup`` reads that mirror when it seeds shared state).

    Any test that drives an endpoint calling ``ensure_steamworks()`` — e.g. a
    ``TestClient`` GET on ``/api/config/steam_language`` — makes the registered
    initializer run for real. On a developer machine with Steam installed that
    call succeeds and installs a live ``STEAMWORKS`` object into *both* globals.
    Nothing tore it down, so a later test that expects a pristine ``None`` handle
    failed depending on execution order. CI never saw it: with no Steam client
    the initializer returns ``None``, so the leak is invisible there.

    Before #1270 the handle lived in ``main_routers.shared_state._state`` and the
    ``_reset_shared_state`` fixture above covered it. Moving the singleton down to
    the L1 ``utils`` layer silently dropped it out of that snapshot; this fixture
    restores the lost coverage on the state's new home.

    ``utils.steam_state``'s whole module namespace is snapshotted rather than a
    hand-listed set of names, so a global added there later is covered without
    anyone remembering to extend a checklist.

    Restoring deliberately drops any handle a test installed instead of calling
    ``STEAMWORKS.unload()`` on it, and that is not an oversight:

    * ``unload()`` runs ``SteamAPI_Shutdown``, which is *process*-global — it
      does not shut down "that instance". Unloading a handle a test created
      would therefore also invalidate the snapshot handle this fixture is in the
      middle of restoring, turning a dropped reference into a live-but-dead API.
    * Production keeps the matching rule: ``SteamCloudBundleBridge.close()``
      (utils/steam_cloud_bundle.py) unloads only ``_owned_steamworks``, the
      handle it constructed itself, and never one that was passed in. A fixture
      restoring a snapshot is by definition not the owner.

    Dropping the reference is also strictly better than the status quo it
    replaces: with the fixture in place the unit suite performs *zero* real
    ``STEAMWORKS()`` initializations (measured; it was two without it), because
    restoring ``_steamworks_initializer`` closes the lazy-init path as well.
    """
    # Importing here (not lazily via sys.modules) removes the "module not yet
    # imported" branch entirely; the module is a few globals and a lock, with no
    # import side effects.
    from utils import steam_state

    steam_state_snapshot = dict(vars(steam_state))
    # The mirror's definition-time value is None, so a main_server imported
    # *during* the test restores to the value it was born with.
    main_server_steamworks = getattr(sys.modules.get("app.main_server"), "steamworks", None)

    try:
        yield
    finally:
        # Same lock the module's own setters take, in case a test leaked a
        # background thread that is mid-``ensure_steamworks()``.
        with steam_state_snapshot["_steamworks_lock"]:
            for name in [n for n in vars(steam_state) if n not in steam_state_snapshot]:
                delattr(steam_state, name)
            for name, value in steam_state_snapshot.items():
                setattr(steam_state, name, value)

        main_server = sys.modules.get("app.main_server")
        if main_server is not None:
            main_server.steamworks = main_server_steamworks


@pytest.fixture(autouse=True)
def _reset_sys_path():
    """Restore ``sys.path`` around every unit test.

    ``sys.path`` is process-global, and several product entry points prepend to
    it as a deliberate, permanent side effect. ``_start_embedded_user_plugin_server``
    (app/agent_server/plugin_host.py) inserts ``<repo>/plugin`` at index 1 so the
    embedded server can import ``plugin.server.http_app``. In a real agent process
    that entry is meant to stay for the process lifetime; in a unit test that calls
    the function directly it stays for the rest of the session.

    The leaked entry is not inert. ``<repo>/plugin`` ships its own ``config``
    package, and under pytest the repo root is not ``sys.path[0]`` — the rootdir
    insertions for ``tests`` and ``tests/unit/asr_client`` sit in front of it, so
    a hardcoded index 1 lands *ahead* of the repo root. Every fresh resolution of
    ``config`` then finds ``plugin/config``, and that includes ``importlib.reload``,
    which re-runs the finder and rebinds the module object in place. So
    ``launcher_core.runtime._reload_runtime_config_from_env`` — whose entire job is
    to refresh the negotiated ``NEKO_*`` ports — reloaded ``plugin/config`` into the
    root ``config`` module and left every port at its pre-negotiation value. That
    is how ``test_runtime_config_reload_preserves_negotiated_fallback_ports``
    turned red under seed 31337 while passing on its own.

    The whole list is snapshotted rather than a named entry removed, so path leaks
    nobody has thought of yet are covered without extending a checklist. Restoring
    in place (``sys.path[:] =``) keeps the list identity that importers may hold.
    """
    snapshot = list(sys.path)
    try:
        yield
    finally:
        if sys.path != snapshot:
            sys.path[:] = snapshot


@pytest.fixture(autouse=True)
def _reset_runtime_network_config():
    """Restore ``config.network`` and its re-exports on ``config`` around every unit test.

    ``launcher_core.runtime._reload_runtime_config_from_env`` calls
    ``importlib.reload`` on both ``config.network`` and ``config`` in place,
    recomputing every derived runtime global including ``AUTOSTART_CSRF_TOKEN``
    (which falls back to ``NEKO_INSTANCE_ID`` when ``NEKO_AUTOSTART_CSRF_TOKEN``
    is unset). A test that triggers a reload while only restoring a hand-picked
    subset of ports and ``INSTANCE_ID`` leaves ``config.AUTOSTART_CSRF_TOKEN``
    pointing at its fake instance id while already-imported
    ``main_routers.system_router._shared`` still validates against the worker's
    original token. Any later test in the same xdist worker that reads
    ``from config import AUTOSTART_CSRF_TOKEN`` then receives 403 Forbidden
    (issues #4310, #4313).

    Snapshotting the full ``config.network`` namespace and the corresponding
    re-exported attributes on ``config`` covers every runtime constant without a
    checklist to keep in sync. Teardown compares by identity and skips writes
    when nothing changed so the common path stays cheap across the unit suite.
    """
    network_mod = sys.modules.get("config.network")
    config_mod = sys.modules.get("config")
    network_snapshot = dict(vars(network_mod)) if network_mod is not None else None
    if network_snapshot is not None and config_mod is not None:
        config_vars = vars(config_mod)
        config_snapshot = {
            name: config_vars[name]
            for name in network_snapshot
            if not name.startswith("__") and name in config_vars
        }
    else:
        config_snapshot = None

    try:
        yield
    finally:
        if network_mod is not None and network_snapshot is not None:
            current_network = vars(network_mod)
            if (
                len(current_network) != len(network_snapshot)
                or any(
                    name not in current_network or current_network[name] is not value
                    for name, value in network_snapshot.items()
                )
            ):
                for name in [n for n in current_network if n not in network_snapshot]:
                    delattr(network_mod, name)
                for name, value in network_snapshot.items():
                    if name not in current_network or current_network[name] is not value:
                        setattr(network_mod, name, value)

        if config_mod is not None and config_snapshot is not None:
            current_config = vars(config_mod)
            for name, value in config_snapshot.items():
                if name not in current_config or current_config[name] is not value:
                    setattr(config_mod, name, value)


@pytest.fixture(autouse=True)
def _reset_game_sessions(request):
    if not _needs_game_route_reset(request):
        yield
        return

    from .game_route_test_helpers import reset_game_route_state

    with reset_game_route_state():
        yield


def _reset_external_route_registry_to_import_state() -> None:
    registry = sys.modules.get("utils.external_route_registry")
    if registry is None:
        return
    registry._reset_for_tests()
    game_router = sys.modules.get("main_routers.game_router")
    register_game = getattr(game_router, "_register_external_route_kind", None)
    if callable(register_game):
        register_game()
    visit_runtime = sys.modules.get("main_routers.visit_router.runtime")
    register_visit = getattr(visit_runtime, "register_visit_route_kind", None)
    if callable(register_visit):
        register_visit()


@pytest.fixture(autouse=True)
def _restore_external_route_registry():
    """Hold the external-route registry at its import-time state around every unit test.

    Tests install fake kinds (or replace the ``game`` kind) to drive the
    hijack points. The registry is process-global, so a fake ``is_active``
    left behind would keep hijacking input in later tests. Rather than
    restoring a snapshot, the registry is rebuilt from scratch before and
    after each test: cleared, then the production kinds whose modules are
    already imported register again (the game router and the visit runtime). Resetting
    on setup as well means a kind registered outside any test's own
    setup/teardown window (e.g. by a coroutine the shared nested event loop
    resumes late) cannot reach the next test either.
    """
    _reset_external_route_registry_to_import_state()
    try:
        yield
    finally:
        _reset_external_route_registry_to_import_state()


@pytest.fixture(autouse=True)
def _reset_icebreaker_routes(request):
    if not _needs_icebreaker_route_reset(request):
        yield
        return

    from utils import icebreaker_route_state

    states_snapshot = dict(icebreaker_route_state._icebreaker_route_states)
    locks_snapshot = dict(icebreaker_route_state._icebreaker_route_locks)
    try:
        icebreaker_route_state._icebreaker_route_states.clear()
        icebreaker_route_state._icebreaker_route_locks.clear()
        yield
    finally:
        icebreaker_route_state._icebreaker_route_states.clear()
        icebreaker_route_state._icebreaker_route_states.update(states_snapshot)
        icebreaker_route_state._icebreaker_route_locks.clear()
        icebreaker_route_state._icebreaker_route_locks.update(locks_snapshot)


@pytest.fixture(autouse=True)
def _reset_steam_workshop_library_roots():
    """Keep Steam library roots registered by one test out of the next.

    The registry lives on the config manager singleton, which outlives a test;
    a root left behind (usually a tmp_path) would make later /workshop lookups
    search it. Only an already-built singleton is touched, never constructed here.
    """
    module = sys.modules.get("utils.config_manager")
    manager = getattr(module, "_config_manager", None) if module is not None else None
    snapshot = list(getattr(manager, "_steam_workshop_library_roots", None) or [])
    try:
        yield
    finally:
        # Re-read: the module may have been imported for the first time by this test.
        module = sys.modules.get("utils.config_manager")
        manager = getattr(module, "_config_manager", None) if module is not None else None
        if manager is not None:
            manager._steam_workshop_library_roots = list(snapshot)


@pytest.fixture(autouse=True)
def _no_real_geoip_probe(monkeypatch):
    """Keep free-route config reads from contacting ip-api.com.

    ``get_core_config()`` on a free route calls ``_check_non_mainland``, which
    starts the background ``geoip-probe`` thread; its ``_ip_probe_once`` makes a
    real HTTP request. Tests that only need a free-route config would otherwise
    depend on the network and leave a retrying daemon thread behind. With the
    probe never started, the region falls back to Steam / the mainland default,
    exactly as when the probe has no verdict yet.
    ``test_geoip_region_gate.py`` exercises the probe itself and restores the
    real method in its own fixture.

    Unlike the reset fixtures above, this one imports the module on purpose:
    patching only an already-loaded module would miss tests that import it
    for the first time inside the test body.
    """
    from utils.config_manager import core_config

    monkeypatch.setattr(
        core_config.CoreConfigMixin,
        "_ensure_ip_probe_started",
        staticmethod(lambda: None),
    )


@pytest.fixture
def no_sibling_services(monkeypatch):
    """Refuse calls to the memory server and the agent server at once.

    Saving the API settings tells both that the settings changed. Neither runs in
    a unit test, and Windows takes about two seconds to report a connection that
    nobody accepts: every save waited four seconds for an answer these tests do
    not look at. The calls still fail the way they do without the fixture, with
    ``ConnectError``. On a developer's machine it also keeps the tests from telling
    the N.E.K.O that runs there.

    Opt in with ``pytestmark = pytest.mark.usefixtures("no_sibling_services")``;
    not for tests that start one of the two servers themselves.
    """
    import httpx2 as httpx

    import config

    real_send = httpx.AsyncHTTPTransport.handle_async_request

    async def send(self, request):
        ports = {config.MEMORY_SERVER_PORT, config.TOOL_SERVER_PORT}
        if request.url.host in {"127.0.0.1", "localhost"} and request.url.port in ports:
            raise httpx.ConnectError("no sibling service in this test", request=request)
        return await real_send(self, request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)


@pytest.fixture(autouse=True)
def _reset_theater_activity():
    """Keep the in-memory theater activity signal from leaking between tests."""
    module = sys.modules.get("utils.theater_activity")
    if module is not None:
        module.clear_all_theater_activity()
    yield
    module = sys.modules.get("utils.theater_activity")
    if module is not None:
        module.clear_all_theater_activity()


@pytest.fixture(autouse=True)
def _reset_pending_retirements():
    """Stop a retired character name from leaking into the next test.

    The three memory stores keep their pending-retirement set at MODULE level
    on purpose: it has to survive lazy singleton construction, which is the
    whole reason it exists. That also means a test which retires a name poisons
    every later test that builds one of those stores -- the name is seeded as
    retired, and a retired name silently refuses to create its own directory,
    so the failure surfaces as an unrelated "nothing was written" somewhere
    else. Measured: ``retire_character_runtime_caches("Reborn")`` leaves
    ``{"Reborn"}`` in all three sets with nothing to clear it.

    Read through ``sys.modules`` so this costs nothing for the tests that never
    touch those modules, and skip a monkeypatched stand-in that is not a plain
    set -- ``monkeypatch`` restores that one itself.
    """
    yield
    for module_name in (
        "memory.anti_repeat_effects",
        "memory.anti_repeat",
        "memory.startup_greeting_history",
        "memory.user_directives",
    ):
        module = sys.modules.get(module_name)
        pending = getattr(module, "_PENDING_RETIREMENTS", None)
        if isinstance(pending, set):
            pending.clear()

    # Same hazard, worse consequence: the rename write fence is process-wide
    # and has no expiry, so a test that leaves one up makes every later test
    # for that name write nothing at all. The product releases it in a
    # ``finally``; a test that sets it by hand has no such guarantee.
    character_memory = sys.modules.get("utils.character_memory")
    fenced = getattr(character_memory, "_WRITE_FENCED", None)
    if isinstance(fenced, set):
        fenced.clear()


def _reset_character_config_mutation_lock_instance(lock) -> None:
    reset = getattr(lock, "_reset_for_tests", None)
    if callable(reset):
        reset()


@pytest.fixture(autouse=True)
def _reset_character_config_mutation_lock():
    """Keep the process-wide ``character_config_mutation_lock`` unbound between tests.

    ``utils.character_memory.character_config_mutation_lock`` is imported by value
    across more than a dozen routers and services so cooperating mutations share
    one lock. In Python 3.11, ``asyncio.Lock`` lazily binds ``_loop`` on its first
    contended ``acquire()`` and never clears it on ``release()``. Once any test
    contends on the lock in its function-scoped event loop (e.g.
    ``test_self_settings.py`` or ``test_chat_avatar_router.py``), any later test
    in the same xdist worker that contends on it in a new loop fails with
    ``RuntimeError: ... is bound to a different event loop`` (issue #4403).

    Resetting the singleton in place before and after each unit test preserves
    cross-module lock identity inside every test while clearing ``_loop``,
    ``_waiters``, ``_locked``, ``generation``, and ``_settled`` between tests.
    Looked up through ``sys.modules`` so tests that never import
    ``utils.character_memory`` pay no import cost.
    """
    character_memory = sys.modules.get("utils.character_memory")
    initial_lock = (
        getattr(character_memory, "character_config_mutation_lock", None)
        if character_memory is not None
        else None
    )
    _reset_character_config_mutation_lock_instance(initial_lock)
    try:
        yield
    finally:
        character_memory = sys.modules.get("utils.character_memory")
        current_lock = (
            getattr(character_memory, "character_config_mutation_lock", None)
            if character_memory is not None
            else None
        )
        _reset_character_config_mutation_lock_instance(current_lock)
        if initial_lock is not None and initial_lock is not current_lock:
            _reset_character_config_mutation_lock_instance(initial_lock)


def _is_theater_test_module(request) -> bool:
    """Return whether the requesting test lives in a ``test_theater_*`` file."""

    path = getattr(request.node, "path", None)
    return path is not None and path.name.startswith("test_theater_")


@pytest.fixture(autouse=True)
def _enable_theater_review_modules(request, monkeypatch):
    """Keep every optional theater module on for regression tests.

    The product ships the theater module switches off by default (only the actor
    reply runs), but the review-chain regressions were written against the
    modules-on behaviour: they assert the second opinion, the fast review, the
    shared rewrite budget and the output-retry contract. Enabling them here keeps
    those tests testing what they document; tests that exercise the switches
    themselves rebind ``aload_theater_module_options`` and still win.

    Theater test files (``test_theater_*``) get the workflow imported here, so a
    test that imports it inside the test body sees the same options whether or
    not another module imported it first. Any other module is patched only when
    the workflow is already loaded: importing it for every test pulls the whole
    theater stack into modules that stub parts of ``utils``/``memory`` at import
    time (e.g. test_timeindex_batched_read.py), which then fail with
    ModuleNotFoundError when they happen to run first.
    """

    workflow = sys.modules.get("services.theater.numeric_v2_workflow")
    if workflow is None:
        if not _is_theater_test_module(request):
            return
        from services.theater import numeric_v2_workflow as workflow
    from services.theater import numeric_v2_options
    from services.theater.numeric_v2_options import default_options

    # Exercise retained review implementations despite the temporary production pause.
    # Speed-first regressions explicitly restore False and the real options loader.
    monkeypatch.setattr(numeric_v2_options, "MODEL_REVIEWS_ENABLED", True)

    async def _all_on() -> dict[str, bool]:
        # Delivery validation is a new purely programmatic check; exclude it from existing regressions to avoid silently changing their assertions.
        return {key: True for key in default_options() if key != 'review_delivery'}

    monkeypatch.setattr(workflow, "aload_theater_module_options", _all_on, raising=False)




@pytest.fixture(autouse=True)
def _stub_theater_continuity_check(request, monkeypatch):
    """Orchestration fixtures isolate the new post-draft check from model transport.

    Native contract tests retain the real adapter; dedicated gate tests supply
    their own verdicts to exercise repair, rejection and atomic persistence.
    """
    if not _is_theater_test_module(request) or request.node.path.name in {"test_theater_numeric_v2_contract_gate.py", "test_theater_numeric_v2_contract_evidence.py"}:
        return
    from services.theater.numeric_v2_evaluator import NumericV2MetricEvaluator
    original = NumericV2MetricEvaluator.verify_contract_boundaries

    async def check(self, **kwargs):
        if kwargs.get("session") is not None:
            if kwargs.get("proposed_offer") is not None:
                kwargs["diagnostics"]["offer_actionable"] = True
            return ()
        return await original(self, **kwargs)

    monkeypatch.setattr(NumericV2MetricEvaluator, "verify_contract_boundaries", check)


@pytest.fixture(autouse=True)
def _stub_theater_story_evidence(request, monkeypatch):
    """Supply a positive model verdict to tests exercising unrelated turn mechanics."""
    if not _is_theater_test_module(request) or request.node.path.name == "test_theater_numeric_v2_natural_fact_approval.py":
        return
    from services.theater.numeric_v2_evaluator import NumericV2MetricEvaluator, NumericV2StoryEvidenceReview

    async def approve(self, *, claims, ending_route, **kwargs):
        return NumericV2StoryEvidenceReview(tuple(range(len(claims))), ending_route is not None)

    monkeypatch.setattr(NumericV2MetricEvaluator, "review_story_evidence", approve)


@pytest.fixture
def arbiter_logs_reach_caplog(monkeypatch):
    """Let ``caplog`` see the realtime response arbiter's records for one test.

    The arbiter logs under ``N.E.K.O.Main``. Importing ``main_logic.core`` runs
    ``setup_logging``, which stops ``N.E.K.O`` propagating to root, and caplog
    only listens on root. Opt in with
    ``pytestmark = pytest.mark.usefixtures("arbiter_logs_reach_caplog")``.
    """
    from main_logic.omni_realtime_client import _response_arbiter

    logger = _response_arbiter.logger
    while logger is not None:
        monkeypatch.setattr(logger, "propagate", True)
        logger = logger.parent
