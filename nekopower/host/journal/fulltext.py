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
(``SpaceKeeper._clean_session_with_bytes``). A commission that becomes another
session's takes its own along (``FullTexts.move``), on the same thread: they
are in one place, that of the session it is in, which is where they are read
and with what they are cleaned.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import re
import shutil
from collections.abc import Callable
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


def _held_in(session_dir: str) -> int:
    """How many bytes a session's ``journal/`` holds. Blocking."""
    total = 0
    try:
        with os.scandir(Path(session_dir) / JOURNAL_DIR_NAME) as found:
            for item in found:
                if item.is_file(follow_symlinks=False):
                    total += item.stat(follow_symlinks=False).st_size
    except OSError:
        return 0
    return total


def _nothing() -> None:
    """Done in turn on the writing thread, after what was handed to it before."""


def _broken_mark(target: Path) -> Path:
    """Where it is said that a whole could not be written, and could not be removed either: none is kept of it."""
    return target.with_name(target.name + ".broken")


def _drop(target: Path) -> None:
    """Keep nothing of a whole there is only a part of: a part is not to be read as all there was."""
    try:
        target.unlink(missing_ok=True)
    except OSError:
        # Where it cannot be removed, it is said beside it that it is not whole.
        try:
            _broken_mark(target).touch()
        except OSError:
            logger.warning("a journal whole left in part could not be marked so", exc_info=True)


def _wholes_of(commission_id: str, journal: Path) -> list[str]:
    """The names of the wholes of one commission (``name_of``) a ``journal/`` holds. Blocking.

    By the whole of the name, not by how it begins: the id of one commission may
    begin with that of another. One marked as not whole is left out: it is none.
    """
    fields = "|".join(sorted(FIELDS))
    its = re.compile(rf"{re.escape(_SAFE.sub('_', str(commission_id)))}-\d+-(?:{fields})\.txt")
    with os.scandir(journal) as found:
        names = [item.name for item in found if its.fullmatch(item.name) and item.is_file(follow_symlinks=False)]
    return [name for name in names if not _broken_mark(journal / name).exists()]


def _carry(kept: Path, target: Path) -> None:
    """Move a whole; under the name it is to have it is never there in part. Blocking."""
    try:
        os.replace(kept, target)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    # The two sessions are kept on different volumes (the data root was moved between them).
    part = target.with_name(target.name + ".part")
    try:
        shutil.copyfile(kept, part)
        os.replace(part, target)
    except OSError:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass  # Left beside it: never read under the name of the whole.
        raise
    _drop(kept)


