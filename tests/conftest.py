import os as _os
import sys as _sys
from pathlib import Path as _Path

# Project root must be on sys.path before importing `utils.*` — works even when
# the project isn't installed as a wheel (e.g. bare `python -m pytest tests/`).
_project_root = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), '..'))
if _project_root not in _sys.path:
    _sys.path.insert(0, _project_root)

def _ensure_builtin_live2d_unpacked(model_name):
    # Some tests read static/<model>/* directly (Live2D model). The models are
    # shipped as assets/<model>.tar.gz; auto-unpack so pytest works without
    # requiring build_frontend to have been run.
    archive = _Path(_project_root) / "assets" / f"{model_name}.tar.gz"
    target_root = _Path(_project_root) / "static"
    target_dir = target_root / model_name
    marker = target_dir / f"{model_name}.moc3"
    if not archive.exists():
        return
    if marker.exists() and marker.stat().st_mtime >= archive.stat().st_mtime:
        return
    import shutil
    import sys
    import tarfile
    if target_dir.exists():
        shutil.rmtree(target_dir)
    with tarfile.open(archive, "r:gz") as tf:
        # filter='data' added in Python 3.12; archive ships in-repo (trusted).
        if sys.version_info >= (3, 12):
            tf.extractall(target_root, filter="data")
        else:
            tf.extractall(target_root)
    # tarfile preserves archived member mtimes by default, so the marker would
    # stay older than the archive's filesystem mtime → freshness gate above
    # would re-extract on every session. Refresh marker so subsequent runs skip.
    marker.touch()


for _builtin_live2d_model in ("yui-origin", "yui-lolita"):
    _ensure_builtin_live2d_unpacked(_builtin_live2d_model)

# Before ANY product module is imported: telemetry opt-out, inherited storage-root
# variables dropped, logs redirected out of the real Documents/N.E.K.O/logs, and
# ConfigManager root resolution pointed at a throwaway root (module-level
# get_config_manager() singletons run the migration chain on import). Shared with
# plugin/tests/conftest.py; see tests/process_isolation.py for why each step is there.
from tests.process_isolation import isolate_test_process as _isolate_test_process

_isolate_test_process()

import asyncio
import asyncio.runners
import asyncio.coroutines
import nest_asyncio

nest_asyncio.apply()

_orig_asyncio_run = asyncio.run
_orig_runner_run = asyncio.runners.Runner.run

def _nested_runner_run(self, coro, *, context=None):
    """Allow Runner.run() when an event loop is already running (Playwright greenlet)."""
    if not asyncio.coroutines.iscoroutine(coro):
        raise ValueError(f"a coroutine was expected, got {coro!r}")
    self._lazy_init()
    nest_asyncio._patch_loop(self._loop)
    task = self._loop.create_task(coro, context=context)
    try:
        return self._loop.run_until_complete(task)
    finally:
        if not task.done():
            task.cancel()
            with __import__("contextlib").suppress(asyncio.CancelledError):
                self._loop.run_until_complete(task)


def _compat_asyncio_run(main, *, debug=None, loop_factory=None):
    """Preserve Python 3.12's loop_factory support after nest_asyncio patches asyncio.run."""
    if loop_factory is None:
        if asyncio.events._get_running_loop() is not None:
            return _orig_asyncio_run(main, debug=debug)
        # nest_asyncio's run() reuses the thread's default loop, and its
        # run_until_complete() returns as soon as the task is done, before the
        # done-callbacks that completion queued get a turn. The loop is then
        # left alone, so those callbacks never run. One of them is anyio's
        # worker.stop (registered by to_thread.run_sync / Starlette's
        # run_in_threadpool), and its worker is a non-daemon thread blocked
        # on queue.get(), so the interpreter can never exit. Run the loop for
        # one more step, as the stock asyncio.run() would have.
        loop = asyncio.get_event_loop()
        try:
            return _orig_asyncio_run(main, debug=debug)
        finally:
            if not loop.is_closed() and not loop.is_running():
                loop.run_until_complete(asyncio.sleep(0))

    with asyncio.runners.Runner(debug=debug, loop_factory=loop_factory) as runner:
        return runner.run(main)


asyncio.runners.Runner.run = _nested_runner_run
asyncio.run = _compat_asyncio_run

# asyncio's time limits stop charging this process for the seconds a CI machine stands still.
# Before any test or product module can bind one of the replaced names.
from tests.support import stall_free_timeouts as _stall_free_timeouts  # noqa: E402

