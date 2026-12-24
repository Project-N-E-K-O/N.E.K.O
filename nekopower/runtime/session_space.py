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

"""Tells the record of a session by where it lies.

The host keeps each session in a directory of its own
(``nekopower.host.paths``, ``HostPaths.session_dir`` and
``dialogue_session_dir``)::

    task_agents/projects/<project>/sessions/<session id>/
    task_agents/dialogue/<channel>/sessions/<session id>/
    task_agents/dialogue/<session id>/                      (as before there were channels)
    task_agents/sideask/<copy>/                             (a copy made to answer one question)

What lies directly in it under one of ``RECORD_FILES`` (or one of them still
being written), and all of its ``journal/``, is the record of the session. A file of such a name anywhere else
(among the files a session works on, too) is a file like any other. The shape of
the path is what counts, not one root: the data root may have been moved, and the
sessions made before that stay where they were.
"""

from __future__ import annotations

import os
from pathlib import Path

from nekopower.runtime.precompact import PRECOMPACT_FILE
from nekopower.runtime.snapshot import SYSTEM_FILE
from nekopower.runtime.transcript_io import TRANSCRIPT_ARCHIVE_FILE, TRANSCRIPT_FILE, TRANSCRIPT_PARTIAL_FILE

# The files a session keeps of itself: the same as the host refuses when one of them is asked for by its path
# (``TaskAgentManager._rule_on_other_session``; the last two are ``host.paths.DSH_SESSION_NAME`` and
# ``ACP_SESSION_NAME``). And the directory of the whole of its long texts. Left out on purpose: what its tools kept
# (``outputs/``), what it works on (``work/``), its plan and its list of tasks, which are read by others as ever.
RECORD_FILES: frozenset[str] = frozenset({
    TRANSCRIPT_FILE, TRANSCRIPT_ARCHIVE_FILE, TRANSCRIPT_PARTIAL_FILE, PRECOMPACT_FILE, SYSTEM_FILE,
    "dsh-session.json", "acp-session.json",
})
# One that is still being written lies beside it for a moment, under its name and more.
_RECORDS_BEGIN = tuple(sorted(RECORD_FILES))
JOURNAL_DIRECTORY = "journal"
_KINDS = frozenset({"projects", "dialogue"})
# Those that hold directories of sessions themselves, right below ``task_agents``.
_HOLD_SESSIONS = frozenset({"dialogue", "sideask"})


def _parts(path: str) -> tuple[str, ...]:
    # In one case: a search root is written as the model wrote it, and where case does not count it
    # still leads to the same directory. (Session ids are hexadecimal: no two differ by case alone.)
    return tuple(part for part in path.replace(os.sep, "/").lower().split("/") if part)


class OthersRecords:
    """Tells which of what lies below a directory is the record of another session than ``own``. Blocking to make.

    ``own`` is the directory the session that searches is kept in; without one,
    every session is another one.
    """

    def __init__(self, root: Path, own: Path | None) -> None:
        self._root = _parts(os.path.realpath(root))
        self._own = _parts(os.path.realpath(own)) if own is not None else None
        # The directory lies in a journal itself: so does everything below it.
        self._all = self._is_record(self._root)

    def holds(self, relative: str) -> bool:
        """Whether ``relative`` (with ``/``, below the directory, reached through no link) is of such a record."""
        if self._all:
            return True
        relative = relative.lower()
        # Hardly any path has one of these names in it: the rest are not looked at further.
        if not relative.rpartition("/")[2].startswith(_RECORDS_BEGIN) and JOURNAL_DIRECTORY not in relative:
            return False
        return self._is_record(self._root + _parts(relative))

    def _is_record(self, parts: tuple[str, ...]) -> bool:
        for at in range(1, len(parts) - 2):
            # Whether what lies directly in this one are directories of sessions.
            if parts[at] == "sessions":
                if at < 3 or parts[at - 2] not in _KINDS or parts[at - 3] != "task_agents":
                    continue
            elif parts[at] not in _HOLD_SESSIONS or parts[at - 1] != "task_agents":
                continue
            kept = parts[at + 2 :]
            if kept[0] != JOURNAL_DIRECTORY and (len(kept) > 1 or not kept[0].startswith(_RECORDS_BEGIN)):
                continue
            if parts[: at + 2] != self._own:
                return True
        return False
