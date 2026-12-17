# -*- coding: utf-8 -*-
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

"""Recover interrupted character renames / deletes for a start that skips the launcher.

The launcher does this itself before it starts the servers (see
``_recover_interrupted_character_operations`` in ``launcher_core.runtime``).
The container entry point (``docker/entrypoint.sh``) starts the three servers
directly, so it runs this module first, as the user the servers run as::

    python -m launcher_core.character_operation_recovery

It runs the recovery on the data root the servers are about to use and logs
one line per journal it found, plus how long it took, to stdout and to the
main server's log file in the data root. It has to finish before the memory
server starts: once that server opens a character's database, the
character's directories can no longer be moved back.

The data root comes from the environment this process inherits, as for the
container's servers (the compose file sets ``NEKO_STORAGE_SELECTED_ROOT``
for all of them). The launcher instead clears inherited storage variables
and resolves the root from the committed policy; doing that here could make
the recovery scan another root than the one the servers use. As the
launcher, it does not migrate the config files (``migrate=False``).

The container has no counterpart of the launcher's storage migration, so the
launcher's step that carries journals to the new root after a migration has
nothing to do here.

There is no time limit. A recovery is normally a few directory renames; on a
slow volume with a large directory to put back, a ``docker stop`` in the
meantime kills it after the grace period. Every run cut short counts as an
attempt, and a journal is given up after three.

It never stops the start: every failure is logged and the exit status is
always 0. What stays pending is noted by the main server at its startup
(``defer_pending_character_operations``), as for any start without the
launcher.
"""

from __future__ import annotations

import logging
import sys
import time

# The journal module logs as the main server, so the recovery's lines and its
# own go to that server's log file, ahead of what the server writes once up.
_LOG_SERVICE = "Main"


def _logger() -> logging.Logger:
    try:
        from utils.logger_config import get_module_logger

        return get_module_logger(__name__, _LOG_SERVICE)
    except Exception:  # noqa: BLE001 - logging must not stop the recovery
        return logging.getLogger(__name__)


def _set_up_logging() -> None:
    """Log to stdout and to the main server's log file in the data root."""
    from utils.logger_config import setup_logging

    setup_logging(service_name=_LOG_SERVICE, silent=True)


def _log_to_stdout_only() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def _load_config_manager():
    from config import APP_NAME
    from utils.config_manager import get_config_manager

    # The root from the inherited environment, as the servers resolve it; no
    # config file migration, which the servers do.
    return get_config_manager(APP_NAME, migrate=False)


def run() -> int:
    """Recover what is pending in the data root and log the outcome. Always returns 0."""
    log = _logger()
    started = time.monotonic()
    try:
        from services.character_operation_journal import recover_pending_character_operations

        reports = recover_pending_character_operations(_load_config_manager())
    except Exception:  # noqa: BLE001 - recovery must never stop the start
        log.error("character operation recovery could not run; starting the servers anyway", exc_info=True)
        return 0
    elapsed = time.monotonic() - started
    for report in reports:
        log.warning("character operation recovery: %s", report)
    if reports:
        log.info("character operation recovery handled %d journal(s) in %.1f s", len(reports), elapsed)
    else:
        log.info("no interrupted character rename or delete to recover (%.2f s)", elapsed)
    return 0


def main() -> int:
    try:
        _set_up_logging()
    except Exception as exc:  # noqa: BLE001 - logging set-up must not stop the recovery
        print(f"[CharacterRecovery] log file unavailable, logging to stdout only: {exc!r}", file=sys.stderr, flush=True)
        _log_to_stdout_only()
    return run()


if __name__ == "__main__":
    sys.exit(main())