_stall_free_timeouts.install()

# Load anyio's asyncio backend now, before any test can patch asyncio. It binds
# `from asyncio import sleep` once per process, so a test that patches the
# global asyncio.sleep while the backend loads for the first time would leave
# anyio.sleep_forever() returning at once and break later TestClient WebSockets.
try:
    import anyio._backends._asyncio  # noqa: E402,F401
except ImportError:
    # The module is private to anyio. If a release moves it, skip the preload
    # rather than fail collection of every test.
    pass

import os
import sys
import threading
import time
import json
import logging
import re
import socket
from unittest.mock import patch
from pathlib import Path

import uvicorn

# (Project root was already inserted into sys.path at the top of this file
# so the early `from utils import logger_config` works without `uv sync`.)

import pytest

from tests.utils.llm_judger import LLMJudger

logger = logging.getLogger(__name__)


SYSTEM_CHROME_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
_RUNTIME_TEST_PORTS: dict[str, int] = {}
_RUNTIME_TEST_PORT_RETRY_LIMIT = 10

# Ports the runtime fixtures bind, in the order they get a slot in a worker's band.
_RUNTIME_TEST_PORT_SLOTS = ("MEMORY_SERVER_PORT", "MAIN_SERVER_PORT")
# Deterministic per-worker bands live BELOW the Windows ephemeral range
# (49152-65535), so an unrelated process asking the OS for "any free port"
# cannot be handed a slot this run has reserved.
_XDIST_PORT_BAND_BASE = 21000
# Highest worker index the deterministic scheme covers. A band is exactly this
# many workers wide, so retry band N starts where band N-1's last worker ends
# and no worker's candidate can alias another's -- at ANY index below the cap.
#
# The previous span (128, "room for 64 workers") aliased the moment a 64th
# worker existed: gw64 attempt 0 landed on gw0 attempt 1. It went unnoticed
# because the check I wrote iterated range(64) -- the implementation's own
# assumption used as the test's bound, which can only ever agree with it
# (CodeRabbit, #3022). Above the cap there is no safe slot, so the allocator
# says so instead of aliasing.
_XDIST_PORT_MAX_WORKERS = 256
_XDIST_PORT_BAND_ATTEMPTS = 8

# Map camelCase keys in api_keys.json to UPPER_SNAKE_CASE env vars expected by ConfigManager
KEY_MAPPING = {
    "assistApiKeyQwen": "ASSIST_API_KEY_QWEN",
    "assistApiKeyOpenai": "ASSIST_API_KEY_OPENAI",
    "assistApiKeyGlm": "ASSIST_API_KEY_GLM",
    "assistApiKeyStep": "ASSIST_API_KEY_STEP",
    "assistApiKeySilicon": "ASSIST_API_KEY_SILICON",
    "assistApiKeyGemini": "ASSIST_API_KEY_GEMINI",
    "assistApiKeyKimi": "ASSIST_API_KEY_KIMI",
    "assistApiKeyKimiCode": "ASSIST_API_KEY_KIMI_CODE",
    "assistApiKeyMimo": "ASSIST_API_KEY_MIMO",
    "assistApiKeyMimoTokenPlan": "ASSIST_API_KEY_MIMO_TOKEN_PLAN",
}

# Process-wide clock guard: compare at runtime independently of patch technique (see tests/clock_guard.py).
# pytest discovers hooks by name in conftest, so this import has no explicit call site;
# it is not dead code: removing it disables the process-wide clock guard, letting global patches pass again.
from tests.clock_guard import pytest_runtest_call  # noqa: F401,E402

# Storage-root environment guard (tests/storage_root_env_guard.py): if NEKO_STORAGE_SELECTED_ROOT
# leaks into process environment, every later temporary ConfigManager ignores patched directories and writes
# directly to the developer's actual runtime root (this erased six characters from characters.json on 2026-09-01).
# As with clock_guard, pytest discovers hooks by name; the import has no explicit call site but is not dead code.
from tests.storage_root_env_guard import (  # noqa: E402
    pytest_runtest_setup,  # noqa: F401
    pytest_runtest_teardown,  # noqa: F401
    pytest_sessionstart,  # noqa: F401
)

