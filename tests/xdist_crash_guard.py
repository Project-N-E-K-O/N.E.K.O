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
"""Fail the session when an xdist worker crashed and was not replaced.

The Windows CI jobs run xdist with ``--max-worker-restart 0`` so that a test
hitting the pytest-timeout limit (thread method, which ends the worker) is not
retried on replacement workers until the job ceiling. The flag has a gap: when
a worker dies before it has reported its collection (an access violation in a
native import, out of memory, a runner hiccup), xdist schedules nothing, records
no crashed test and only shuts down. pytest then exits 0 when another worker had
reported a non-empty collection, or 5 ("no tests collected") otherwise. The
related shards in unit-tests.yml map 5 to success, so that job is green with no
test run either way; the unit-fast / runtime lanes of unit-test-shards.yml
would pass on 0 and report 5 as an empty marker instead of a crash. The JUnit
report has no ``crashed while running`` entry for the cut-short check of the
``--lf`` re-run to find.

These hooks turn that into exit 1 (tests failed). They only act when restarts
are disabled, a worker went down with an error, and pytest was about to exit 0
or 5; every other run keeps its exit status. ``pytest_testnodedown`` is an
xdist hook, hence ``optionalhook=True``: without it ``-p no:xdist`` fails with
"unknown hook". Imported by tests/conftest.py and plugin/tests/conftest.py, which
the current CI invocations all load (``pytest tests/unit``, the related shards'
``@file`` lists of tests/unit paths in unit-tests.yml and unit-test-shards.yml,
``pytest plugin/tests``). A run that collects both directories registers the
hooks twice; the guard acts once.
"""

from __future__ import annotations

import pytest

_crashed_workers: list[str] = []


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    # Called on the xdist controller; error is None for a worker that shut down normally.
    worker_id = str(node.gateway.id)
    if error is not None and worker_id not in _crashed_workers:
        _crashed_workers.append(worker_id)


def _restarts_disabled(config: pytest.Config) -> bool:
    value = config.getoption("maxworkerrestart", None)
    try:
        return value is not None and int(value) == 0
    except (TypeError, ValueError):
        return False


def pytest_sessionfinish(session: pytest.Session, exitstatus):
    if not _crashed_workers or not _restarts_disabled(session.config):
        return
    if exitstatus not in (pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED):
        return
    if getattr(session, "_neko_xdist_crash_guard_applied", False):
        return
    session._neko_xdist_crash_guard_applied = True
    session.exitstatus = pytest.ExitCode.TESTS_FAILED
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    message = (
        f"xdist worker(s) {', '.join(_crashed_workers)} crashed with --max-worker-restart 0; "
        f"tests that were not run are not reported, so exit {int(exitstatus)} is changed to 1"
    )
    if reporter is not None:
        reporter.write_line(message, red=True)
    else:
        print(message)
