# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Register the guards for every test tree under ``plugin/``.

``neko-plugin check --release`` also loads this file, as ``-p plugin.conftest``,
for a plugin kept outside the checkout.

conftest hooks only reach descendants of the directory they live in, so the one
in ``plugin/tests/conftest.py`` leaves the six sibling roots under
``plugin/plugins/<name>/tests/`` unguarded when run directly. This file sits
above all of them.

Deliberately does **not** touch ``sys.path``. Pinning the repo root here flips
module resolution for those trees (the venv's editable install points at the
main checkout, so in a worktree they currently import the main copy), which
changes what they test and was observed to alter results. Registering a hook
should not move code out from under the tests it guards, so the guard is loaded
straight off its file path instead.
"""

import importlib.util as _importlib_util
import os as _os
from pathlib import Path as _Path

import pytest as _pytest

# Telemetry opt-out before any test imports utils.token_tracker (it reads the switch
# once, at import, and flushes usage to the production server at process exit).
# plugin/tests and tests/ get the same through tests/process_isolation.py; the
# plugin/plugins/<name>/tests trees only pass through here.
_os.environ["NEKO_DO_NOT_TRACK"] = "1"

_REPO_ROOT = _Path(__file__).resolve().parents[1]


def _load(name: str, relative: str):
    spec = _importlib_util.spec_from_file_location(name, _REPO_ROOT / relative)
    module = _importlib_util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_GUARD = _load("_neko_clock_guard", "tests/clock_guard.py")
_FAKE_CLOCK = _load("_neko_fake_clock", "tests/fake_clock.py")

# pytest discovers hooks by name in conftest's namespace; this is live code, and deleting it disables the guard.
pytest_runtest_call = _GUARD.pytest_runtest_call

# Real-data write guard (tests/real_data_write_guard.py), armed here as well: in the
# plugin/plugins/<name>/tests trees only the logs are redirected (pytest_configure below),
# so the guard is the only thing between a plugin's other files and this machine's real
# N.E.K.O directories. Loaded off its path like the clock guard; its state lives in one
# module shared with tests/conftest.py.
_REAL_DATA_WRITE_GUARD = _load("_neko_real_data_write_guard", "tests/real_data_write_guard.py")
_REAL_DATA_WRITE_GUARD.install()
_PROCESS_ISOLATION = _load("_neko_process_isolation", "tests/process_isolation.py")


def pytest_configure(config):
    _REAL_DATA_WRITE_GUARD.register(config)
    # Not at import: this loads product modules, and tests/conftest.py and
    # plugin/tests/conftest.py, when they run too, must come first.
    _PROCESS_ISOLATION.redirect_logs()


@_pytest.fixture
def patch_module_clock():
    """Provide ``tests.fake_clock.patch_module_clock`` as a fixture.

    These sibling trees may run without repository root on sys.path (this file intentionally
    does not pin it; see above). A direct ``from tests.fake_clock import ...`` in another checkout
    could resolve to a different copy. Supplying a fixture removes that dependency.
    """
    return _FAKE_CLOCK.patch_module_clock