# xdist crash guard (tests/xdist_crash_guard.py): with --max-worker-restart 0 (Windows CI), a
# worker that crashes before reporting its collection would otherwise end the run green with no
# test run. Hooks are discovered by name; the import has no explicit call site but is not dead code.
from tests.xdist_crash_guard import (  # noqa: E402
    pytest_sessionfinish,  # noqa: F401
    pytest_testnodedown,  # noqa: F401
)


@pytest.fixture(autouse=True)
def _reset_memory_summary_alerts_state():
    """Keep process-level memory summary alert state isolated across tests."""
    def _reset():
        mod = _sys.modules.get("utils.memory_summary_alerts")
        if mod is not None:
            mod._reset_for_tests()
        cs = _sys.modules.get("main_logic.cross_server")
        if cs is not None and hasattr(cs, "reset_split_process_summary_alert_state"):
            cs.reset_split_process_summary_alert_state()

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def _reset_prompt_gender_record():
    """Forget which card gender the previous test recorded, so prompts start from today's wording."""
    yield
    gender = _sys.modules.get("config.prompts._gender")
    if gender is not None:
        gender.record_character_genders({}, "")


@pytest.fixture
def wall_clock_timeouts():
    """asyncio's time limits run on the wall clock in this test, as in the standard library.

    For a test that moves the clock and expects a limit to be up at once; see
    tests/support/stall_free_timeouts.py for how limits are timed otherwise.
    """
    with _stall_free_timeouts.wall_clock_timeouts():
        yield


@pytest.fixture
def real_root_resolution():
    """Restore ConfigManager's genuine directory resolution for this test.

    tests/conftest.py stubs it session-wide so no unpatched ConfigManager can
    reach the user's real runtime root. Tests whose SUBJECT is that resolution
    ask for this fixture; they patch sys.platform / Path.home / the environment
    themselves and run inside tmp_path, so the real methods stay off the
    developer's directories.
    """
    from utils.config_manager import ConfigManager

    from tests import real_root_isolation

    with real_root_isolation.real_resolution(ConfigManager):
        yield


def pytest_addoption(parser):
    parser.addoption(
        "--run-manual",
        action="store_true",
        default=False,
        help="run manual integration tests (real API calls, screen/browser control)",
    )


def pytest_configure(config):
    # A plugin of its own, not hooks imported here: this conftest already takes
    # its pytest_runtest_teardown from storage_root_env_guard, and pytest finds
    # conftest hooks by name, so a second one here would replace that one.
    from tests import teardown_watchdog

    if not config.pluginmanager.is_registered(teardown_watchdog):
        config.pluginmanager.register(teardown_watchdog, "neko-teardown-watchdog")
    # Real-data write guard (tests/real_data_write_guard.py): a test that tries to write
    # into this machine's real N.E.K.O directories fails with the path and the stack.
    # A plugin of its own for the same reason as the watchdog above.
    from tests import real_data_write_guard

    real_data_write_guard.register(config)
    config.addinivalue_line("markers", "manual: requires human supervision and real API/screen/browser")
    config.addinivalue_line("markers", "unit: unit tests")
    config.addinivalue_line("markers", "frontend: frontend integration tests")

    # Auto-install Playwright browsers if not already present - unless this
    # run cannot drive a browser at all. On a fresh CI runner the install
    # takes ~170 s, which used to be most of every Windows unit job's startup.
    if _run_may_need_playwright(config.args, config.invocation_params.dir):
        _ensure_playwright_browsers()


_UNIT_TEST_DIR = _Path(__file__).resolve().parent / "unit"


def _run_may_need_playwright(args, invocation_dir) -> bool:
    """Whether the paths pytest was given can reach a Playwright browser.

    False only when every argument is a ``.py`` file under tests/unit whose
    source never mentions Playwright: tests there drive a browser by calling
    ``sync_playwright()`` themselves, while tests/frontend and tests/e2e also
    get one through pytest-playwright fixtures (``page``, ``mock_page``) that
    a file does not have to name. A directory, a node id outside tests/unit,
    or no argument at all keeps the old behaviour. Argument files
    (``pytest @shard.args``) are expanded into ``args`` before this runs.
    """
    if not args:
        return True
    for arg in args:
        path = _Path(str(arg).split("::", 1)[0])
        if not path.is_absolute():
            path = _Path(invocation_dir) / path
        try:
            path = path.resolve()
            if path.suffix != ".py" or not path.is_file() or _UNIT_TEST_DIR not in path.parents:
                return True
            if "playwright" in path.read_text(encoding="utf-8", errors="replace").lower():
                return True
        except OSError:
            return True
    return False