class FullTexts:
    """Writes and reads what is kept whole, for every session, on a thread of its own."""

    def __init__(self) -> None:
        self._executor: ThreadPoolExecutor | None = None
        # How much is kept in each session's directory: counted here as it is written, from
        # what the directory held when it was first written to in this process.
        self._used: dict[str, int] = {}
        # Of that, what was taken (``keeps``) but not yet handed to ``put``: not on disk for a count to find.
        self._unwritten: dict[str, int] = {}
        # One count at a time: what is taken while a directory is counted is not lost to the count.
        self._counting = asyncio.Lock()

    def _pool(self) -> ThreadPoolExecutor:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nekopower-journal")
        return self._executor

    async def keeps(self, session_dir: Path | str | None, text: str) -> bool:
        """Return whether the whole of ``text`` would be kept in ``session_dir``, and count it there if so.

        What the directory holds is counted (on the writing thread, after what
        was handed to it before) before anything is taken for it, and counted
        anew whenever it looks full, as it may have been cleaned meanwhile; what
        was taken but not yet handed over is added to the count.
        """
        from config.nekopower_settings import JOURNAL_FULL_TEXT_MAX_BYTES, JOURNAL_SESSION_MAX_BYTES

        if not session_dir:
            return False
        size = len(text.encode("utf-8", "surrogatepass"))
        if size > JOURNAL_FULL_TEXT_MAX_BYTES:
            return False
        key = str(session_dir)
        async with self._counting:
            if key not in self._used or self._used[key] + size > JOURNAL_SESSION_MAX_BYTES:
                # Not known yet, or full by the count: counted (anew), as it may have been cleaned meanwhile.
                # What is handed over while it is counted is written after the count: in ``unwritten`` still.
                unwritten = self._unwritten.get(key, 0)
                held = await asyncio.get_running_loop().run_in_executor(self._pool(), _held_in, key)
                self._used[key] = held + unwritten
            if self._used[key] + size > JOURNAL_SESSION_MAX_BYTES:
                return False
            self._used[key] += size
            self._unwritten[key] = self._unwritten.get(key, 0) + size
            return True

    def forgo(self, session_dir: Path | str, text: str) -> None:
        """Give back what ``keeps`` took for ``text``, which is not handed to ``put`` after all (its row was not written)."""
        key = str(session_dir)
        size = len(text.encode("utf-8", "surrogatepass"))
        if key in self._used:
            self._used[key] = max(0, self._used[key] - size)
        if key in self._unwritten:
            left = self._unwritten[key] - size
            if left > 0:
                self._unwritten[key] = left
            else:
                self._unwritten.pop(key)

    def put(
        self, session_dir: Path | str, commission_id: str, seq: int, field: str, text: str, *, append: bool = False, opens: bool = True
    ) -> None:
        """Write the whole of ``field`` of a row, or add to it (``append``), on the writing thread; never waited for.

        A piece added that does not open the whole (``opens`` False) is added
        only to a file that is there: where what came before it was not
        written, no whole is kept from there on. A whole that could not be
        written, or that grew longer than one may be, is not left in part:
        none is kept of it, and it reads as such.
        """
        if field not in FIELDS:
            raise ValueError(f"no whole is kept of {field!r}")
        target = Path(session_dir) / JOURNAL_DIR_NAME / name_of(commission_id, seq, field)
        key = str(session_dir)
        if key in self._unwritten:
            left = self._unwritten[key] - len(text.encode("utf-8", "surrogatepass"))
            if left > 0:
                self._unwritten[key] = left
            else:
                self._unwritten.pop(key)

        def write() -> None:
            from config.nekopower_settings import JOURNAL_FULL_TEXT_MAX_BYTES

            try:
                if _broken_mark(target).exists():
                    # Not written whole once, and not removed: nothing is added to it.
                    return
                if append and target.is_file():
                    # Added to piece by piece (the output of a call as it runs): no longer than one whole may be.
                    if target.stat().st_size + len(text.encode("utf-8", "surrogatepass")) > JOURNAL_FULL_TEXT_MAX_BYTES:
                        _drop(target)
                        return
                elif append and not opens:
                    # What came before it is not there (not written, or cleaned away): no whole from here on.
                    return
                target.parent.mkdir(parents=True, exist_ok=True)
                if append:
                    with open(target, "a", encoding="utf-8", errors="surrogatepass", newline="") as out:
                        out.write(text)
                    return
                # A whole written at once is written beside it and put in its place once it is whole:
                # under its own name it is never there in part.
                part = target.with_name(target.name + ".part")
                try:
                    with open(part, "w", encoding="utf-8", errors="surrogatepass", newline="") as out:
                        out.write(text)
                    os.replace(part, target)
                except OSError:
                    try:
                        part.unlink(missing_ok=True)
                    except OSError:
                        pass  # Left beside it: never read under the name of the whole.
                    raise
            except OSError:
                logger.warning("the whole of a journal row could not be kept; its preview stays", exc_info=True)
                # Not left in part: none is kept of it, and nothing is added to it from here on.
                _drop(target)

        try:
            self._pool().submit(write)
        except RuntimeError:
            # Shut down: kept as a preview only.
            pass

    def move(self, commission_id: str, dirs: Callable[[], tuple[Any, Any]]) -> None:
        """Have the wholes of a commission go to the session it is in from here on, on the writing thread; never waited for.

        ``dirs`` returns where the session it was in is kept and where the one it
        is in now is; it is asked on that thread, as it may block. In turn with
        what is written: what was handed over (``put``) for the session it was in
        is written first and goes along, and what is read or written after this
        finds them moved. All of them go, also where the session then holds more
        than ``JOURNAL_SESSION_MAX_BYTES``: nothing more is kept in it then. One
        that cannot be moved stays where it is: it reads as not kept, and goes
        with the session it was left in.
        """

        def carry() -> tuple[str, str] | None:
            was, now = dirs()
            if not was or not now or Path(was) == Path(now):
                return None
            source, target = Path(was) / JOURNAL_DIR_NAME, Path(now) / JOURNAL_DIR_NAME
            try:
                names = _wholes_of(commission_id, source)
            except FileNotFoundError:
                return None
            for name in names:
                try:
                    target.mkdir(parents=True, exist_ok=True)
                    _carry(source / name, target / name)
                    # What was marked there before (one left behind by an earlier move) is this one no more.
                    _broken_mark(target / name).unlink(missing_ok=True)
                except OSError:
                    logger.warning("the whole of a journal row could not go with its commission; its preview stays", exc_info=True)
            return str(was), str(now)

        def counted(done: "asyncio.Future[tuple[str, str] | None]") -> None:
            if done.cancelled():
                return
            if done.exception() is not None:
                logger.warning("the wholes of commission %s could not go with it", commission_id, exc_info=done.exception())
                return
            # What each of the two holds is counted anew with the next one it is to keep.
            for key in done.result() or ():
                self._used.pop(key, None)

        # Until then as well: which two it is about is known on that thread only, so what any session
        # holds is counted anew, and a count waits its turn after this.
        self._used.clear()
        asyncio.get_running_loop().run_in_executor(self._pool(), carry).add_done_callback(counted)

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
                if target.is_symlink() or not target.is_file() or _broken_mark(target).exists():
                    return None
                with open(target, encoding="utf-8", errors="replace", newline="") as kept:
                    return kept.read()
            except OSError:
                return None

        whole = await asyncio.get_running_loop().run_in_executor(self._pool(), read)
        if whole is None:
            return None
        start = max(0, int(offset))
        end = start + CHUNK_CHARS
        return {"text": whole[start:end], "next": end if end < len(whole) else None, "size": units(whole)}

    async def written_out(self) -> None:
        """Wait until what was handed over (``put``) before this is written: the writing thread takes it in turn."""
        if self._executor is None:
            return
        try:
            await asyncio.get_running_loop().run_in_executor(self._executor, _nothing)
        except RuntimeError:
            # Shut down: nothing more is written.
            return

    def close(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False)
            self._executor = None
