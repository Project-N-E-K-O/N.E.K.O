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

"""The whole of what a row of the journal keeps only the beginning or the end of.

A row of the ledger keeps a preview of a long text (the arguments of a call,
its result, a thought). The whole is a file of the session's ``journal/``
directory, named after the row it belongs to and the field: a page asks for
it by (commission, sequence number, field), never by a path, and the name is
made here from those three (``name_of``).

Written on a thread of its own, never awaited by whoever handles a runtime's
events (``FullTexts.put``): one that cannot be written leaves the preview as
the only thing there is. A text longer than ``JOURNAL_FULL_TEXT_MAX_BYTES``
is not kept whole, nor is anything once a session's directory holds
``JOURNAL_SESSION_MAX_BYTES`` of them: the row says so (``keeps``), before
anything is written.

The files are a session's record like its transcript, and go when that does
(``SpaceKeeper._clean_session_with_bytes``).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from nekopower.host.journal.text import units

logger = logging.getLogger(__name__)

JOURNAL_DIR_NAME = "journal"
# The fields a whole is kept for: of a call, its arguments, its result and its output while it runs;
# of a thought, its words.
FIELDS: frozenset[str] = frozenset({"args", "result", "output", "text"})
_SAFE = re.compile(r"[^A-Za-z0-9_.-]")
# How much of a whole a page is given at a time, in characters.
CHUNK_CHARS = 20_000


def name_of(commission_id: str, seq: int, field: str) -> str:
    """Return the file name of the whole of ``field`` of the row ``(commission_id, seq)``."""
    return f"{_SAFE.sub('_', str(commission_id))}-{int(seq)}-{_SAFE.sub('_', field)}.txt"


class FullTexts:
    """Writes and reads what is kept whole, for every session, on a thread of its own."""

    def __init__(self) -> None:
        self._executor: ThreadPoolExecutor | None = None
        # How much is kept in each session's directory: counted here as it is written, from
        # what the directory held when it was first written to in this process.
        self._used: dict[str, int] = {}
        self._counting: set[str] = set()

    def _pool(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nekopower-journal")
        return self._executor

    def keeps(self, session_dir: Path | str | None, text: str) -> bool:
        """Return whether the whole of ``text`` would be kept in ``session_dir``, and count it there if so."""
        from config.nekopower_settings import JOURNAL_FULL_TEXT_MAX_BYTES, JOURNAL_SESSION_MAX_BYTES

        if not session_dir:
            return False
        size = len(text.encode("utf-8", "surrogatepass"))
        if size > JOURNAL_FULL_TEXT_MAX_BYTES:
            return False
        key = str(session_dir)
        if key not in self._used:
            self._used[key] = 0
            self._count_soon(key)
        if self._used[key] + size > JOURNAL_SESSION_MAX_BYTES:
            return False
        self._used[key] += size
        return True

    def _count_soon(self, key: str) -> None:
        """Add what the directory already holds to the count of it, on the writing thread."""
        if key in self._counting:
            return
        self._counting.add(key)

        def count() -> int:
            total = 0
            try:
                with os.scandir(Path(key) / JOURNAL_DIR_NAME) as found:
                    for item in found:
                        if item.is_file(follow_symlinks=False):
                            total += item.stat(follow_symlinks=False).st_size
            except OSError:
                return 0
            return total

        def counted(future: Any) -> None:
            self._counting.discard(key)
            try:
                self._used[key] = self._used.get(key, 0) + int(future.result())
            except Exception:  # noqa: BLE001 - counted as empty
                pass

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._counting.discard(key)
            return
        loop.run_in_executor(self._pool(), count).add_done_callback(counted)

    def put(self, session_dir: Path | str, commission_id: str, seq: int, field: str, text: str, *, append: bool = False) -> None:
        """Write the whole of ``field`` of a row, or add to it (``append``), on the writing thread; never waited for."""
        if field not in FIELDS:
            raise ValueError(f"no whole is kept of {field!r}")
        target = Path(session_dir) / JOURNAL_DIR_NAME / name_of(commission_id, seq, field)

        def write() -> None:
            from config.nekopower_settings import JOURNAL_FULL_TEXT_MAX_BYTES

            try:
                if append and target.is_file():
                    # Added to piece by piece (the output of a call as it runs): no longer than one whole may be.
                    if target.stat().st_size + len(text.encode("utf-8", "surrogatepass")) > JOURNAL_FULL_TEXT_MAX_BYTES:
                        return
                target.parent.mkdir(parents=True, exist_ok=True)
                with open(target, "a" if append else "w", encoding="utf-8", errors="surrogatepass", newline="") as out:
                    out.write(text)
            except OSError:
                logger.warning("the whole of a journal row could not be kept; its preview stays", exc_info=True)

        try:
            self._pool().submit(write)
        except RuntimeError:
            # Shut down: kept as a preview only.
            pass

    async def read(self, session_dir: Path | str, commission_id: str, seq: int, field: str, offset: int) -> dict[str, Any] | None:
        """Return ``{"text", "next", "size"}`` of a whole from ``offset`` (characters) on; None where none is kept.

        ``size`` counts the whole in UTF-16 code units; ``next`` is the
        ``offset`` of what follows, None at the end.
        """
        if field not in FIELDS:
            return None
        target = Path(session_dir) / JOURNAL_DIR_NAME / name_of(commission_id, seq, field)

        def read() -> str | None:
            try:
                if target.is_symlink() or not target.is_file():
                    return None
                return target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return None

        whole = await asyncio.get_running_loop().run_in_executor(self._pool(), read)
        if whole is None:
            return None
        start = max(0, int(offset))
        end = start + CHUNK_CHARS
        return {"text": whole[start:end], "next": end if end < len(whole) else None, "size": units(whole)}

    def close(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False)
            self._executor = None