def _ensure_playwright_browsers():
    """Try to install Playwright chromium if missing. Never blocks the session.

    When the default Playwright CDN (cdn.playwright.dev) is unreachable or
    returns an error (e.g. 403), we fall back to Google's public
    Chrome-for-Testing storage bucket as an alternative download mirror by
    setting ``PLAYWRIGHT_DOWNLOAD_HOST``.
    """
    import subprocess

    # ── 1. Probe: can we already launch chromium? ──────────────────────
    def _launches() -> bool:
        try:
            probe = subprocess.run(
                [sys.executable, "-c",
                 ("from playwright.sync_api import sync_playwright;"
                  "p=sync_playwright().start(); b=p.chromium.launch(headless=True);"
                  "b.close(); p.stop()")],
                capture_output=True, text=True, timeout=30,
            )
            return probe.returncode == 0
        except Exception as exc:
            logger.debug("Playwright probe failed: %s", exc)
            return False

    if _launches():
        return  # Already installed – nothing to do.

    # ── 2. Attempt installation ────────────────────────────────────────
    logger.info("Playwright chromium not found, attempting install...")

    # Google's public bucket mirrors the same paths that Playwright expects
    # under cdn.playwright.dev.  We use it as a fallback when the default
    # CDN is blocked or unavailable (common in CI / sandboxed environments).
    _FALLBACK_MIRROR = "https://storage.googleapis.com/chrome-for-testing-public"

    install_commands = [
        [sys.executable, "-m", "playwright", "install", "chromium", "--with-deps"],
        [sys.executable, "-m", "playwright", "install", "chromium"],
    ]
    if sys.platform == "win32":
        # There --with-deps installs a Windows Server feature (Media Foundation),
        # which takes minutes; only needed when the browser does not start without it.
        install_commands.reverse()

    # Try each command twice: first with the default CDN, then with the
    # Google mirror.  We iterate (default-env, mirror-env) x (commands).
    env_variants = [
        None,           # default environment (Playwright's own CDN)
        {"PLAYWRIGHT_DOWNLOAD_HOST": _FALLBACK_MIRROR},
    ]

    for extra_env in env_variants:
        for cmd in install_commands:
            try:
                run_env = os.environ.copy()
                if extra_env:
                    run_env.update(extra_env)
                result = subprocess.run(
                    cmd, capture_output=True, text=True,
                    timeout=300, env=run_env,
                )
                if result.returncode == 0:
                    if sys.platform == "win32" and "--with-deps" not in cmd and not _launches():
                        logger.info("Chromium installed but does not start; installing its system packages.")
                        continue
                    logger.info("Playwright chromium installed successfully.")
                    return
                else:
                    logger.debug(
                        "Install attempt failed (rc=%d): %s\nstderr: %s",
                        result.returncode, " ".join(cmd), result.stderr[-500:] if result.stderr else "",
                    )
            except subprocess.TimeoutExpired:
                logger.warning("Playwright install timed out for command: %s", " ".join(cmd))
            except Exception as exc:
                logger.debug("Playwright install error: %s", exc)

    logger.warning(
        "Could not auto-install Playwright browsers. "
        "Frontend/e2e tests will likely fail. "
        "Run manually: python -m playwright install chromium --with-deps"
    )

def pytest_collection_modifyitems(config, items):
    if not config.getoption("--run-manual", default=False):
        skip_manual = pytest.mark.skip(reason="needs --run-manual to run")
        for item in items:
            if "manual" in item.keywords:
                item.add_marker(skip_manual)


