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

It gets the config manager the way the launcher does, runs the recovery and
logs one line per journal it found. It has to finish before the memory server
starts: once that server opens a character's database, the character's
directories can no longer be moved back.

The container has no counterpart of the launcher's storage migration, so the
launcher's step that carries journals to the new root after a migration has
nothing to do here.

It never stops the start: every failure is logged and the exit status is
always 0. What stays pending is noted by the main server at its startup
(``defer_pending_character_operations``), as for any start without the
launcher.
"""

from __future__ import annotations

import logging
import sys

logger = logging.getLogger(__name__)


def _attach_console_handler() -> None:
    """Send this one-shot process's log records, the recovery's own included, to stdout."""
    from utils.logger_config import create_console_stream_handler, create_log_formatter

    handler = create_console_stream_handler("stdout")
    handler.setFormatter(create_log_formatter())
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def _load_config_manager():
    from config import APP_NAME
    from utils.config_manager import get_config_manager

    # As the launcher: without migrating the config files, which the servers do.
    return get_config_manager(APP_NAME, migrate=False)


def run() -> int:
    """Recover what is pending in the data root and log the outcome. Always returns 0."""
    try:
        from services.character_operation_journal import recover_pending_character_operations

        reports = recover_pending_character_operations(_load_config_manager())
    except Exception:  # noqa: BLE001 - recovery must never stop the start
        logger.error("character operation recovery could not run; starting the servers anyway", exc_info=True)
        return 0
    if not reports:
        logger.info("no interrupted character rename or delete to recover")
    for report in reports:
        logger.warning("character operation recovery: %s", report)
    return 0


def main() -> int:
    try:
        _attach_console_handler()
    except Exception as exc:  # noqa: BLE001 - logging set-up must not stop the recovery
        print(f"[CharacterRecovery] console logging unavailable: {exc!r}", file=sys.stderr, flush=True)
    return run()


if __name__ == "__main__":
    sys.exit(main())