def _find_free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _port_is_bindable(port: int) -> bool:
    """Whether 127.0.0.1:``port`` can be bound right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _xdist_worker_index() -> int | None:
    """``gw7`` -> 7. None when not running under an xdist worker."""
    match = re.fullmatch(r"gw(\d+)", os.environ.get("PYTEST_XDIST_WORKER", ""))
    return int(match.group(1)) if match else None


def _xdist_band_port(port_name: str) -> int | None:
    """A port reserved for this worker by arithmetic rather than by probing.

    ``_find_free_local_port`` asks the OS for an ephemeral port and closes the
    probe socket before anything binds it, so two workers probing at the same
    moment can be handed the same port -- and on Windows SO_REUSEADDR lets the
    second server bind it anyway, which is how a worker ends up silently talking
    to another worker's server.

    Deriving the port from the worker index removes the window instead of making
    it narrower: two workers cannot compute the same slot.

    An occupied slot retries in the next band rather than giving up immediately,
    because the fallback path is the uncoordinated probe this function exists to
    avoid -- sending two workers there at once re-creates exactly the collision
    it prevents (Codex, #3022). Every retry is still a multiple of the band span
    plus this worker's own index, so no attempt by one worker can ever land on
    an attempt by another. None means all bands were occupied, which leaves the
    caller no better option than probing.
    """
    index = _xdist_worker_index()
    if index is None or port_name not in _RUNTIME_TEST_PORT_SLOTS:
        return None
    offset = _RUNTIME_TEST_PORT_SLOTS.index(port_name)
    for port in _xdist_band_candidates(index, offset):
        if _port_is_bindable(port):
            return port
    return None


def _xdist_band_candidates(index: int, offset: int) -> list[int]:
    """Every port worker ``index`` may use for slot ``offset``, in order.

    Exposed so the regression test can enumerate the real candidates instead of
    re-deriving the arithmetic -- a test that recomputes the formula agrees with
    the implementation by construction and cannot catch an aliasing bug in it.

    Empty above ``_XDIST_PORT_MAX_WORKERS``: no slot exists that is guaranteed
    not to belong to another worker, and handing back an aliased one would be
    worse than falling through to the probe.
    """
    if index >= _XDIST_PORT_MAX_WORKERS:
        return []
    slots = len(_RUNTIME_TEST_PORT_SLOTS)
    span = _XDIST_PORT_MAX_WORKERS * slots
    ports = []
    for attempt in range(_XDIST_PORT_BAND_ATTEMPTS):
        port = _XDIST_PORT_BAND_BASE + attempt * span + index * slots + offset
        if port > 65535:
            break
        ports.append(port)
    return ports


def _set_runtime_test_port(port_name: str, port_value: int) -> None:
    os.environ[f"NEKO_{port_name}"] = str(port_value)

    try:
        import config as config_module
    except (ModuleNotFoundError, ImportError) as exc:
        if getattr(exc, "name", None) == "config":
            return
        raise

    setattr(config_module, port_name, port_value)


def _resolve_runtime_test_port(port_name: str) -> int:
    env_name = f"NEKO_{port_name}"
    raw_value = os.environ.get(env_name)
    if raw_value and os.environ.get("PYTEST_XDIST_WORKER"):
        # Under xdist the controller imports this conftest during collection,
        # allocates the pair, and writes it into its own os.environ — which
        # execnet then hands to every worker. Honouring the inherited value
        # gives all N workers the SAME port, so two workers running a
        # `mock_memory_server` test at the same time bind the same address.
        # On Windows SO_REUSEADDR lets the second bind succeed instead of
        # failing, so the collision is silent: the readiness probe is answered
        # by whichever server got there first and the suite stays green while
        # one worker talks to another worker's server.
        #
        # A worker therefore always allocates its own pair. Pinning a single
        # port by env var has no coherent meaning across N workers anyway; the
        # variable keeps working for single-process runs, which is what it was
        # added for.
        logger.debug(
            "Ignoring inherited %s=%r in xdist worker %s; allocating a private port",
            env_name,
            raw_value,
            os.environ.get("PYTEST_XDIST_WORKER"),
        )
        raw_value = None
    if not raw_value:
        banded = _xdist_band_port(port_name)
        if banded is not None:
            return banded
    if raw_value:
        try:
            port_value = int(raw_value)
        except ValueError:
            logger.warning("Ignoring invalid %s=%r", env_name, raw_value)
        else:
            if 1 <= port_value <= 65535:
                return port_value
            # Port 0 makes uvicorn bind randomly while readiness still connects to 0, hanging the test;
            # negatives and values >65535 are invalid. Treat all as unset and reallocate.
            logger.warning(
                "Ignoring out-of-range %s=%r (must be 1..65535)",
                env_name,
                raw_value,
            )
    return _find_free_local_port()


def _initialize_runtime_test_ports() -> None:
    if _RUNTIME_TEST_PORTS:
        for port_name, port_value in _RUNTIME_TEST_PORTS.items():
            _set_runtime_test_port(port_name, port_value)
        return

    for port_name in ("MEMORY_SERVER_PORT", "MAIN_SERVER_PORT"):
        port_value = _resolve_runtime_test_port(port_name)
        if port_value in _RUNTIME_TEST_PORTS.values():
            logger.warning(
                "Resolved duplicate runtime test port %s=%s; selecting a new port",
                port_name,
                port_value,
            )
            for attempt in range(1, _RUNTIME_TEST_PORT_RETRY_LIMIT + 1):
                fallback_port = _find_free_local_port()
                if fallback_port not in _RUNTIME_TEST_PORTS.values():
                    port_value = fallback_port
                    break
                logger.warning(
                    "Duplicate fallback runtime test port %s=%s on attempt %s/%s",
                    port_name,
                    fallback_port,
                    attempt,
                    _RUNTIME_TEST_PORT_RETRY_LIMIT,
                )
            else:
                raise RuntimeError(
                    f"Unable to allocate unique runtime test port for {port_name} "
                    f"after {_RUNTIME_TEST_PORT_RETRY_LIMIT} attempts"
                )
        _RUNTIME_TEST_PORTS[port_name] = port_value
        _set_runtime_test_port(port_name, port_value)


def _get_runtime_test_port(port_name: str) -> int:
    _initialize_runtime_test_ports()
    return _RUNTIME_TEST_PORTS[port_name]


_initialize_runtime_test_ports()


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args):
    """
    Force locale to zh-CN and enable fake media streams for testing.
    """
    return {
        **browser_context_args,
        "locale": "zh-CN",
        "permissions": ["microphone", "camera"],
    }

@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args, browser_name):
    launch_args = {
        **browser_type_launch_args,
        "args": [
            "--use-fake-ui-for-media-stream",
            "--use-fake-device-for-media-stream",
        ]
    }
    if browser_name == "chromium" and SYSTEM_CHROME_PATH.exists():
        launch_args["executable_path"] = str(SYSTEM_CHROME_PATH)
    return launch_args

@pytest.fixture(scope="session", autouse=True)
def loaded_api_keys():
    """Load API keys from tests/api_keys.json and set environment variables."""
    # Find api_keys.json in tests directory relative to this conftest file
    key_file = os.path.join(os.path.dirname(__file__), 'api_keys.json')
    if not os.path.exists(key_file):
        logger.warning(f"API keys file not found at {key_file}. Integration tests may fail.")
        return {}
    
    try:
        with open(key_file, 'r', encoding='utf-8') as f:
            keys = json.load(f)
        
        # Set env vars and return the keys dict for reference
        for json_key, env_var in KEY_MAPPING.items():
            if json_key in keys and keys[json_key]:
                os.environ[env_var] = keys[json_key]
            else:
                logger.warning(f"Key {json_key} missing in api_keys.json")
                
        return keys
    except Exception as e:
        logger.error(f"Failed to load API keys: {e}")
        return {}

@pytest.fixture(scope="session")
def llm_judger():
    """Fixture providing an LLMJudger instance. Generates report at session end."""
    judger = LLMJudger()
    yield judger
    # Auto-generate report when session finishes
    report_path = judger.generate_report()
    if report_path:
        logger.info(f"Test report generated: {report_path}")

@pytest.fixture(scope="session")
def clean_user_data_dir(tmp_path_factory):
    """
    Creates a temporary user data directory for testing (Session scoped).
    Patches ConfigManager to use this directory.
    """
    # Create session temp dir
    tmp_path = tmp_path_factory.mktemp("neko_test_data")
    if not (tmp_path / "Xiao8").exists():
        (tmp_path / "Xiao8").mkdir()
    
    # Hot-patch the existing ConfigManager singleton if it exists
    # And patch any NEW instances via class patch
    from utils.config_manager import get_config_manager
    from pathlib import Path

    # Ensure we get the singleton (creating it if necessary)
    # Use 'N.E.K.O' as default app name if creating new
    cm = get_config_manager('N.E.K.O') 
    
    # Save original state
    original_docs_dir = cm.docs_dir
    original_app_docs_dir = cm.app_docs_dir
    original_anchor_root = cm.anchor_root
    original_selected_root = cm.selected_root
    original_committed_selected_root = cm.committed_selected_root
    original_reported_current_root = cm.reported_current_root
    original_recovery_committed_root_unavailable = cm.recovery_committed_root_unavailable
    original_config_dir = cm.config_dir
    original_memory_dir = cm.memory_dir
    original_live2d_dir = cm.live2d_dir
    original_vrm_dir = cm.vrm_dir
    original_vrm_animation_dir = cm.vrm_animation_dir
    original_mmd_dir = cm.mmd_dir
    original_mmd_animation_dir = cm.mmd_animation_dir
    original_workshop_dir = cm.workshop_dir
    original_chara_dir = cm.chara_dir
    original_project_config_dir = cm.project_config_dir
    original_project_memory_dir = cm.project_memory_dir

    # Overwrite with temp paths
    # We essentially re-run the path logic from __init__ but with tmp_path as docs_dir
    cm.docs_dir = Path(tmp_path)
    # Ensure app docs dir exists
    import shutil
    if cm.app_docs_dir.exists():
        new_app_docs_dir = Path(tmp_path) / "N.E.K.O"
        shutil.copytree(
            str(cm.app_docs_dir),
            str(new_app_docs_dir),
            dirs_exist_ok=True,
            # Chromium/Electron may leave special files such as SingletonSocket / SingletonLock,
            # which are not user data and can break copytree on macOS. Theater Sessions
            # are also runtime data; copying active developer saves makes browser tests depend on pretest enactment state.
            ignore=shutil.ignore_patterns("Singleton*", "theater"),
        )
    
    cm.app_docs_dir = cm.docs_dir / "N.E.K.O"
    cm.app_docs_dir.mkdir(parents=True, exist_ok=True)
    cm.anchor_root = cm.app_docs_dir
    cm.selected_root = cm.app_docs_dir
    cm.committed_selected_root = cm.app_docs_dir
    cm.reported_current_root = cm.app_docs_dir
    cm.recovery_committed_root_unavailable = False
    
    cm.config_dir = cm.app_docs_dir / "config"
    cm.memory_dir = cm.app_docs_dir / "memory"
    cm.live2d_dir = cm.app_docs_dir / "live2d"
    cm.vrm_dir = cm.app_docs_dir / "vrm"
    cm.vrm_animation_dir = cm.vrm_dir / "animation"
    cm.mmd_dir = cm.app_docs_dir / "mmd"
    cm.mmd_animation_dir = cm.mmd_dir / "animation"
    cm.workshop_dir = cm.app_docs_dir / "workshop"
    cm.chara_dir = cm.app_docs_dir / "character_cards"
    cm.mmd_dir.mkdir(parents=True, exist_ok=True)
    cm.mmd_animation_dir.mkdir(parents=True, exist_ok=True)
    
    # Update project dirs to mimic app/config separation or point to temp if needed
    cm.project_config_dir = cm.config_dir
    cm.project_memory_dir = cm.memory_dir

    # Keep browser/e2e tests isolated from the developer machine's real
    # storage bootstrap state. The session temp root should start as a ready
    # app root unless a test explicitly mocks a blocked storage state.
    from utils.storage_policy import save_storage_policy

    cm.save_root_state(cm.build_default_root_state())
    storage_migration_path = cm.local_state_dir / "storage_migration.json"
    if storage_migration_path.exists():
        storage_migration_path.unlink()

    # Also patch the class method for any NEW instances that might be created
    patcher = patch("utils.config_manager.ConfigManager._get_documents_directory", return_value=tmp_path)
    legacy_patcher = patch("utils.config_manager.ConfigManager.get_legacy_app_root_candidates", return_value=[])
    patcher.start()
    legacy_patcher.start()
    
    try:
        with patch.object(cm, "_get_standard_data_directory_candidates", return_value=[tmp_path]):
            save_storage_policy(cm, selected_root=cm.app_docs_dir, selection_source="test")
            yield tmp_path
    finally:
        patcher.stop()
        legacy_patcher.stop()
        # Restore original state
        cm.docs_dir = original_docs_dir
        cm.app_docs_dir = original_app_docs_dir
        cm.anchor_root = original_anchor_root
        cm.selected_root = original_selected_root
        cm.committed_selected_root = original_committed_selected_root
        cm.reported_current_root = original_reported_current_root
        cm.recovery_committed_root_unavailable = original_recovery_committed_root_unavailable
        cm.config_dir = original_config_dir
        cm.memory_dir = original_memory_dir
        cm.live2d_dir = original_live2d_dir
        cm.vrm_dir = original_vrm_dir
        cm.vrm_animation_dir = original_vrm_animation_dir
        cm.mmd_dir = original_mmd_dir
        cm.mmd_animation_dir = original_mmd_animation_dir
        cm.workshop_dir = original_workshop_dir
        cm.chara_dir = original_chara_dir
        cm.project_config_dir = original_project_config_dir
        cm.project_memory_dir = original_project_memory_dir

@pytest.fixture
def mock_page(page):
    """
    Configures a Playwright page with console logging and error capture.
    """
    def log_console(msg):
        print(f"Browser Console: {msg.text}")
    
    page.on("console", log_console)
    page.on("pageerror", lambda err: print(f"Browser Error: {err}"))
    return page

@pytest.fixture(scope="session")
def mock_memory_server():
    """
    Runs a minimal mock memory server on a free local port to satisfy core.py's
    requirement to fetch contextual memory before starting a session.
    """
    from fastapi import FastAPI
    from fastapi.responses import PlainTextResponse

    memory_port = _get_runtime_test_port("MEMORY_SERVER_PORT")

    app = FastAPI()

    @app.get("/new_dialog/{character}")
    def get_memory(character: str):
        return PlainTextResponse(f"Mock memory context for {character}.")

    import httpx2 as httpx

    def _is_memory_server_ready(timeout_seconds: float = 1.0) -> bool:
        # HTTP readiness is better than raw TCP connect: it proves FastAPI is serving,
        # not merely that a socket listens. _get_runtime_test_port dynamically allocates ports
        # to support parallel pytest runs.
        try:
            with httpx.Client(timeout=timeout_seconds, proxy=None, trust_env=False) as client:
                response = client.get(f"http://127.0.0.1:{memory_port}/new_dialog/healthcheck")
            return response.status_code == 200
        except (httpx.HTTPError, OSError):
            return False

    try:
        if _is_memory_server_ready():
            yield
            return
    except (httpx.HTTPError, OSError) as exc:
        logger.debug("Memory server readiness check failed, starting mock server: %s", exc)

    config = uvicorn.Config(app, host="127.0.0.1", port=memory_port, log_level="error")
    server = uvicorn.Server(config)

    def run_server():
        server.run()

    thread = threading.Thread(target=run_server, daemon=True)
    thread.start()

    start_time = time.time()
    while time.time() - start_time < 10:
        if _is_memory_server_ready():
            break
        time.sleep(0.5)
    else:
        raise RuntimeError(f"Mock memory server failed to start on {memory_port}")

    yield

    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture()
def emote_template_library_dir(tmp_path, monkeypatch):
    from main_routers import emote_template_router

    directory = tmp_path / "emote-templates"
    monkeypatch.setattr(emote_template_router, "_template_library_directory", lambda: directory)
    return directory


@pytest.fixture()
def builtin_emote_template_dir():
    from main_routers.emote_template_router import _builtin_template_directory

    directory = _builtin_template_directory()
    if not directory.is_dir():
        pytest.skip("YUI desktop template assets are not installed")
    return directory


@pytest.fixture(scope="session")
def running_server(clean_user_data_dir, mock_memory_server):
    """
    Starts the backend server in a background thread for testing.
    Waits for port to be ready.
    Depends on clean_user_data_dir to ensure config is patched BEFORE import.
    """
    test_port = _get_runtime_test_port("MAIN_SERVER_PORT")

    from app.main_server import app
    config = uvicorn.Config(app, host="127.0.0.1", port=test_port, log_level="error")
    server = uvicorn.Server(config)

    def run_server():
        server.run()

    thread = threading.Thread(target=run_server, daemon=True)
    thread.start()

    # Wait for server to start
    # Simple check loop
    start_time = time.time()
    while time.time() - start_time < 10:
        try:
            with socket.create_connection(("127.0.0.1", test_port), timeout=1):
                break
        except (OSError, ConnectionRefusedError):
            time.sleep(0.5)
            continue
    else:
        raise RuntimeError("Test server failed to start")

    yield f"http://127.0.0.1:{test_port}"

    # Force-terminate uvicorn: graceful shutdown first, then force-kill
    server.should_exit = True
    thread.join(timeout=10)
    if thread.is_alive():
        logger.warning("Uvicorn server didn't stop gracefully, force-killing thread")
        import ctypes
        tid = thread.ident
        if tid is not None:
            res = ctypes.pythonapi.PyThreadState_SetAsyncExc(
                ctypes.c_ulong(tid), ctypes.py_object(SystemExit)
            )
            if res > 1:
                # If it returns > 1, we need to reset it
                ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(tid), None)
        thread.join(timeout=3)
