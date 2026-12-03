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

"""``TaskAgentSpace`` assembly, entry judgment, evidence checks, reviews, and brief generation.

``__init__`` is the single home of every instance attribute (locks,
counters, asking sets, unsettled/reline tracking); the three domain
mixins contribute methods only.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import threading
import time

from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from nekopower.host.ledger import Commission
from nekopower.host.paths import (
    DEFAULT_PROJECT,
    DEFAULT_STRAY_TOPIC,
    SpacePaths,
    is_stray_scope,
    normalize_topic_slug,
    parse_stray_topic,
    safe_segment,
    stray_scope,
)

from .models import (
    logger,
    _DEFAULT_TYPE,
    VERIFIED,
    OBSERVED,
    INFERRED,
    ENTRY_ACTIVE,
    ENTRY_PENDING,
    ENTRY_EXPIRED,
    _OUTDATED,
    _SUPERSEDED_BY,
    ENTRY_RETIRED_KEY,
    ENTRY_EVIDENCE_KIND_KEY,
    EVIDENCE_KIND_CALL_AUDIT,
    CALL_VERIFIED_AT_KEY,
    CALL_VERIFIED_TS_KEY,
    CALL_EVIDENCE_KEY,
    CALL_AUDIT_TTL_OUTDATED,
    _RULE_CONFLICT,
    _STATE_FILE_VERSION,
    _WRITE_ATTEMPTS,
    redact,
    Entry,
    Review,
    _Document,
    _Rested,
    _Known,
    _Note,
    _Taken,
    _CREATED,
    _ADDED,
    _THERE,
    _HELD,
    _BRIEF_CUT_ROOM,
    _STEP_IN_PLACE,
    _STEP_BACK,
    _STEPS_BACK_MAX,
    _HOME_NAMES,
    SpaceError,
    NoteRemoved,
    _NoPlace,
    _Rewritten,
    _NotAsWritten,
    _LineNotAdded,
    _NotMade,
    _LineToPut,
)
from .markdown import (
    _one_line,
    _plain_lines,
    _parse_document,
    _render_document,
    _date,
    _datetime,
    slug,
    normalize_name,
    _entry_type,
    _link,
    _normal,
    _text_mark,
    _digest,
    _NO_TEXT,
    _confidence,
    _stronger,
    _evidence_in,
    _noted_in,
    _set_noted,
    _seen_in,
    _not_among,
    _joined,
    _notes_of,
    _notes_text,
    _strings,
    _uncounted,
    _outside_in,
    _status_of,
    _set_evidence,
    _removed_from,
    _removed_note,
    _removed_there,
    _listed,
    _points_at,
    _said_already,
    _index_marks,
    _index_line,
)
from .evidence import (
    paths_named_in,
    _places_out,
    _not_looked_at,
    _outside_of,
    _gone_for_good,
    _may_be_a_file,
    _speaks_no_more,
    _keep_known,
    is_eligible_call_audit,
    format_call_evidence,
    format_call_verified_ts,
    parse_call_verified_ts,
)
from .projects import ProjectsMixin
from .storage import StorageMixin, _BeforeWriteError
from .tidy import TidyMixin

# Late-binding read point for symbols that tests rebind on
# ``nekopower.host.space`` via ``monkeypatch.setattr`` / ``patch``. Do NOT
# from-import those names here: a from-import snapshots the value at
# import time and the facade patch would silently miss this module.
from nekopower.host import space as _space_facade


class TaskAgentSpace(StorageMixin, ProjectsMixin, TidyMixin):
    """Reads and writes the task agent space. See the module docstring.

    ``paths`` is called in a worker thread (resolving the data root reads
    configuration). The methods without a leading underscore are coroutines
    and may be called from the event loop; the ones with it block.
    ``outside_readable`` says whether the user lets task agents read
    outside the working directories without being asked; with none given
    they are taken not to.
    """

    def __init__(
        self,
        paths: Callable[[], SpacePaths],
        *,
        ledger: Any = None,
        clock: Callable[[], float] = time.time,
        outside_readable: Callable[[], Awaitable[bool]] | None = None,
    ) -> None:
        self._paths_source = paths
        self._ledger = ledger
        self._clock = clock
        self._outside_readable = outside_readable
        self._lock: asyncio.Lock | None = None
        self._workdir_clearing: Callable[[str], bool] | None = None
        self._wait_workdir_clear: Callable[[str], Awaitable[None]] | None = None
        self._any_workdir_clearing: Callable[[], str | None] | None = None
        self._veto_workdir_clear: Callable[[str | None], None] | None = None
        # How many notes each commission has added with ``note_lesson``,
        # and how many of its notes are on their way to be written; by the
        # commission she gave (its task agents' count with its own). Kept
        # while the host runs. Kept apart: only what was added is what
        # commissions are forgotten by when there are many.
        self._added_by: dict[str, int] = {}
        self._adding: dict[str, int] = {}
        self._superseded_by: dict[str, int] = {}
        self._superseding: dict[str, int] = {}
        # Per-(project, entry_id) deletion generation counter so late read
        # recordings from before a deletion never attach to a recreated slug.
        self._usage_gen: dict[tuple[str | None, str], int] = {}
        # Deleted (project, entry_id) pairs whose usage.json purge failed on
        # disk so stale stats are suppressed in memory and purged on next write.
        self._usage_tombstone: set[tuple[str | None, str]] = set()
        # How far the last look at what the entries rest on got, among
        # all their files; the next one goes on from there.
        self._evidence_looked_until = 0
        # For each place, the lock a note holds while the files it names
        # there are looked for before its write (``_evidence_before``).
        self._asking_about: dict[str, asyncio.Lock] = {}
        # The entries a look at those files that was given up on is still
        # at, each with the files of it that are looked at
        # (``check_evidence``).
        self._evidence_unanswered: set[tuple[str | None, str, tuple[str, ...]]] = set()
        # Pending entries tidying merged two guesses into and could not tell
        # then whether they take effect, each with the mark of what the
        # merge wrote (``settle_tidied``). Kept while the host runs: after a
        # restart such an entry waits like any other.
        self._unsettled: dict[tuple[str | None, str], str] = {}
        # Index lines added by ``confirm_entry()`` whose rollback failed with OSError
        # after activation was refused; persisted in ``state.json``, filtered from
        # briefs, and retried on maintenance across restarts.
        self._stale_index_lines: dict[tuple[str | None, str], str] = {}
        self._stale_index_disk_present: bool | None = None
        self._stale_index_gen: int = 0
        # Lines of an index that tidying changed an entry for and could not
        # write; put right by a later round, by what the entry is then
        # (``settle_tidied``).
        self._relines: dict[tuple[str | None, str], _LineToPut] = {}

    def set_workdir_guard(
        self,
        is_clearing: Callable[[str], bool] | None,
        wait_clear: Callable[[str], Awaitable[None]] | None,
        *,
        any_clearing: Callable[[], str | None] | None = None,
        veto_clear: Callable[[str | None], None] | None = None,
    ) -> None:
        """Register callbacks coordinating project restoration with working-directory cleanup."""
        self._workdir_clearing = is_clearing
        self._wait_workdir_clear = wait_clear
        self._any_workdir_clearing = any_clearing
        self._veto_workdir_clear = veto_clear

    async def _evidence_before(
        self, raw: Any, bases: Iterable[str | os.PathLike[str]], *, looked_at: int | None = None
    ) -> tuple[bool, tuple[list[str], list[tuple[str, str]], list[str]]]:
        """Look for the files a note names (``evidence_of``) before its write takes its turn.

        Returns whether the ones outside the working directories were
        looked for, and what was found: the files that count, the others
        with why they do not, and the ones among the first that lie
        outside ``bases``.

        No file a note names is looked for under the lock on the space's
        writes: on a share that does not answer it would hold up every
        write. Here nothing is held, and the look is waited for longer
        (``_asked_off_the_loop``); when the file system does not answer
        by then, none counts, and each is said not to have been looked
        at. Whether task agents may read outside the working directories
        unasked is asked for the look, and again once the write's turn
        has come (``_at_its_turn``).
        """
        roots = [str(base) for base in bases if base]
        named = [item for item in (raw if isinstance(raw, (list, tuple)) else []) if isinstance(item, str) and item.strip()]
        if not named:
            # No file is named: there is nothing to ask.
            return await self._outside_allowed(), ([], [], [])
        from config.nekopower_settings import SPACE_EVIDENCE_MAX_PATHS

        first = named[: looked_at or SPACE_EVIDENCE_MAX_PATHS]
        # One question at a time about a place, among the notes whose
        # files are looked for before their writes: several that name
        # files on one share that does not answer cost one thread, not
        # one each. The ones that waited find the place out, and are not
        # asked. (In one order, so that no two wait for each other.)
        places = {*(_space_facade._place_of(root) for root in roots), *(_space_facade._place_of(item.strip()) for item in first if os.path.isabs(item.strip()))}
        held: list[asyncio.Lock] = []
        try:
            for place in sorted(places):
                lock = self._asking_about.setdefault(place, asyncio.Lock())
                await lock.acquire()
                held.append(lock)
            # Asked once its turn at these places has come, not before it
            # waited for it: the user may have taken it back meanwhile,
            # and a file out there is not looked for then.
            asked = await self._outside_allowed()
            return asked, await self._looked_for(first, roots, asked)
        finally:
            for lock in reversed(held):
                lock.release()

    @staticmethod
    async def _looked_for(
        first: list[str], bases: list[str], asked: bool
    ) -> tuple[list[str], list[tuple[str, str]], list[str]]:
        """Look for the files ``first`` names in ``bases``, leaving out what is in a place that does not answer.

        A working directory in such a place is not looked in, and a file
        there is said not to have been looked at; what is in the others
        is looked for all the same, and counts as ever.
        """
        from config.nekopower_settings import SPACE_EVIDENCE_MAX_PATHS

        out = _places_out()
        roots = [root for root in bases if _space_facade._place_of(root) not in out]
        inside = {_space_facade._place_of(root) for root in roots}

        # With no working directory at all, a path that is not whole has
        # nothing to be read against. That is told at once, and needs no
        # look at the file system: no disk is at fault, and none is
        # waited for, however many questions are out.
        baseless = [item for item in first if not bases and not os.path.isabs(item.strip())]
        told = _space_facade.evidence_of(baseless, [], looked_at=len(baseless))[1] if baseless else []
        asking = [item for item in first if item not in baseless]

        def reached(item: str) -> bool:
            where = item.strip()
            if os.path.isabs(where):
                return _space_facade._place_of(where) not in out
            # Read against the working directories: looked for unless
            # every one of them is in a place that does not answer.
            return bool(roots)

        wanted = [item for item in asking if reached(item)]
        unasked = [item for item in asking if not reached(item)]
        unseen = [*told, *(_not_looked_at(unasked, len(unasked)) if unasked else [])]
        if not wanted:
            return [], unseen, []
        places = {*inside, *(_space_facade._place_of(item.strip()) for item in wanted if os.path.isabs(item.strip()))}

        def look(at: Callable[[Iterable[str]], None]) -> tuple[list[str], list[tuple[str, str]], list[str]]:
            # Where the work was done first, each directory where it is:
            # one on a share that does not answer is what the question is
            # out for, not the files that are looked for after it.
            for root in roots:
                at([_space_facade._place_of(root)])
                _space_facade._real_place(root)
            # Then the files one by one, saying where each is: as
            # ``evidence_of`` does them, until enough of them count.
            counted: list[str] = []
            others: list[tuple[str, str]] = []
            for item in wanted:
                if len(counted) >= SPACE_EVIDENCE_MAX_PATHS:
                    break
                at([_space_facade._place_of(item.strip())] if os.path.isabs(item.strip()) else inside)
                found, rest = _space_facade.evidence_of([item], roots, looked_at=1, outside=asked)
                counted, others = _joined(counted, found, SPACE_EVIDENCE_MAX_PATHS), [*others, *rest]
            at(inside)
            return counted, [*others, *unseen], _outside_of(counted, roots)

        try:
            return await _space_facade._asked_off_the_loop(places, look)
        except (TimeoutError, asyncio.TimeoutError):
            return [], [*told, *_not_looked_at(asking, len(asking))], []

    @staticmethod
    def _at_its_turn(
        asked: bool, found: tuple[list[str], list[tuple[str, str]], list[str]], allowed: bool
    ) -> tuple[list[str], list[tuple[str, str]], list[str], list[str]]:
        """Return what ``_evidence_before`` found, as it counts now that the write's turn has come.

        The files that are on record with the note, the others with why
        they are not, the ones of the first that lie outside the working
        directories, and the ones of the first of which nothing is told
        at this moment, which speak for nothing.

        The user may have taken back meanwhile that task agents read
        outside the working directories unasked: a file found out there
        does not count then. Where they gave it meanwhile, the files
        out there were not looked for, and do not count this time. And
        the write may have waited its turn for a while: a note takes
        effect by a file that exists, not by one that did. So each is
        asked about once more, only so long (``_stood``), this being
        under the lock. One that is gone is no longer on record; one of
        which nothing is told was there a moment ago, and stays.
        """
        counted, others, apart = found
        if asked and not allowed and apart:
            out = set(apart)
            others = [*others, *((path, "outside the working directory") for path in counted if path in out)]
            counted, apart = [path for path in counted if path not in out], []
        there = _space_facade._stood(counted)
        gone = [path for path in counted if there.get(path) is False]
        if gone:
            others = [*others, *((path, "not found") for path in gone)]
            counted = [path for path in counted if path not in gone]
            apart = [path for path in apart if path not in gone]
        return counted, others, apart, [path for path in counted if not there.get(path)]

    # -- entries ----------------------------------------------------------

    def _entry_from(self, path: Path, project: str | None, *, with_content: bool) -> Entry | None:
        text = self._read_text(path)
        if text is None:
            return None
        document = _parse_document(text)
        try:
            modified = path.stat().st_mtime
        except OSError:
            modified = self._clock()
        return self._entry_of(document, path.stem, project, modified, with_content=with_content)

    @staticmethod
    def _entry_of(document: _Document, name: str, project: str | None, modified: float, *, with_content: bool) -> Entry:
        return Entry(
            id=name,
            project=project,
            title=document.get("name") or name,
            description=document.get("description"),
            type=_entry_type(document.get("type")),
            created=document.get("created") or _date(modified),
            updated=document.get("updated") or _date(modified),
            sources=tuple(_listed(document, "sources")),
            content=document.body.strip() if with_content else "",
            confidence=_confidence(document.get("confidence")),
            evidence=tuple(_evidence_in(document)),
            seen=_seen_in(document),
            status=_status_of(document),
            seen_by=tuple(_listed(document, "seen_by")),
            evidence_outside=tuple(_outside_in(document)),
            noted=tuple(_noted_in(document)),
            outdated=document.get(_OUTDATED) if _status_of(document) == ENTRY_EXPIRED else "",
            rule_conflict=document.get(_RULE_CONFLICT),
            tainted=document.get("tainted").strip().lower() in ("yes", "true", "1"),
            retired=document.get(ENTRY_RETIRED_KEY).strip().lower() in ("yes", "true", "1"),
            topic=parse_stray_topic(project),
            evidence_kind=document.get(ENTRY_EVIDENCE_KIND_KEY).strip().lower(),
            call_verified_at=document.get(CALL_VERIFIED_AT_KEY).strip(),
            call_verified_ts=parse_call_verified_ts(document.get(CALL_VERIFIED_TS_KEY)),
            call_evidence=document.get(CALL_EVIDENCE_KEY).strip(),
        )

    def _iter_entries_with_raw(
        self, directory: Path, project: str | None, *, with_content: bool = False
    ) -> Iterator[tuple[Entry, _Document, str]]:
        """Yield ``(Entry, _Document, raw_text)`` triples reading each entry file once."""
        try:
            files = sorted(item for item in directory.iterdir() if item.suffix == ".md" and item.is_file())
        except OSError:
            return
        for path in files:
            raw = self._read_text(path)
            if raw is None:
                continue
            document = _parse_document(raw)
            try:
                modified = path.stat().st_mtime
            except OSError:
                modified = self._clock()
            entry = self._entry_of(document, path.stem, project, modified, with_content=with_content)
            yield entry, document, raw

    def _entries_with_raw(
        self, directory: Path, project: str | None, *, with_content: bool = False
    ) -> list[tuple[Entry, _Document, str]]:
        """Read each entry file once and return ``(Entry, _Document, raw_text)`` triples."""
        return list(self._iter_entries_with_raw(directory, project, with_content=with_content))

    def _entries(self, directory: Path, project: str | None, *, with_content: bool = False) -> list[Entry]:
        return [entry for entry, _doc, _raw in self._iter_entries_with_raw(directory, project, with_content=with_content)]

    def _same_topic(
        self,
        directory: Path,
        project: str | None,
        title: str,
        *,
        kind: str | None = None,
        strict_kind: bool = False,
        exclude_ids: Collection[str] = (),
    ) -> Entry | None:
        """Return the entry of a directory that is about the topic of ``title``, if there is one.

        An entry that has expired is one only by its very title: what it
        says rested on files that are gone, and a note that is merely
        about something like it does not bring that back. A pending entry
        is none at all: nothing is added to a guess for being about the
        same thing. Similarity fallback matches entries of the same type
        only (when ``kind`` is given) so unrelated lessons and references
        with templated titles do not collide. When ``strict_kind`` is True,
        exact title matches also require the same entry type.
        """
        from config.nekopower_settings import SPACE_SAME_TOPIC_SIMILARITY
        from nekopower.host.selection import similarity

        wanted = normalize_name(title)
        wanted_type = _entry_type(kind) if kind is not None else None
        excluded = set(exclude_ids)
        best: tuple[float, Entry] | None = None
        for entry in self._entries(directory, project):
            if entry.status == ENTRY_PENDING or entry.id in excluded:
                continue
            if entry.status == ENTRY_EXPIRED and entry.retired:
                continue
            if strict_kind and wanted_type is not None and entry.type != wanted_type:
                continue
            if normalize_name(entry.title) == wanted:
                return entry
            if entry.status == ENTRY_EXPIRED:
                continue
            if wanted_type is not None and entry.type != wanted_type:
                continue
            score = similarity(entry.title, title)
            if score >= SPACE_SAME_TOPIC_SIMILARITY and (best is None or score > best[0]):
                best = (score, entry)
        return best[1] if best is not None else None

    def _same_note(
        self, directory: Path, project: str | None, title: str, content: str
    ) -> tuple[Entry | None, bool, list[tuple[Entry, bool]]]:
        """Return the entries of a directory that are this very note.

        It is the same note when an entry has the text (as ``_normal``
        compares texts), or is called the same (as it compares titles):
        two commissions that find the same thing do not write it in the
        same words, but a task agent that adds to what is on file uses its
        title. An entry that is merely about a similar topic is not the
        same note; see ``_same_topic`` for that.

        First the one that is in effect or has expired, and whether it
        has the text: the one that has it, else the one of that title.
        Then the pending ones, each with whether it has the text.
        """
        name = _normal(title)
        there_active: Entry | None = None
        there_expired: Entry | None = None
        there_retired: Entry | None = None
        called: Entry | None = None
        waits: list[tuple[Entry, bool]] = []
        try:
            files = sorted(item for item in directory.iterdir() if item.suffix == ".md" and item.is_file())
        except OSError:
            return None, False, []
        for path in files:
            text = self._read_text(path)
            if text is None:
                continue
            document = _parse_document(text)
            try:
                modified = path.stat().st_mtime
            except OSError:
                modified = self._clock()
            has = _said_already(document, content)
            titled = bool(name) and _normal(document.get("name") or path.stem) == name
            if not has and not titled:
                continue
            entry = self._entry_of(document, path.stem, project, modified, with_content=False)
            if entry.status == ENTRY_PENDING:
                waits.append((entry, has))
            elif has:
                if entry.status == ENTRY_ACTIVE:
                    there_active = there_active or entry
                elif entry.status == ENTRY_EXPIRED and entry.retired:
                    there_retired = there_retired or entry
                else:
                    there_expired = there_expired or entry
            elif not (entry.status == ENTRY_EXPIRED and entry.retired):
                called = called or entry
        there = there_active or there_expired or there_retired
        if there is not None:
            return there, True, waits
        return called, False, waits

    @staticmethod
    def _free_name(directory: Path, wanted: str) -> str:
        name, number = wanted, 2
        while (directory / f"{name}.md").exists():
            name = f"{wanted}-{number}"
            number += 1
        return name

    def _file_entry(
        self,
        project: str | None,
        *,
        title: str,
        content: str,
        kind: str,
        description: str = "",
        source: str | None = None,
        into: Entry | None = None,
        known: _Known | None = None,
        may_add: bool = True,
        pending: bool = False,
        dated: tuple[str, str] | None = None,
        allowed: bool = True,
        must_say: bool = False,
        by_files: bool = False,
        told: dict[str, bool | None] | None = None,
        judged_with: _Known | None = None,
        added_on: str | None = None,
        as_marked: list[str] | None = None,
        tainted: bool = False,
        exclude_topic_ids: Collection[str] = (),
        require_local_evidence: bool = False,
        strict_kind: bool = False,
    ) -> tuple[Entry, str]:
        """Keep one entry. Returns it and what became of it: a new file, added to one, or there already.

        ``must_say`` is for a pending entry (``into``) that takes effect
        because it has the text of the note: raises ``_Rewritten``,
        before anything is written, when it no longer says that text, or
        rests on other files than ``into`` did when it was found (the
        note was judged with those). It is not what the note confirmed,
        and takes no effect by it.

        An entry about the same topic is added to: it gets a section with
        today's date at its end, and what it said before stays. Only a
        text that is there already (as ``_normal`` compares texts), as
        what the entry said first or as one of its additions, is not added
        again; one that merely occurs inside a longer text is.

        Whether a note takes effect is told before (``_take_note``).
        ``into`` is the entry that was found to be the same note, where
        one was; ``known`` is what is known of the note beyond its words,
        None for one nobody judged (filed from the console). An entry that
        had expired is in effect again once something is filed into it.

        ``pending`` is for a note that does not take effect: it is kept in
        an entry that says so, and how it is confirmed, and has no line in
        the index. ``into`` is then the pending entry it is the same note
        as, where there is one; no entry about its topic is looked for,
        as a guess adds nothing to what is in effect. Filed into a pending
        entry without ``pending``, a note has the entry take effect: it no
        longer says it is pending, and gets its line. ``dated`` is for a
        pending one that was filed elsewhere some time ago and is brought
        along: the day it was first filed and the day it was last filed,
        which it keeps.

        ``by_files``, ``told`` and ``judged_with`` are as for
        ``_keep_known``.

        ``added_on`` is the day a text that is added was written, where
        that is not today: one that tidying moves from another entry. The
        section it gets is headed by that day, so that what it says of
        "yesterday" means what it meant.

        ``as_marked`` is for tidying, which may change ``into`` only as a
        model was shown it: holds the mark of all its file says
        (``_text_mark``). Raises ``_NotMade``, before anything is written,
        when the file says anything else as it is read to be written; once
        written, holds the mark of what was written.

        ``may_add`` is False for a note whose text was seen to be in
        ``into`` and whose commission has no place left: should the text
        be gone from the entry by now (taken out in an editor at that
        very moment), it is not added again. Raises ``_NoPlace`` then,
        before anything is written. ``allowed`` is whether the user lets
        task agents read outside the working directories unasked; see
        ``_keep_known``.
        """
        from config.nekopower_settings import (
            SPACE_ENTRY_CONTENT_MAX_TOKENS,
            SPACE_ENTRY_DESCRIPTION_MAX_TOKENS,
            SPACE_ENTRY_TITLE_MAX_TOKENS,
            SPACE_EVIDENCE_MAX_PATHS,
            SPACE_SEEN_BY_KEPT,
        )
        from config.prompts.prompts_nekopower_space import SPACE_ENTRY_PENDING_NOTICE

        paths = self._paths()
        self._revive(project)
        title = _space_facade._cut(_one_line(redact(title)), SPACE_ENTRY_TITLE_MAX_TOKENS)
        content = _space_facade._cut(redact(content), SPACE_ENTRY_CONTENT_MAX_TOKENS)
        # A text that is nothing but the marks of a sentence says nothing,
        # and is told from no other such text: all of them have one mark.
        if not title or not _normal(content):
            raise SpaceError("an entry needs a title and a text")
        description = _space_facade._cut(_one_line(redact(description)) or _one_line(content), SPACE_ENTRY_DESCRIPTION_MAX_TOKENS)
        directory = paths.memory_dir(project)
        today = _date(self._clock())
        since, last = dated if dated is not None else ("", "")
        class _StrictKindMismatch(Exception):
            pass

        skipped_ids: set[str] = set(exclude_topic_ids)
        wanted_entry_type = _entry_type(kind)
        while True:
            if into is not None:
                existing: Entry | None = into
            else:
                existing = (
                    None
                    if pending
                    else self._same_topic(
                        directory,
                        project,
                        title,
                        kind=kind,
                        strict_kind=strict_kind,
                        exclude_ids=skipped_ids,
                    )
                )
            if existing is None:
                break
            path = directory / f"{existing.id}.md"

            fresh_text: list[bool] = []

            def add(text: str) -> str:
                # What a look tells is of this attempt: the file is read
                # again, and all of it done again, when it was saved
                # meanwhile. Only what the write that stands was made
                # with is told (below).
                at_write.clear()
                document = _parse_document(text)
                if strict_kind and _entry_type(document.get("type")) != wanted_entry_type:
                    raise _StrictKindMismatch(existing.id)
                fresh = not _said_already(document, content)
                if must_say and (
                    fresh
                    or into is None
                    or (tuple(_evidence_in(document)), tuple(_outside_in(document))) != (into.evidence, into.evidence_outside)
                ):
                    raise _Rewritten("the pending entry says something else by now")
                if tainted and pending and into is not None and fresh:
                    raise _Rewritten("the pending entry no longer contains this tainted text")
                if require_local_evidence and not pending:
                    ev_source = judged_with if judged_with is not None else known
                    local_ev = [
                        ev_path
                        for ev_path in (ev_source.evidence if ev_source is not None else ())
                        if ev_path not in (ev_source.outside if ev_source is not None else ())
                        and ev_path not in (ev_source.untold if ev_source is not None else ())
                    ]
                    checked = _space_facade._stood(local_ev) if local_ev else {}
                    at_write.update(checked)
                    if not any(checked.get(ev_path) is True for ev_path in local_ev):
                        raise _Rewritten(
                            "tainted local evidence disappeared before activation",
                            told=checked,
                            of=existing.id,
                        )
                if fresh and not may_add:
                    raise _NoPlace("the commission has no place left for a text that would be added")
                # Made a second time when the file had to be read again: what
                # was added the first time is still what this filing added.
                fresh_text[:] = [fresh or bool(fresh_text and fresh_text[0])]
                if fresh:
                    addition = f"## {added_on or today}\n\n{content}"
                    document.body = f"{document.body.rstrip()}\n\n{addition}\n"
                if not document.has_meta:
                    return document.body if fresh else text
                # Who filed it is noted even when the text is there already:
                # an entry two commissions filed is not one commission's own.
                filed_by = _listed(document, "sources")
                others = [
                    item
                    for item in dict.fromkeys((*(known.sources_before if known is not None else ()), source))
                    if item and item not in filed_by
                ]
                another = bool(others)
                # The text is in the entry now, added or there already, so
                # its mark is kept: one that was put there in an editor has
                # none yet, and would not be known again once the entry
                # says more than it. Only in an entry that keeps marks; see
                # ``_said_already``.
                marks = _listed(document, "texts")
                unmarked = bool(marks) and _digest(content) not in marks
                # What is known of it beyond its words is kept on the same
                # terms: only in an entry the host made. One the user wrote
                # is theirs; it is given no evidence, no count and no state.
                if not pending and document.get(ENTRY_RETIRED_KEY).strip().lower() in ("yes", "true", "1"):
                    raise SpaceError("this entry was explicitly retired; restore it from the console or file updated guidance")
                try:
                    noted = bool(marks) and _keep_known(
                        document,
                        known,
                        allowed,
                        pending=pending,
                        judged=by_files,
                        told=at_write,
                        judged_with=judged_with,
                    )
                except _Rewritten as exc:
                    # The files that were asked about are on the record of this entry.
                    exc.of = existing.id
                    raise
                redated = False
                if dated is not None:
                    # Brought along: it was not filed today, and has not
                    # waited a day less for having come here.
                    created, updated = document.get("created"), document.get("updated")
                    if since and (not created or since < created):
                        document.set("created", since)
                        redated = True
                    if last and (not updated or last > updated):
                        document.set("updated", last)
                        redated = True
                elif pending and document.get("updated") != today:
                    # Filed again while it waits: it waits from today.
                    document.set("updated", today)
                    redated = True
                untainted = False
                if not pending and document.get("tainted"):
                    document.drop("tainted")
                    untainted = True
                if not fresh and not another and not unmarked and not noted and not redated and not untainted:
                    return text
                if fresh and dated is None:
                    document.set("updated", today)
                if unmarked:
                    document.set("texts", ", ".join([*marks, _digest(content)]))
                if another:
                    document.set("sources", ", ".join([*filed_by, *others]))
                return _render_document(document)

            # What was told of the files the entry rests on, as it was
            # read to be written.
            at_write: dict[str, bool | None] = {}
            try:
                if as_marked is None:
                    self._edit_text(path, add)
                else:
                    # Moved on only once written: a try that is made again (the
                    # file was touched, or saved over right after) compares with
                    # what was there before it, not with what it did not write.
                    base = as_marked[0]
                    results: list[str] = []

                    def add_as_marked(text: str) -> str:
                        results.clear()
                        if _text_mark(text) != base:
                            raise _NotMade(f"{existing.id} changed since it was looked over")
                        result = add(text)
                        results.append(_text_mark(result))
                        return result

                    self._edit_text(path, add_as_marked)
                    if results:
                        as_marked[0] = results[0]
            except _StrictKindMismatch:
                if into is not None:
                    raise SpaceError("entry type changed before write")
                skipped_ids.add(existing.id)
                continue
            if told is not None:
                told.update(at_write)
            how = _ADDED if fresh_text and fresh_text[0] else _THERE
            if pending:
                # Not in effect: no index has a line for it.
                return self._entry_from(path, project, with_content=True) or existing, how
            self._drop_stale_index_line_locked(project, existing.id)
            # Its line in the index is left as it is (the user may have
            # reworded it); only a missing one is put back.
            unlisted: OSError | None = None
            try:
                self._index_add(
                    paths.index(project),
                    _index_line(existing.title, f"{paths.MEMORY_DIR}/{existing.id}.md", existing.description),
                    f"{paths.MEMORY_DIR}/{existing.id}.md",
                )
            except OSError as exc:
                unlisted = exc
            entry = self._entry_from(path, project, with_content=True) or existing
            if unlisted is not None:
                # What was added is in the entry all the same.
                raise _LineNotAdded(entry, how) from unlisted
            return entry, how
        try:
            wanted = slug(title)
        except ValueError:
            wanted = "entry"
        name = self._free_name(directory, wanted)
        # Who it came from and who has seen it, the ones of before first.
        sources = [
            item for item in dict.fromkeys((*(known.sources_before if known is not None else ()), source)) if item
        ]
        seen_by = (
            [item for item in dict.fromkeys((*known.seen_before, known.observer)) if item] if known is not None else []
        )
        document = _Document(
            meta=[
                ("name", title),
                ("description", description),
                ("type", _entry_type(kind)),
                ("created", since or today),
                ("updated", last or today),
                ("sources", ", ".join(sources)),
                # A mark of every text filed; see ``_said_already``.
                ("texts", _digest(content)),
            ],
            body=content,
            has_meta=True,
        )
        stray_topic_val = parse_stray_topic(project) if project is not None else None
        if stray_topic_val is not None and stray_topic_val != DEFAULT_STRAY_TOPIC:
            document.set("topic", stray_topic_val)
        evidence = list(known.evidence[-SPACE_EVIDENCE_MAX_PATHS:]) if known is not None else []
        outside = [path for path in evidence if known is not None and path in known.outside]
        if known is not None and known.confidence:
            document.set("confidence", known.confidence)
        _set_evidence(document, evidence, outside)
        has_confirmed_ev = known is not None and any(path not in known.untold for path in evidence)
        if (
            known is not None
            and known.call_vouched
            and known.call_evidence
            and not pending
            and not has_confirmed_ev
            and known.confidence != VERIFIED
        ):
            document.set(ENTRY_EVIDENCE_KIND_KEY, EVIDENCE_KIND_CALL_AUDIT)
            document.set(CALL_VERIFIED_AT_KEY, known.call_verified_at or today)
            if known.call_verified_ts is not None:
                document.set(CALL_VERIFIED_TS_KEY, format_call_verified_ts(known.call_verified_ts))
            document.set(CALL_EVIDENCE_KEY, known.call_evidence)
        noted = _joined([], _not_among(known.noted, evidence), SPACE_EVIDENCE_MAX_PATHS) if known is not None else []
        _set_noted(document, noted)
        if seen_by:
            document.set("seen", str(len(seen_by)))
            document.set("seen_by", ", ".join(seen_by[-SPACE_SEEN_BY_KEPT:]))
        if pending:
            document.set("status", ENTRY_PENDING)
            # Said in the file itself: a task agent that comes upon it by
            # searching the directory reads there what it is.
            document.set("notice", SPACE_ENTRY_PENDING_NOTICE)
            if tainted:
                document.set("tainted", "yes")
        elif require_local_evidence:
            ev_source = judged_with if judged_with is not None else known
            local_ev = [
                ev_path
                for ev_path in (ev_source.evidence if ev_source is not None else ())
                if ev_path not in (ev_source.outside if ev_source is not None else ())
                and ev_path not in (ev_source.untold if ev_source is not None else ())
            ]
            checked = _space_facade._stood(local_ev) if local_ev else {}
            if told is not None:
                told.update(checked)
            if not any(checked.get(ev_path) is True for ev_path in local_ev):
                raise _Rewritten(
                    "tainted local evidence disappeared before activation",
                    told=checked,
                )
        path = directory / f"{name}.md"
        landed = True
        try:
            self._put_text(path, _render_document(document))
        except _NotAsWritten:
            # In place, and saved over at that very moment. It is a file of
            # the directory all the same and gets its line: without one it
            # would be a file that no index lists.
            landed = False
            logger.warning("a new entry does not hold what was written right after it was written", exc_info=True)
        target = f"{paths.MEMORY_DIR}/{name}.md"
        unlisted = None
        if not pending:
            try:
                self._index_add(paths.index(project), _index_line(title, target, description), target)
            except OSError as exc:
                if not landed:
                    # Neither what was written is there nor a line for it:
                    # nothing of this entry was kept.
                    raise
                unlisted = exc
        entry = self._entry_from(path, project, with_content=True)
        if entry is None:
            # Held by another program just now: told as it was written.
            entry = Entry(
                id=name,
                project=project,
                title=title,
                description=description,
                type=_entry_type(kind),
                created=since or today,
                updated=last or today,
                sources=tuple(sources),
                content=content.strip(),
                confidence=known.confidence if known is not None else "",
                evidence=tuple(evidence),
                seen=max(len(seen_by), 1),
                status=ENTRY_PENDING if pending else ENTRY_ACTIVE,
                seen_by=tuple(seen_by),
                evidence_outside=tuple(outside),
                noted=tuple(noted),
            )
        if unlisted is not None:
            # The entry is a file by now, and is not taken away again.
            raise _LineNotAdded(entry, _CREATED) from unlisted
        return entry, _CREATED

    # -- what the user removed, and what waits -----------------------------

    def _notes(self, path: Path) -> dict[str, Any]:
        """Return what a ``notes.json`` holds; raises OSError when it is there and cannot be read."""
        return _notes_of(self._text_to_change(path))

    def _change_notes(self, path: Path, change: Callable[[dict[str, Any]], None]) -> None:
        """Change a ``notes.json`` by a function of what it holds; one that changes nothing writes nothing."""

        def edit(text: str) -> str:
            data = _notes_of(text)
            before = json.dumps(data, sort_keys=True, ensure_ascii=False)
            change(data)
            if json.dumps(data, sort_keys=True, ensure_ascii=False) == before:
                return text
            return _notes_text(data)

        self._edit_text(path, edit)

    def _removed_of(self, path: Path) -> tuple[set[str], set[str]]:
        """Return what the user removed from a layer, as notes are compared to it (``_removed_from``).

        Nothing when the record cannot be read: a note that takes effect
        by itself is still kept then.
        """
        try:
            return _removed_from(self._notes(path)["removed"])
        except OSError:
            logger.warning("what the user removed from the task agent space cannot be read", exc_info=True)
            return set(), set()

    def _retired_tombstones_of(self, path: Path) -> tuple[set[str], set[str], bool]:
        """Return ``(titles, marks, readable)`` of entries retired via ``forget`` or ``supersedes``."""
        try:
            raw = self._notes(path).get("retired_tombstones", [])
        except OSError:
            logger.warning("retired tombstones in notes.json could not be read; failing closed for call-audit", exc_info=True)
            return set(), set(), False
        if not isinstance(raw, list):
            return set(), set(), True
        titles, marks = _removed_from([item for item in raw if isinstance(item, dict)])
        return titles, marks, True

    def _has_retired_title(self, directory: Path, title: str) -> bool:
        """Return whether ``directory`` contains a retired entry whose title matches ``title``."""
        wanted = _normal(title)
        if not wanted:
            return False
        try:
            files = sorted(item for item in directory.iterdir() if item.suffix == ".md" and item.is_file())
        except OSError:
            return False
        for path in files:
            text = self._read_text(path)
            if text is None:
                continue
            doc = _parse_document(text)
            if (
                doc.get(ENTRY_RETIRED_KEY).strip().lower() in ("yes", "true", "1")
                and _normal(doc.get("name") or path.stem) == wanted
            ):
                return True
        return False

    def _record_retired_tombstone(
        self, path: Path, *, title: str, marks: Iterable[str], reason: str, day: str
    ) -> None:
        """Persist a retired-entry tombstone in ``notes.json`` so call-audit alone cannot auto-revive it."""
        from config.nekopower_settings import SPACE_RETIRED_TOMBSTONES_MAX

        clean_marks = [m for m in dict.fromkeys(marks) if isinstance(m, str) and m and m != _NO_TEXT]
        clean_title = _one_line(title)
        if not clean_title and not clean_marks:
            return

        def update(data: dict[str, Any]) -> None:
            raw = data.get("retired_tombstones")
            items = [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
            items.append(
                {
                    "title": clean_title,
                    "marks": clean_marks,
                    "retired_at": day,
                    "reason": _one_line(reason),
                }
            )
            data["retired_tombstones"] = items[-SPACE_RETIRED_TOMBSTONES_MAX:]

        try:
            self._change_notes(path, update)
        except OSError:
            logger.warning("recording retired tombstone in notes.json failed", exc_info=True)

    def _clear_retired_tombstone(self, path: Path, *, title: str, marks: Iterable[str]) -> None:
        """Remove matching retired tombstones once verified guidance or console restore supersedes them."""
        if not path.is_file():
            return
        wanted_title = _normal(title)
        wanted_marks = {m for m in marks if isinstance(m, str) and m and m != _NO_TEXT}
        if not wanted_title and not wanted_marks:
            return

        def update(data: dict[str, Any]) -> None:
            raw = data.get("retired_tombstones")
            if not isinstance(raw, list) or not raw:
                return
            kept: list[dict[str, Any]] = []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                item_title = _normal(item.get("title"))
                item_marks = {m for m in _strings(item.get("marks")) if m != _NO_TEXT}
                if (wanted_title and item_title == wanted_title) or (wanted_marks and (wanted_marks & item_marks)):
                    continue
                kept.append(item)
            data["retired_tombstones"] = kept

        try:
            self._change_notes(path, update)
        except OSError:
            logger.warning("clearing retired tombstone in notes.json failed", exc_info=True)

    @staticmethod
    def _discard(path: Path) -> None:
        """Remove a pending entry that is not kept any longer. It has no line in any index."""
        try:
            path.unlink()
        except FileNotFoundError:
            return
        except OSError:
            logger.warning("a pending entry that is not kept any longer could not be removed", exc_info=True)

    @staticmethod
    def _whole_texts(document: _Document) -> list[str] | None:
        """Return what a pending entry says as texts that can be filed elsewhere whole. None when it cannot be.

        The texts it was given, one by one, where they can still be told
        apart (``_texts_of``). Where they cannot (the user rewrote it in
        an editor), all it says as one text: nothing is taken for a
        heading of the host's that may be the user's own line. A text is
        no longer than ``SPACE_ENTRY_CONTENT_MAX_TOKENS``; a longer one
        would be cut off where it is filed, and the rest lost with the
        file it came from. Then there is no way to file it whole. A text
        that says nothing is none: an entry that was emptied in the
        console keeps the mark of nothing, and has nothing to file.
        """
        from config.nekopower_settings import SPACE_ENTRY_CONTENT_MAX_TOKENS
        from utils.tokenize import count_tokens

        def whole(text: str) -> bool:
            # As ``_file_entry`` keeps a text, before it cuts it.
            return count_tokens(_plain_lines(redact(text)).strip()) <= SPACE_ENTRY_CONTENT_MAX_TOKENS

        texts = _space_facade._texts_of(document.body, _listed(document, "texts"))
        if texts is None:
            texts = [document.body.strip()]
        texts = [text for text in texts if _normal(text)]
        return texts if all(whole(text) for text in texts) else None

    def _pending_as_read(
        self, path: Path, project: str | None
    ) -> tuple[tuple[int, int] | None, _Document, Entry] | None:
        """Read a pending entry that is to be filed elsewhere: what the file was, what it says, and what it is by that.

        All three from this one reading. What was known of the entry
        before (its title, who has seen it) was read earlier, and the
        user may have saved it from an editor since: judged by a title
        it no longer has, it could be turned down for that title and
        removed as what it is now. None when it is not there, or says
        by now that it is no pending entry.
        """
        before = self._signature(path)
        text = self._read_text(path)
        if text is None:
            return None
        document = _parse_document(text)
        if _status_of(document) != ENTRY_PENDING:
            return None
        try:
            modified = path.stat().st_mtime
        except OSError:
            modified = self._clock()
        return before, document, self._entry_of(document, path.stem, project, modified, with_content=False)

    def _discard_as_read(self, path: Path, before: tuple[int, int] | None) -> bool:
        """Remove a pending entry whose texts were taken somewhere else, unless it was saved since they were read.

        The lock of the space does not hold off an editor. What the user
        saved meanwhile is not in what was taken along, and would be gone
        with the file: so the file stays, a pending entry that says what
        they made it say. ``before`` is what the file was when it was
        read (``_signature``), None when that could not be asked of the
        file system: then it cannot be told to be as it was read, and
        stays as well. Returns whether it was removed.
        """
        if before is None or self._signature(path) != before:
            logger.warning("a pending entry was saved while its texts were filed elsewhere; it is left where it is")
            return False
        self._discard(path)
        return True

    def _crowd_out(self, directory: Path, project: str | None, keep: str | None) -> None:
        """Remove the pending entries of a layer beyond ``SPACE_HELD_MAX_NOTES``: the ones filed longest ago.

        ``keep`` is the one that was just filed, which is never the one
        to go; None when it was brought along with its commission, since
        that one was filed some time ago and goes like any other.
        """
        from config.nekopower_settings import SPACE_HELD_MAX_NOTES

        waiting: list[tuple[str, float, str]] = []
        for entry in self._entries(directory, project):
            if entry.status != ENTRY_PENDING:
                continue
            try:
                modified = (directory / f"{entry.id}.md").stat().st_mtime
            except OSError:
                modified = 0.0
            waiting.append((entry.updated, modified, entry.id))
        over = len(waiting) - SPACE_HELD_MAX_NOTES
        if over <= 0:
            return
        for _updated, _modified, name in sorted(item for item in waiting if item[2] != keep)[:over]:
            self._discard(directory / f"{name}.md")

    def _bases(self, workdir: Any, project: str | None) -> list[str]:
        """Return the directories in which the files a note names are looked for. Blocking.

        Where the work was done, and where its project is. The first is
        the working directory the ledger has for the commission: the one
        it was given or, when it was given none, the one it was taken up
        in, which is on record from then on.
        """
        bases = [str(workdir)] if workdir else []
        if project and not is_stray_scope(project):
            try:
                record = self._project_from(self._paths().project_dir(project))
            except (OSError, ValueError):
                record = None
            if record is not None and record.workdir and record.workdir not in bases:
                bases.append(record.workdir)
        return bases

    async def evidence_bases(self, workdir: str | None, project: str | None) -> list[str]:
        """Return the directories in which the files an entry of a review names are looked for; see ``_bases``."""
        return await self._read(self._bases, workdir, project)

    @staticmethod
    def _kept_words(title: Any, content: Any) -> tuple[str, str]:
        """Return a note's title and text as they are kept, which is how they are compared."""
        from config.nekopower_settings import SPACE_ENTRY_CONTENT_MAX_TOKENS, SPACE_ENTRY_TITLE_MAX_TOKENS

        return (
            _space_facade._cut(_one_line(redact(str(title or ""))), SPACE_ENTRY_TITLE_MAX_TOKENS),
            _space_facade._cut(redact(str(content or "")), SPACE_ENTRY_CONTENT_MAX_TOKENS),
        )

    def _uses_no_place(self, project: str | None, observer: str, title: Any, content: Any) -> bool:
        """Whether a note looks like one that uses none of its commission's places. Reads only; blocking.

        One of the commission's own that waits to take effect: it used
        its place when it began to wait. Or one whose text is in an
        entry already: nothing of it is added. Such a note may be filed
        when the commission has no place left. The second kind matters
        when an entry took effect and its index could not be given the
        line: filed again, the same text adds the line, and no other
        filing would. Whether it does use none is told when it is judged
        (``_take_note``, with ``may_use_place`` False).
        """
        try:
            name, text = self._kept_words(title, content)
            if not _normal(text):
                return False
            same, has_text, waits = self._same_note(self._paths().memory_dir(project), project, name, text)
        except (OSError, ValueError):
            return False
        if same is not None and has_text:
            return True
        return any(has and observer in entry.seen_by for entry, has in waits)

    def _confirm(
        self,
        project: str | None,
        pending: Entry,
        known: _Known,
        allowed: bool,
        *,
        by_files: bool = False,
        told: dict[str, bool | None] | None = None,
        as_marked: list[str] | None = None,
        require_local_evidence: bool = False,
    ) -> tuple[Entry, OSError | None]:
        """Have a pending entry take effect where it is, seen by the commissions of ``known`` as well.

        Nothing is added to what it says. Returns the entry, and what
        kept its line out of the index if anything did. One that says
        nothing (emptied in the console) has nothing that could take
        effect: it is removed, as it is when there is nothing of it to
        put into another entry (``_fold``).

        ``as_marked`` is for tidying, as for ``_file_entry``: the entry
        takes effect only while all its file says is what it holds, read
        in the same read that writes it; once written it holds the mark
        of what was written.
        """
        paths = self._paths()
        path = paths.memory_dir(project) / f"{pending.id}.md"
        seen = _Known(confidence=pending.confidence or INFERRED, observer=known.observer, seen_before=known.seen_before)
        # Whether it said nothing, as it was read to be written.
        empty: list[bool] = []
        # What was written when it took effect.
        took: list[_Document] = []

        base = as_marked[0] if as_marked is not None else None

        def change(text: str) -> str:
            took[:] = []
            # What a look tells is of this attempt (as in ``_file_entry``).
            at_write.clear()
            if base is not None and _text_mark(text) != base:
                # Saved since tidying wrote it: not what it confirmed.
                return text
            document = _parse_document(text)
            # Only as the host made it: one the user took over is theirs.
            # And as it was found: by its title. Given another since, it
            # is about something else, and goes on waiting.
            if _status_of(document) != ENTRY_PENDING or _normal(document.get("name") or path.stem) != _normal(
                pending.title
            ):
                return text
            if require_local_evidence:
                local_ev = [
                    ev_path
                    for ev_path in known.evidence
                    if ev_path not in known.outside and ev_path not in known.untold
                ]
                checked = _space_facade._stood(local_ev) if local_ev else {}
                at_write.update(checked)
                if not any(checked.get(ev_path) is True for ev_path in local_ev):
                    raise _Rewritten(
                        "tainted local evidence disappeared before activation",
                        told=at_write,
                        of=pending.id,
                    )
            empty[:] = [not _normal(document.body)]
            if empty[0]:
                return text
            changed = _keep_known(document, seen, allowed, told=at_write)
            if by_files and _speaks_no_more(known, at_write):
                # The note is in effect by its files and nothing else, and
                # one that spoke for it is gone, or not told of, as this
                # entry is asked about: nothing is written, and the note
                # is judged anew (as in ``_fold``).
                raise _Rewritten(
                    "a file the note was judged with does not speak for it by now", told=at_write, of=pending.id
                )
            if not changed:
                return text
            took[:] = [document]
            return _render_document(document)

        # What was told of the files it rests on, as it was read to be
        # written: for whoever writes what the note brings to another entry.
        at_write: dict[str, bool | None] = {}
        self._edit_text(path, change)
        if as_marked is not None and took:
            as_marked[0] = _text_mark(_render_document(took[0]))
        if told is not None:
            told.update(at_write)
        if empty and empty[0]:
            # Removed, if it still says nothing as it is read for that.
            read = self._pending_as_read(path, project)
            if read is not None and not _normal(read[1].body):
                self._discard_as_read(path, read[0])
            return pending, None
        entry = self._entry_from(path, project, with_content=True)
        if entry is None and took:
            # Written, and not to be read back just now. Held by another
            # program, it took effect all the same, and is listed as what
            # was written: nothing else would give it its line. Removed
            # since (the user, in a file manager), it gets none: the line
            # would point at nothing, and no look would take it out.
            # Gone only when the file system says there is no such
            # file, on a drive that is there: a volume that is away for
            # a moment says nothing of the file. Nor is there a line for
            # what stands in its place and is no file.
            if _may_be_a_file(path):
                entry = self._entry_of(took[0], path.stem, project, self._clock(), with_content=True)
        if entry is None or entry.status != ENTRY_ACTIVE:
            return entry or pending, None
        self._drop_stale_index_line_locked(project, entry.id)
        target = f"{paths.MEMORY_DIR}/{entry.id}.md"
        try:
            self._index_add(paths.index(project), _index_line(entry.title, target, entry.description), target)
        except OSError as exc:
            return entry, exc
        return entry, None

    def _fold(
        self,
        project: str | None,
        pending: Entry,
        into: Entry,
        known: _Known,
        allowed: bool,
        *,
        may_add: bool = True,
        by_text: str | None = None,
        by_files: bool = False,
        told: dict[str, bool | None] | None = None,
        require_local_evidence: bool = False,
    ) -> tuple[Entry, bool, OSError | None]:
        """Put what a pending entry says into an entry that is not pending, and remove its file.

        For one that is called like that entry, or holds a text of it:
        one title is one entry. Each text the pending one was given is
        added as it was filed, with everyone who has seen it. Returns the
        entry, whether anything was added to it, and what kept its line
        out of the index if anything did.

        ``may_add`` is as for ``_file_entry``: False when nothing may be
        added. Raises ``_NoPlace`` then, and the pending entry stays. So
        it does when the user saved it while its texts were added (in an
        editor, which no lock of the space holds off): what was read of
        it is in the other entry, and what they saved is still pending.
        And one that holds a text longer than a text may be (written so
        in an editor) is not put into the other entry at all: cut to
        fit, the end of it would be lost with the file. Nor is one the
        user gave another title since it was found to be the same note;
        nor one that was found by its text (``by_text``) and no longer
        says it: what it says now is not what the note confirmed. For
        one found by its text, raises ``_Rewritten`` then: the note was
        judged with what that entry rested on, and is judged anew
        (``_take_note``).
        """
        path = self._paths().memory_dir(project) / f"{pending.id}.md"
        read = self._pending_as_read(path, project)
        if read is None or _normal(read[2].title) != _normal(pending.title):
            # Gone, taken over, or given another title since it was found
            # to be the same note: it is about something else now, and
            # waits under that title.
            if by_text is not None:
                raise _Rewritten("the pending entry is not what it was found as")
            return into, False, None
        before, said, as_read = read
        if by_text is not None and (
            not _said_already(said, by_text)
            or (as_read.evidence, as_read.evidence_outside) != (pending.evidence, pending.evidence_outside)
        ):
            # Rewritten since, or resting on other files than the note
            # was judged with: it waits, as what it says now.
            raise _Rewritten("the pending entry says something else by now")
        pending = as_read
        # What it says of itself goes along: how it is known, and of the
        # files it rested on the ones that are still there.
        rested, untold = _space_facade._recorded(pending.evidence, pending.evidence_outside, allowed)
        answers: dict[str, bool | None] = {
            path: (None if path in untold else True) if path in rested else False for path in pending.evidence
        }
        if by_files and _speaks_no_more(known, answers):
            # In effect by its files and nothing else (``by_files``), and
            # asked about once more, a file that spoke for the note is
            # gone, or nothing is told of it: of two answers the later
            # one counts, and the note is judged anew, without it.
            raise _Rewritten(
                "a file the note was judged with does not speak for it by now", told=answers, of=pending.id
            )
        if require_local_evidence:
            local_ev = [
                ev_path
                for ev_path in known.evidence
                if ev_path not in known.outside and ev_path not in known.untold
            ]
            checked = _space_facade._stood(local_ev) if local_ev else {}
            answers.update(checked)
            if not any(checked.get(ev_path) is True for ev_path in local_ev):
                raise _Rewritten(
                    "tainted local evidence disappeared before activation",
                    told=answers,
                    of=pending.id,
                )
        if told is not None:
            # For whoever writes what the note brings along after this,
            # and tells what became of the note.
            told.update(answers)
        carried = _Known(
            confidence=pending.confidence or INFERRED,
            evidence=tuple(rested),
            untold=tuple(untold),
            outside=pending.evidence_outside,
            observer=known.observer,
            seen_before=tuple(dict.fromkeys((*pending.seen_by, *known.seen_before))),
            sources_before=pending.sources[:-1],
            noted=pending.noted,
        )
        target: Entry = into
        added = False
        unlisted: OSError | None = None
        parts = self._whole_texts(said)
        if parts is None:
            logger.warning("a pending entry holds a text longer than a text may be; it is not put into another entry")
            return into, False, None
        for part in parts:
            # What the write of this part told of the files. An entry that
            # had expired comes back by this write, by the note: what its
            # files are told as it is written is the last word on them, and
            # the note is judged anew where one of them spoke for it and
            # does not by now.
            looked: dict[str, bool | None] = {}
            try:
                target, how = self._file_entry(
                    project,
                    title=into.title,
                    content=part,
                    kind=pending.type,
                    source=pending.sources[-1] if pending.sources else None,
                    into=target,
                    known=carried,
                    may_add=may_add,
                    allowed=allowed,
                    by_files=by_files,
                    told=looked,
                    judged_with=known,
                    require_local_evidence=require_local_evidence,
                )
            except _LineNotAdded as exc:
                # In its file all the same; the rest is still filed.
                target, how, unlisted = exc.entry, exc.how, exc
            added = added or how == _ADDED
            if told is not None:
                told.update(looked)
            # The entry is in effect by now and its files are not asked
            # about again: the next part does not bring back one this
            # write found gone, and one of which nothing was told stays
            # on record and speaks for nothing.
            carried = replace(
                carried,
                evidence=tuple(path for path in carried.evidence if looked.get(path) is not False),
                outside=tuple(path for path in carried.outside if looked.get(path) is not False),
                untold=tuple(
                    path
                    for path in carried.evidence
                    if looked.get(path) is not False and (path in carried.untold or (path in looked and looked[path] is None))
                ),
            )
        self._discard_as_read(path, before)
        return target, added, unlisted

    def _take_note(
        self,
        project: str | None,
        note: _Note,
        *,
        may_use_place: bool = True,
        allowed: bool = False,
        resolved_supersedes: list[tuple[str, str | None, str | None]] | None = None,
    ) -> _Taken:
        """Judge a note and keep it; see ``_judged``, which does it.

        Judged once more when a pending entry that had its text, and was
        to take effect by it or to go into another entry with it, says
        something else by the time it is written (the user, saving it
        from an editor at that very moment): what stands there now is
        not what the note confirmed, and what that entry rested on does
        not speak for the note. The second time nothing has that text,
        and the note is judged by itself. Raises ``SpaceError`` when
        that happens twice running.
        """
        try:
            return self._judged(
                project,
                note,
                may_use_place=may_use_place,
                allowed=allowed,
                resolved_supersedes=resolved_supersedes,
            )
        except _Rewritten as exc:
            since = exc
        # With what the last look told (``since``): it holds for every
        # file that is not asked about again as the note is judged.
        try:
            return self._judged(
                project,
                note,
                may_use_place=may_use_place,
                allowed=allowed,
                since=since,
                resolved_supersedes=resolved_supersedes,
            )
        except _Rewritten as exc:
            raise SpaceError("an entry kept changing while the note was judged") from exc

    def _judged(
        self,
        project: str | None,
        note: _Note,
        *,
        may_use_place: bool = True,
        allowed: bool = False,
        since: _Rewritten | None = None,
        resolved_supersedes: list[tuple[str, str | None, str | None]] | None = None,
    ) -> _Taken:
        """Judge a note and keep it: as an entry in effect when it takes effect, as a pending one when it does not.

        No model is asked. A note takes effect when it was verified; when
        it was observed and a file it names exists; or when as many
        commissions as ``SPACE_SEEN_TO_TAKE_EFFECT`` have filed it, each
        counted once with the task agents it started. It is the same note
        as one on file when the texts are the same or the titles are (see
        ``_same_note``). One the user removed is not kept again: raises
        ``NoteRemoved``. One that says nothing is not kept either.

        A note that does not take effect is kept in a pending entry, a
        file that says so and has no line in any index: the pending entry
        that has its text or its title, or a new one. What was said of
        the same text while it waited counts with what is said later.

        A note that takes effect and whose text waits in a pending entry
        has that entry take effect: the text is what was judged. The
        other pending entries that are the same note, by its title, take
        effect with it when the note was verified (that is how a task
        agent confirms a guess it came upon: it checks it and files it
        again under its title), or when a commission that files now had
        not seen them. Each takes effect where it is; one that is called
        like an entry that is not pending, or holds a text of one, goes
        into that entry (one title is one entry). A pending entry that
        is not taken along goes on waiting, and the note is an entry of
        its own.

        The outcome says whether the note used one of the places its
        commission has (``charged``). With ``may_use_place`` False a note
        that would use one is not kept: raises ``_NoPlace``, before
        anything of it is written. Where that is found out only as the
        note is written (its text was in an entry when it was looked at,
        and is gone from it by then), the pending entries it confirms have
        taken effect already: each of those stands by itself. ``allowed``
        is whether the user lets task agents read outside the working
        directories unasked.
        """
        from config.nekopower_settings import SPACE_EVIDENCE_MAX_PATHS, SPACE_SEEN_TO_TAKE_EFFECT

        paths = self._paths()
        self._revive(project)
        # As they are kept, so that what is compared is what is kept.
        title, content = self._kept_words(note.title, note.content)
        # Before it is judged: one that says nothing does not wait either.
        if not title or not _normal(content):
            raise SpaceError("an entry needs a title and a text")
        directory = paths.memory_dir(project)
        removed = self._removed_of(paths.notes_file(project))
        if _removed_note(removed, _digest(content), title):
            raise NoteRemoved("the user removed this note from the space, and it is not kept again")
        same, has_text, found = self._same_note(directory, project, title, content)
        if same is not None and same.status == ENTRY_EXPIRED and same.retired and has_text:
            raise SpaceError("this note was explicitly retired; restore it from the console or file updated guidance")
        superseded_ids: set[str] = set()
        if resolved_supersedes is not None:
            resolved_supersedes.clear()
        if note.supersedes_lookups:
            layer_records = self._entries_with_raw(directory, project)
            layer_entries = [entry for entry, _doc, _raw in layer_records]
            by_id = {entry.id: (doc, raw) for entry, doc, raw in layer_records}
            for raw_target in note.supersedes_lookups:
                matched = self._match_supersede_target(layer_entries, raw_target)
                if matched is None:
                    if resolved_supersedes is not None:
                        resolved_supersedes.append((raw_target, None, None))
                    continue
                if matched.id in superseded_ids:
                    # Duplicate lookup resolving to an already-selected target ID.
                    continue
                doc_cand, raw_cand = by_id[matched.id]
                if _listed(doc_cand, "texts"):
                    superseded_ids.add(matched.id)
                    if resolved_supersedes is not None:
                        resolved_supersedes.append((raw_target, matched.id, _text_mark(raw_cand)))
                elif resolved_supersedes is not None:
                    resolved_supersedes.append((raw_target, None, None))
            if same is not None and same.id in superseded_ids:
                # A verified correction superseding an entry (even if the old entry
                # already contained this text alongside stale guidance) must file a
                # clean replacement entry instead of appending onto the entry being
                # superseded.
                same = None
            if superseded_ids:
                # Do not fold or activate unrelated same-title pending guesses when
                # filing a verified replacement for resolved supersede targets.
                found = []
        # A pending entry is the same note by its text or by its title, and
        # has the other of the two of its own: a text filed under another
        # title, a title another text was filed under. One the user
        # removed by that is not kept either. It takes effect with no
        # note, and waits no longer.
        waits: list[tuple[Entry, bool]] = []
        for pending, has in found:
            said = self._read_text(directory / f"{pending.id}.md") if any(removed) else None
            if said is not None and _removed_there(removed, said, pending.title):
                self._discard(directory / f"{pending.id}.md")
            else:
                waits.append((pending, has))
        own = next((pending for pending, has in waits if has), None)
        # Where a note that does not take effect goes: the pending entry
        # that has its text, else the one of its title. Externally tainted
        # notes never append into a different-body pending entry so clean
        # verification of that entry cannot accidentally activate tainted text.
        lead = own if note.force_pending else (own or next((p for p, _h in waits if not p.tainted), None))
        observer = None if note.force_pending else note.known.observer
        source = None if note.force_pending else note.source
        # How many commissions have seen it, this one counted. An entry
        # nobody is named for (one the user wrote, or filed from the
        # console) counts as seen once, by whoever put it there. A note
        # that is brought along with its commission arrives with all who
        # had seen it where it waited.
        arriving = [item for item in dict.fromkeys((*note.known.seen_before, observer)) if item]
        if same is not None:
            counted_there = same.seen_by or same.sources
            seen = same.seen + sum(1 for item in arriving if item not in counted_there)
        else:
            observers = {seen_by for pending, _has in waits for seen_by in pending.seen_by}
            seen = len(observers) if note.force_pending else max(len(observers | set(arriving)), 1)
        # What was said of the same text while it waited counts with what
        # is said now. Of the files it rested on then, not the ones that
        # are gone: one that was removed since no longer speaks for it.
        # One of which nothing is told just now stays on record, and does
        # not speak for it this time.
        on_record, untold = _space_facade._recorded(own.evidence, own.evidence_outside, allowed) if own is not None else ([], [])
        # Asked about just now, after the note's own files were: a file
        # that is found gone here is gone, though the note found it.
        gone = {path for path in (own.evidence if own is not None else ()) if path not in on_record}
        # Judged anew (``since``): what the look told that had it judged
        # anew holds for the files that were not asked about again just
        # now. One that was found gone then does not count, and one of
        # which nothing was told speaks for nothing.
        earlier = {
            path: stands
            for path, stands in (since.told.items() if since is not None else ())
            if own is None or path not in own.evidence
        }
        earlier_gone = {path for path, stands in earlier.items() if stands is False}
        evidence = _joined(
            on_record,
            [path for path in note.known.evidence if path not in gone and path not in earlier_gone],
            SPACE_EVIDENCE_MAX_PATHS,
        )
        apart = {*(own.evidence_outside if own is not None else ()), *note.known.outside}
        # And one that is found there here is there, though nothing was
        # told of it when the note asked.
        there_now = {
            *(path for path in on_record if path not in untold),
            *(path for path, stands in earlier.items() if stands is True),
        }
        untold_now = {
            *untold,
            *(path for path in note.known.untold if path not in there_now),
            *(path for path, stands in earlier.items() if stands is None),
        }
        known = _Known(
            confidence=_stronger(note.known.confidence, own.confidence if own is not None else ""),
            evidence=tuple(evidence),
            outside=tuple(path for path in evidence if path in apart),
            untold=tuple(path for path in evidence if path in untold_now),
            gone=tuple(path for path in gone if path not in evidence),
            observer=observer,
            seen_before=note.known.seen_before,
            sources_before=note.known.sources_before,
            # What its own pending entry noted stays in that entry's file,
            # and goes along where that goes into another (``_fold``).
            noted=tuple(_not_among(note.known.noted, evidence)),
            call_evidence=note.known.call_evidence,
            call_verified_at=note.known.call_verified_at,
            call_verified_ts=note.known.call_verified_ts,
        )
        # A place of the commission is used by what it puts on file: a note
        # that begins to wait, or one that becomes an entry. Not by what is
        # on file already, and not a second time by a note of its own that
        # waited and is filed again.
        paid = own is not None and bool(observer) and observer in own.seen_by
        there = same is not None and has_text
        # A text that an entry in effect has is in effect: there is nothing
        # to judge. What is known of it is added to the entry.
        settled = same is not None and has_text and same.status == ENTRY_ACTIVE
        has_file_vouch = (
            note.files_vouch
            and known.confidence == OBSERVED
            and any(path not in known.untold for path in known.evidence)
        )
        # Decision 2A: call-audit evidence vouches for non-tainted project/topic
        # observations when no file evidence exists, unless blocked by a retired
        # tombstone (Supplement 3: requires file evidence, verified, or 2 sightings)
        # or notes.json cannot be read (fail-closed for pure call-audit).
        # Never downgrade an already-active permanent (non-call-audit) entry.
        already_permanent_same = (
            same is not None
            and same.status == ENTRY_ACTIVE
            and same.evidence_kind != EVIDENCE_KIND_CALL_AUDIT
        )
        tomb_titles, tomb_marks, tombstones_readable = self._retired_tombstones_of(paths.notes_file(project))
        hit_retired_tombstone = _removed_note((tomb_titles, tomb_marks), _digest(content), title) or (
            bool(known.call_evidence) and self._has_retired_title(directory, title)
        )
        call_vouched = bool(
            note.files_vouch
            and project is not None
            and not note.external_tainted
            and not note.force_pending
            and known.confidence == OBSERVED
            and not has_file_vouch
            and not already_permanent_same
            and known.call_evidence
            and tombstones_readable
            and not hit_retired_tombstone
        )
        # In effect by what it says of itself, whoever files it.
        vouched = known.confidence == VERIFIED or has_file_vouch or call_vouched

        # Whether it is in effect by its files and nothing else. Asked
        # about once more as it is written, they are all it stands on
        # then: one that is gone or not told of has it judged anew. A
        # note that was checked by hand, or seen by enough commissions,
        # is written whatever became of the files — unless externally
        # tainted, which always requires live verified local evidence.
        force_pending = note.force_pending
        if note.external_tainted and not force_pending:
            if project is None:
                force_pending = True
            else:
                local_candidates = [
                    path for path in known.evidence if path not in known.outside and path not in known.untold
                ]
                live_local = _space_facade._stood(local_candidates) if local_candidates else {}
                live_gone = {path for path, stands in live_local.items() if stands is False}
                live_untold = {path for path, stands in live_local.items() if stands is None}
                if live_gone:
                    gone = gone | live_gone
                if live_untold:
                    untold_now = untold_now | live_untold
                if live_gone or live_untold:
                    remaining_ev = tuple(path for path in known.evidence if path not in live_gone)
                    known = replace(
                        known,
                        evidence=remaining_ev,
                        outside=tuple(path for path in remaining_ev if path in apart),
                        untold=tuple(path for path in remaining_ev if path in untold_now),
                        gone=tuple(dict.fromkeys((*known.gone, *(p for p in live_gone if p not in remaining_ev)))),
                    )
                if not any(live_local.get(path) is True for path in local_candidates):
                    force_pending = True
                    lead = own
                    source = None
                    known = replace(known, confidence=INFERRED, observer=None)
                    if same is None:
                        observers = {seen_by for pending, _has in waits for seen_by in pending.seen_by}
                        seen = len(observers)
        by_files = (
            not settled and known.confidence != VERIFIED and seen < SPACE_SEEN_TO_TAKE_EFFECT and not call_vouched
        ) or (note.external_tainted and not force_pending)
        # Clear retired tombstone only after replacement proof is actually saved on disk.
        should_clear_tombstone = bool(
            hit_retired_tombstone
            and not force_pending
            and (known.confidence == VERIFIED or has_file_vouch or seen >= SPACE_SEEN_TO_TAKE_EFFECT)
        )
        # Independent multi-witness activation/revival supersedes prior single-call
        # downgrade markers so an entry corroborated by >= SPACE_SEEN_TO_TAKE_EFFECT
        # independent commissions is permanent even if call_evidence is also present.
        if not force_pending and seen >= SPACE_SEEN_TO_TAKE_EFFECT:
            known = replace(
                known,
                clear_call_audit=True,
                call_vouched=False,
                call_evidence="",
                call_verified_at="",
                call_verified_ts=None,
            )
        elif not force_pending and call_vouched:
            known = replace(known, call_vouched=True)
        elif already_permanent_same:
            known = replace(
                known,
                call_vouched=False,
                call_evidence="",
                call_verified_at="",
                call_verified_ts=None,
            )

        def spoke(later: dict[str, bool | None]) -> tuple[str, ...]:
            # Of the files the note named, the ones that spoke for it in
            # the end: there by the last answer about each. That is what
            # a look after the note was judged told (``later``), where
            # there was one: it may have found a file that was gone, or
            # not told of, as the note was judged (such a one is on
            # record: it stays where a pending entry takes effect, and
            # goes along where one goes into another entry); or found
            # one gone, or been told nothing of it. Else what was told
            # as the note was judged: found then, and told of.
            return tuple(
                path
                for path in note.known.evidence
                if (later[path] is True if path in later else path in known.evidence and path not in known.untold)
            )

        def found_gone(later: dict[str, bool | None]) -> tuple[str, ...]:
            # All that was found gone: as the note was judged, before
            # that when it is judged anew, and after, as it was written.
            # Not one of which the last look told otherwise: found
            # again, or not told of (that one stays on record, and is
            # not said to be missing).
            return tuple(
                path
                for path in dict.fromkeys(
                    (*gone, *earlier_gone, *(path for path, stands in later.items() if stands is False))
                )
                if path not in later or later[path] is False
            )

        def taken_along(pending: Entry) -> bool:
            # Tainted pending notes are never promoted by title alone; only exact
            # clean text corroboration (``own``) or explicit user confirmation activates them.
            if pending.tainted:
                return False
            # Checked by hand under its title, or seen by a commission that had not seen it.
            return known.confidence == VERIFIED or any(item not in pending.seen_by for item in arriving)

        if force_pending or not (settled or vouched or seen >= SPACE_SEEN_TO_TAKE_EFFECT):
            if own is None and not may_use_place:
                raise _NoPlace("the commission has no place left for a note that would wait")
            # Raises OSError when the file it would wait in cannot be
            # written: there is nowhere for it to wait then, and it is
            # told so.
            entry, how = self._file_entry(
                project,
                title=title,
                content=content,
                kind=note.kind,
                description=note.description,
                source=source,
                into=lead,
                # Judged anew over a file that was found gone as this very
                # entry was asked about: it goes from its record.
                known=(
                    replace(known, gone=tuple(dict.fromkeys((*known.gone, *earlier_gone))))
                    if lead is not None and since is not None and lead.id == since.of
                    else known
                ),
                may_add=may_use_place or paid,
                pending=True,
                dated=note.waited,
                allowed=allowed,
                tainted=force_pending,
            )
            # No more wait in a layer than may: the ones filed longest ago
            # go, never the one just filed. One that was brought along was
            # filed some time ago, and goes like any other.
            self._crowd_out(directory, project, None if note.waited else entry.id)
            # A place is used by what was put on file, as it turned out
            # when it was written: a new pending entry, or a text added
            # to one, unless the commission used a place for that text
            # before. The user may have saved the file between the look
            # and the writing: a text that waited and was taken out is
            # added again, and one that was not there may be by then.
            return _Taken(
                entry,
                _HELD,
                confidence=known.confidence,
                charged=not paid and how in (_CREATED, _ADDED),
                gone=found_gone({}),
                spoke=spoke({}),
                tainted_held=force_pending,
            )
        charged = not paid and not there
        if charged and not may_use_place:
            raise _NoPlace("the commission has no place left for a note that would be kept")

        # In effect. Every step is one write that leaves the space as it
        # should be if the next one fails: what took effect is an entry,
        # with the commission that confirms it counted already, and what
        # did not is pending still.
        unlisted: OSError | None = None
        # What was told of the files a pending entry rested on after the
        # note was judged: as it went into another entry, or as it took
        # effect where it is.
        later: dict[str, bool | None] = {}
        # Whether its text went from a pending entry into one that is not.
        moved = False
        # Where the text of this note is, or goes, and what that was before.
        home: Entry | None
        was: Entry | None
        need_local_ev = note.external_tainted and not force_pending
        if own is not None and same is not None and (has_text or _normal(own.title) == _normal(same.title)):
            # Its text waits beside an entry that is not pending and has
            # that text or that title: the two are one entry from now on.
            was = same
            home, moved, unlisted = self._fold(
                project,
                own,
                same,
                known,
                allowed,
                may_add=may_use_place or paid,
                by_text=content,
                by_files=by_files,
                told=later,
                require_local_evidence=need_local_ev,
            )
            waits = [item for item in waits if item[0] is not own]
        elif own is not None or same is not None:
            # The pending entry that has the text, else the entry that is
            # the same note.
            was = home = own or same
        else:
            # The pending entry of its title when this note confirms it;
            # an entry of its own when it does not.
            was = home = lead if lead is not None and taken_along(lead) else None
        for pending, _has in waits:
            if pending is home or not taken_along(pending):
                # Not confirmed by this note: it goes on waiting.
                continue
            if home is not None and home.status != ENTRY_PENDING and _normal(pending.title) == _normal(home.title):
                # What it rested on is asked about as it goes: a file
                # found gone then is not what the note brings to the entry.
                home, _added, failed = self._fold(
                    project,
                    pending,
                    home,
                    known,
                    allowed,
                    by_files=by_files,
                    told=later,
                    require_local_evidence=need_local_ev,
                )
            else:
                _entry, failed = self._confirm(
                    project,
                    pending,
                    known,
                    allowed,
                    by_files=by_files,
                    told=later,
                    require_local_evidence=need_local_ev,
                )
            unlisted = failed or unlisted
        became = home is not None and home.status == ENTRY_PENDING
        brought = known
        if home is not own:
            # What was found gone was asked about for the pending entry
            # that has the text, and goes from its record. Another entry
            # the text goes into keeps what it rests on (whether that
            # expires is told by the look at it), and is not given what
            # was found gone since the note was judged.
            later_gone = {path for path, stands in later.items() if stands is False}
            brought = replace(
                known,
                gone=(),
                evidence=tuple(path for path in known.evidence if path not in later_gone),
                outside=tuple(path for path in known.outside if path not in later_gone),
                untold=tuple(path for path in known.untold if path not in later_gone),
            )
        try:
            entry, how = self._file_entry(
                project,
                title=title,
                content=content,
                kind=note.kind,
                description=note.description,
                source=note.source,
                into=home,
                known=brought,
                may_add=may_use_place or paid,
                allowed=allowed,
                # It takes effect by having this text: see ``_take_note``.
                must_say=own is not None and home is own,
                by_files=by_files,
                # Where it takes effect where it is, the files it rested
                # on are asked about once more as it is written.
                told=later,
                exclude_topic_ids=superseded_ids,
                require_local_evidence=need_local_ev,
            )
        except _LineNotAdded as exc:
            entry, how, unlisted = exc.entry, exc.how, exc
        if should_clear_tombstone:
            self._clear_retired_tombstone(paths.notes_file(project), title=title, marks=(_digest(content),))
        # As it turned out: a text that was in the entry when it was looked
        # at, and was taken out before this was written (the user, in an
        # editor), was added again. That is told as what it is and uses a
        # place like any other addition; with none left it is not written
        # (``may_add``), and what waits of it goes on waiting.
        if moved and how == _THERE:
            # Put into the entry just now, from where it waited.
            how = _ADDED
        charged = charged or (how != _THERE and not paid)
        if became:
            # It was a guess that waited, and is an entry from now on.
            how = _CREATED
        if unlisted is not None:
            raise _LineNotAdded(entry, how, charged=charged, gone=found_gone(later), spoke=spoke(later)) from unlisted
        return _Taken(
            entry,
            how,
            gone=found_gone(later),
            spoke=spoke(later),
            # Counted in the entry itself: one the user wrote keeps no count.
            counted=entry.seen > (was.seen if was is not None else 1),
            revived=was is not None and was.status == ENTRY_EXPIRED,
            charged=charged,
        )

    def _reserve_supersede(self, counted: str, cap: int) -> bool:
        """Reserve one supersede quota slot synchronously before awaiting disk expiry."""
        used = self._superseded_by.get(counted, 0) + self._superseding.get(counted, 0)
        if used >= cap:
            return False
        self._superseding[counted] = self._superseding.get(counted, 0) + 1
        return True

    def _settle_supersede(self, counted: str, used: bool) -> None:
        """Release a reserved supersede slot and record usage when an entry actually expired."""
        left = self._superseding.get(counted, 0) - 1
        if left > 0:
            self._superseding[counted] = left
        else:
            self._superseding.pop(counted, None)
        if not used:
            return
        self._superseded_by[counted] = self._superseded_by.pop(counted, 0) + 1
        over = len(self._superseded_by) - _space_facade._COUNTED_COMMISSIONS
        if over > 0:
            idle = [k for k in self._superseded_by if k != counted and k not in self._superseding]
            for k in idle[:over]:
                del self._superseded_by[k]

    async def submit(
        self,
        commission: Commission,
        lesson: dict[str, Any],
        *,
        external_tainted: bool = False,
        before_write: Callable[[], None] | None = None,
        check_tainted: Callable[[], bool] | None = None,
        call_evidence: tuple[str, str] | tuple[str, str, float] | None = None,
        default_topic: str | None = None,
    ) -> str | None:
        """Keep what a task agent filed with ``note_lesson``; the ``LessonSink`` of the manager.

        ``feedback`` never arrives here: it is a task preference. Whether
        the note takes effect is told from how the task agent says it
        knows it and from the files it names; see ``_take_note``. One that
        says nothing of how it is known is taken for inferred.

        When ``external_tainted`` is True (the commission read external web
        pages or untrusted cross-session content), global notes and project
        notes lacking verified local workspace file evidence are downgraded
        to pending, and direct superseding/forgetting is refused so untrusted
        content cannot rewrite active memory directly.
        """
        from config.nekopower_settings import (
            SPACE_CONSOLIDATE_REASON_MAX_TOKENS,
            SPACE_LESSONS_PER_COMMISSION,
            SPACE_SUPERSEDES_PER_COMMISSION,
        )
        from config.prompts import prompts_nekopower_space as texts
        from config.prompts.prompts_nekopower_space import SPACE_LESSONS_CAP_REACHED

        scope = str(lesson.get("scope") or "project").strip().lower()
        kind = str(lesson.get("category") or "")
        # How a project stands is the project's own, whatever scope came with it.
        everywhere = scope == "global" and _entry_type(kind) != "progress"
        if everywhere:
            project: str | None = None
        elif commission.project and not is_stray_scope(commission.project):
            project = commission.project
        else:
            raw_topic = lesson.get("topic")
            chosen_topic = (
                raw_topic.strip()
                if isinstance(raw_topic, str) and raw_topic.strip()
                else (default_topic or parse_stray_topic(commission.project) or DEFAULT_STRAY_TOPIC)
            )
            norm_topic = normalize_topic_slug(chosen_topic)
            project = DEFAULT_PROJECT if norm_topic == DEFAULT_STRAY_TOPIC else stray_scope(norm_topic)
        counted = commission.parent_id or commission.id

        live_tainted = [bool(external_tainted)]

        class _BecameTainted(Exception):
            pass

        def _refresh_tainted() -> bool:
            if not live_tainted[0] and check_tainted is not None and check_tainted():
                live_tainted[0] = True
            return live_tainted[0]

        def _guard_for_write(*, refuse_if_tainted: bool = False) -> None:
            if before_write is not None:
                before_write()
            if _refresh_tainted() and refuse_if_tainted:
                raise _BecameTainted()

        has_write_guard = before_write is not None or check_tainted is not None

        raw_supersedes = lesson.get("supersedes")
        if isinstance(raw_supersedes, list):
            supersedes_targets = [str(item).strip() for item in raw_supersedes if str(item).strip()]
        else:
            single_target = str(raw_supersedes or "").strip()
            supersedes_targets = [single_target] if single_target else []
        forget_only = bool(lesson.get("forget"))
        has_content = bool(str(lesson.get("content") or "").strip())
        expired_ids: list[str] = []
        pending_supersede_lookups: list[str] = []
        uncapped_supersede_lookups: list[str] = []
        reserved_supersedes = 0
        supersede_reason = ""
        if supersedes_targets or forget_only:
            if forget_only and has_content:
                await self._note_unkept(commission, lesson, "bad_forget")
                return "not kept: omit content when forget=true; use supersedes without forget to replace a note"
            requested_conf = _confidence(lesson.get("confidence")) or INFERRED
            if _refresh_tainted():
                await self._note_unkept(commission, lesson, "tainted_supersede")
                return "not kept: cannot supersede or forget existing notes after reading external untrusted content"
            if requested_conf != VERIFIED:
                await self._note_unkept(commission, lesson, "unverified_supersede")
                return "not kept: superseding or forgetting an existing note requires confidence='verified'"
            used_supersedes = self._superseded_by.get(counted, 0) + self._superseding.get(counted, 0)
            if used_supersedes >= SPACE_SUPERSEDES_PER_COMMISSION:
                await self._note_unkept(commission, lesson, "supersede_cap")
                return (
                    f"not kept: this commission has already superseded {SPACE_SUPERSEDES_PER_COMMISSION} "
                    "notes, which is the most one commission may expire"
                )
            lookups = list(dict.fromkeys(x for x in (supersedes_targets or [str(lesson.get("title") or "").strip()]) if x))
            supersede_reason = _space_facade._cut(
                _one_line(
                    "forgotten at user request"
                    if forget_only
                    else f"superseded by {lesson.get('title') or 'correction'}"
                ),
                SPACE_CONSOLIDATE_REASON_MAX_TOKENS,
            )
            if forget_only and not has_content:
                # Pure forget with no replacement note: resolve concrete unique target IDs
                # and file versions upfront so duplicate/cased title lookups never spill
                # onto another entry or retire a concurrently recreated note.
                def _resolve_forget_targets() -> tuple[list[tuple[str, str, str]], list[str]]:
                    directory = self._paths().memory_dir(project)
                    layer_records = self._entries_with_raw(directory, project)
                    layer_entries = [entry for entry, _doc, _raw in layer_records]
                    by_id = {entry.id: (doc, raw) for entry, doc, raw in layer_records}
                    seen_ids: set[str] = set()
                    resolved_targets: list[tuple[str, str, str]] = []
                    missing_targets: list[str] = []
                    for raw_target in lookups:
                        matched = self._match_supersede_target(layer_entries, raw_target)
                        if matched is None:
                            missing_targets.append(raw_target)
                            continue
                        if matched.id in seen_ids:
                            continue
                        doc_cand, raw_cand = by_id[matched.id]
                        if _listed(doc_cand, "texts"):
                            seen_ids.add(matched.id)
                            resolved_targets.append((raw_target, matched.id, _text_mark(raw_cand)))
                        else:
                            missing_targets.append(raw_target)
                    return resolved_targets, missing_targets

                resolved_forget, missing_forgets = await self._read(_resolve_forget_targets)
                index_pending: list[str] = []
                capped_forgets: list[str] = []
                failed_forgets: list[str] = []
                for idx_f, (raw_target, target_id, expected_mark) in enumerate(resolved_forget):
                    if not self._reserve_supersede(counted, SPACE_SUPERSEDES_PER_COMMISSION):
                        capped_forgets.extend(item[0] for item in resolved_forget[idx_f:])
                        break
                    expired_id: str | None = None
                    did_expire: list[bool] = []
                    did_unindex: list[bool] = []
                    failed_io = False
                    forget_became_tainted = False
                    try:
                        expired_id = await self._expire_for_correction(
                            project,
                            target_id,
                            reason=supersede_reason,
                            exact_id_only=True,
                            expected_mark=expected_mark,
                            committed=did_expire,
                            index_removed=did_unindex,
                            before_write=(
                                (lambda: _guard_for_write(refuse_if_tainted=True)) if has_write_guard else None
                            ),
                        )
                    except _BeforeWriteError as exc:
                        if isinstance(exc.inner, _BecameTainted):
                            forget_became_tainted = True
                        else:
                            raise exc.inner from exc
                    except OSError:
                        failed_io = True
                        failed_forgets.append(raw_target)
                        logger.warning("forgotten entry %s could not be expired", target_id, exc_info=True)
                    finally:
                        self._settle_supersede(counted, bool(did_expire) or expired_id is not None)
                    if forget_became_tainted:
                        if not expired_ids:
                            await self._note_unkept(commission, lesson, "tainted_supersede")
                            taint_msg = (
                                "not kept: cannot supersede or forget existing notes "
                                "after reading external untrusted content"
                            )
                            if missing_forgets or failed_forgets:
                                prior_parts: list[str] = []
                                if missing_forgets:
                                    prior_parts.append(f"not found or not host-managed: {', '.join(missing_forgets)}")
                                if failed_forgets:
                                    prior_parts.append(f"could not expire: {', '.join(failed_forgets)}")
                                return f"{taint_msg} ({'; '.join(prior_parts)})"
                            return taint_msg
                        failed_forgets.extend(item[0] for item in resolved_forget[idx_f:])
                        break
                    if expired_id is not None:
                        expired_ids.append(expired_id)
                        if did_unindex and not did_unindex[0]:
                            index_pending.append(expired_id)
                    elif not failed_io:
                        failed_forgets.append(raw_target)
                if not expired_ids:
                    if capped_forgets and not missing_forgets and not failed_forgets:
                        await self._note_unkept(commission, lesson, "supersede_cap")
                        return (
                            f"not kept: this commission has already superseded {SPACE_SUPERSEDES_PER_COMMISSION} "
                            "notes, which is the most one commission may expire"
                        )
                    if capped_forgets:
                        await self._note_unkept(commission, lesson, "supersede_cap")
                        details_parts: list[str] = []
                        if missing_forgets:
                            details_parts.append(f"not found or not host-managed: {', '.join(missing_forgets)}")
                        if failed_forgets:
                            details_parts.append(f"could not expire: {', '.join(failed_forgets)}")
                        details_parts.append(f"skipped due to supersede cap: {', '.join(capped_forgets)}")
                        return f"not kept: no notes were forgotten ({'; '.join(details_parts)})"
                    await self._note_unkept(commission, lesson, "not_found")
                    if failed_forgets and missing_forgets:
                        return (
                            "not kept: no notes were forgotten "
                            f"(not found or not host-managed: {', '.join(missing_forgets)}; "
                            f"could not expire: {', '.join(failed_forgets)})"
                        )
                    if failed_forgets:
                        return f"not kept: could not expire {', '.join(failed_forgets)} (changed concurrently or unreadable)"
                    return f"not kept: no active host-made note matching {(missing_forgets[0] if missing_forgets else (lookups[0] if lookups else ''))!r} was found to forget"
                topic_label = parse_stray_topic(project)
                where = (
                    "the space of every project"
                    if project is None
                    else (f"topic {topic_label}" if topic_label is not None else f"project {project}")
                )
                names = ", ".join(f"{eid}.md" for eid in expired_ids)
                if index_pending:
                    reply = (
                        f"expired {names} in {where} (file marked expired and kept for audit; "
                        "index removal failed and will be cleaned up on next maintenance)"
                    )
                else:
                    reply = f"expired {names} in {where} (removed from index; file kept for audit)"
                extra_parts: list[str] = []
                if missing_forgets:
                    extra_parts.append(f" Not found or not host-managed (not expired): {', '.join(missing_forgets)}.")
                if failed_forgets:
                    extra_parts.append(f" Could not expire: {', '.join(failed_forgets)} (retry or check from console).")
                if capped_forgets:
                    extra_parts.append(f" Skipped due to per-commission supersede cap: {', '.join(capped_forgets)}.")
                return reply + "".join(extra_parts)
            # Replacement note with supersedes: reserve supersede quota upfront
            # BEFORE saving the replacement so concurrent subagents cannot both
            # save contradictory replacements for the last remaining quota slot.
            for _ in lookups:
                if not self._reserve_supersede(counted, SPACE_SUPERSEDES_PER_COMMISSION):
                    break
                reserved_supersedes += 1
            if lookups and reserved_supersedes == 0:
                await self._note_unkept(commission, lesson, "supersede_cap")
                return (
                    f"not kept: this commission has already superseded {SPACE_SUPERSEDES_PER_COMMISSION} "
                    "notes, which is the most one commission may expire"
                )
            pending_supersede_lookups = lookups[:reserved_supersedes]
            uncapped_supersede_lookups = lookups[reserved_supersedes:]

        def release_unused_supersedes() -> None:
            nonlocal reserved_supersedes
            while reserved_supersedes > 0:
                reserved_supersedes -= 1
                self._settle_supersede(counted, False)
        # What a task agent files goes into an index as it is, and the newest
        # lines of an index are what later task agents are shown. One
        # commission adds so many and no more, so that one that was led
        # astray cannot fill that window with lines of its own. Counted for
        # the commission she gave: a task agent it started adds to its
        # count, not to one of its own.
        # With the ones on their way: two of its task agents can file at
        # one moment.
        added = self._added_by.get(counted, 0) + self._adding.get(counted, 0)
        # Whether a place is held for this note while it is judged.
        reserved = True

        async def turned_down() -> str:
            # Still at work, as it shows: it is not the one to be forgotten
            # next. One that has added none is not counted (the most a
            # commission may add can be set to none at all).
            if counted in self._added_by:
                self._added_by[counted] = self._added_by.pop(counted)
            await self._note_unkept(commission, lesson, "cap")
            return SPACE_LESSONS_CAP_REACHED.format(count=SPACE_LESSONS_PER_COMMISSION)

        if added >= SPACE_LESSONS_PER_COMMISSION:
            # No place is left. A note that uses none still gets through:
            # one of its own that waits to take effect, filed again with
            # more that speaks for it, as it was told it could (that used
            # its place when it began to wait); or one whose text is in an
            # entry already. It is judged without a place.
            try:
                waits = await self._read(self._uses_no_place, project, counted, lesson.get("title"), lesson.get("content"))
            except BaseException:
                release_unused_supersedes()
                raise
            # As it is by now: a place may have come free meanwhile.
            added = self._added_by.get(counted, 0) + self._adding.get(counted, 0)
            if added >= SPACE_LESSONS_PER_COMMISSION:
                if not waits:
                    release_unused_supersedes()
                    return await turned_down()
                reserved = False
        if reserved:
            # A place is taken before the files are written, and settled
            # when it is known what became of the note.
            self._adding[counted] = self._adding.get(counted, 0) + 1

        def settle(was_added: bool) -> None:
            if not reserved:
                # None was taken, and none is used: see ``_take_note``.
                return
            left = self._adding.get(counted, 0) - 1
            if left > 0:
                self._adding[counted] = left
            else:
                self._adding.pop(counted, None)
            if not was_added:
                # Nothing is counted for it: a commission that added none
                # takes the place of no commission that has added some.
                return
            # Counted, and put last: of more commissions than are counted
            # the ones that have not filed for longest are forgotten, not
            # one that began early and is still at work. Notes that are
            # still on their way are not among what is counted here, so
            # none of them has a commission forgotten before it has added
            # anything; and a commission with a note on its way is not
            # forgotten while that note waits, nor is this one. There are
            # a few more than are counted for as long as that lasts.
            self._added_by[counted] = self._added_by.pop(counted, 0) + 1
            over = len(self._added_by) - _space_facade._COUNTED_COMMISSIONS
            if over > 0:
                idle = [key for key in self._added_by if key != counted and key not in self._adding]
                for key in idle[:over]:
                    del self._added_by[key]

        # Whether the note used a place, once the files were written or looked at.
        charged: list[bool] = []
        # The files it named that count as evidence, and the ones that do not with why.
        counted_files: list[str] = []
        other_files: list[tuple[str, str]] = []

        # What was found of the files it names, before the write took its turn.
        looked: list[tuple[bool, tuple[list[str], list[tuple[str, str]], list[str]]]] = []
        tainted_downgrade: list[bool] = []
        resolved_supersedes: list[tuple[str, str | None, str | None]] = []

        def work(allowed: bool) -> _Taken:
            tainted_downgrade[:] = []
            resolved_supersedes[:] = []
            evidence, others, apart, untold = self._at_its_turn(*looked[0], allowed)
            # The files it goes into the judgment with: found, or not told of.
            named_files = list(evidence)
            counted_files[:] = [path for path in evidence if path not in untold]
            other_files[:] = others
            requested_conf = _confidence(lesson.get("confidence")) or INFERRED
            local_evidence = [path for path in counted_files if path not in apart]
            effective_conf = requested_conf
            files_vouch = True
            force_pending = False
            # Re-check live taint right after ``_at_its_turn()`` file I/O so parent
            # taint arriving while the worker thread ran is enforced before writing.
            is_tainted = _refresh_tainted()
            if is_tainted and pending_supersede_lookups:
                raise _BeforeWriteError(_BecameTainted())
            if is_tainted:
                if project is None:
                    # Global index must never be written directly or activated
                    # by commissions that ingested external untrusted content.
                    effective_conf = INFERRED
                    files_vouch = False
                    force_pending = True
                    tainted_downgrade.append(True)
                elif not local_evidence:
                    # Uncorroborated project-level claims under taint are held
                    # as pending with zero sighting credit until a clean run or
                    # the user confirms them.
                    effective_conf = INFERRED
                    files_vouch = False
                    force_pending = True
                    tainted_downgrade.append(True)
            verified_call_tag = ""
            verified_call_day = ""
            verified_call_ts: float | None = None
            if (
                not is_tainted
                and project is not None
                and effective_conf == OBSERVED
                and not counted_files
                and call_evidence is not None
                and is_eligible_call_audit(call_evidence[0], call_evidence[1], "completed")
            ):
                from config.nekopower_settings import SPACE_CALL_AUDIT_TTL_SECONDS

                now_ts = self._clock()
                call_ts = (
                    float(call_evidence[2])
                    if len(call_evidence) >= 3 and call_evidence[2] is not None
                    else now_ts
                )
                if now_ts - call_ts <= SPACE_CALL_AUDIT_TTL_SECONDS:
                    verified_call_day = _date(call_ts)
                    verified_call_ts = call_ts
                    verified_call_tag = format_call_evidence(call_evidence[0], call_evidence[1], verified_call_day)
            note = _Note(
                title=str(lesson.get("title") or ""),
                content=str(lesson.get("content") or ""),
                kind=kind,
                source=commission.id,
                known=_Known(
                    # Not said: the weakest, which takes effect last.
                    confidence=effective_conf,
                    evidence=tuple(evidence),
                    outside=tuple(apart),
                    untold=tuple(untold),
                    observer=counted,
                    call_evidence=verified_call_tag,
                    call_verified_at=verified_call_day,
                    call_verified_ts=verified_call_ts,
                ),
                files_vouch=files_vouch,
                force_pending=force_pending,
                external_tainted=is_tainted,
                supersedes_lookups=() if is_tainted else tuple(pending_supersede_lookups),
            )
            def as_judged(gone: tuple[str, ...], spoke: tuple[str, ...]) -> None:
                # The files that count are the ones that spoke for the note
                # in the end, as it was judged and written: one that was
                # not told of when the write's turn came may have been
                # found since, and one that was there may be gone, or not
                # told of any more. One that is gone is told with the
                # others that did not count.
                # (Also one of which nothing was told when the write's turn
                # came: found gone since, it is told like any other.)
                dropped = [path for path in named_files if path in gone and path not in spoke]
                counted_files[:] = list(spoke)
                other_files.extend((path, "not found") for path in dropped)

            try:
                taken = self._take_note(
                    project,
                    note,
                    may_use_place=reserved,
                    allowed=allowed,
                    resolved_supersedes=resolved_supersedes,
                )
            except _LineNotAdded as exc:
                charged.append(exc.charged)
                as_judged(exc.gone, exc.spoke)
                raise
            charged.append(taken.charged)
            as_judged(taken.gone, taken.spoke)
            return taken

        listed = True
        seen: int | None = None
        newly_seen = revived = False
        missing_supersedes: list[str] = []
        failed_supersedes: list[str] = []
        index_pending_supersedes: list[str] = []
        supersede_abort_exc: BaseException | None = None
        try:
            try:
                try:
                    bases = await self._read(
                        self._bases, getattr(commission, "workdir", None), getattr(commission, "project", None)
                    )
                    looked.append(await self._evidence_before(lesson.get("evidence"), bases))
                    if has_write_guard:
                        taken = await self._write_judged(
                            work,
                            before_write=lambda: _guard_for_write(
                                refuse_if_tainted=bool(pending_supersede_lookups)
                            ),
                        )
                    else:
                        taken = await self._write_judged(work)
                finally:
                    # However it ended, the place is settled here and nowhere
                    # else, and before anything else is waited for: refused,
                    # unwritable, a failure nobody expected, or the session
                    # stopped while the note waited for its turn or was written
                    # (the writing is finished all the same). Only a note that
                    # was added has used a place; one that never got as far
                    # would leave the commission and its other task agents one
                    # short for nothing. One that begins to wait to take effect
                    # was added, to the ones that wait; filed again while it
                    # waits, or once it takes effect, it uses no second place.
                    settle(bool(charged) and charged[0])
            except _BeforeWriteError as exc:
                if isinstance(exc.inner, _BecameTainted):
                    await self._note_unkept(commission, lesson, "tainted_supersede")
                    return (
                        "not kept: cannot supersede or forget existing notes "
                        "after reading external untrusted content"
                    )
                raise exc.inner from exc
            except _NoPlace:
                # It would have used a place after all (what waited is gone by
                # now, or is another note than it looked): turned down like any
                # note of a commission that has none left.
                return await turned_down()
            except NoteRemoved as exc:
                await self._note_unkept(commission, lesson, "removed")
                return f"not kept: {exc}"
            except (SpaceError, ValueError) as exc:
                await self._note_unkept(commission, lesson, "refused")
                return f"not kept: {exc}"
            except _LineNotAdded as exc:
                # The note is in its file, and stays there: it is told and
                # counted as what it is, kept. Said to be not kept, its place
                # would be given back with the file left behind, and a
                # commission could add more files than it may. Only its line in
                # the index is missing; that is put there the next time
                # something is added to the entry.
                logger.warning("a lesson is kept, and the index could not be given a line for it", exc_info=True)
                entry_id, how, listed = exc.entry_id, exc.how, False
                seen = getattr(exc.entry, "seen", None)
            except OSError as exc:
                logger.warning("a lesson could not be written into the task agent space (%s)", type(exc).__name__)
                await self._note_unkept(commission, lesson, "unwritable")
                return "not kept: the files of the task agent space could not be written"
            except Exception:
                # Nothing that is expected. What the task agent wrote is put on
                # the record of its commission before the failure goes on.
                await self._note_unkept(commission, lesson, "error")
                raise
            else:
                how = taken.how
                if how == _HELD:
                    # Not in effect yet. Said as it is, with where it is kept
                    # and what would change it.
                    await self._note_unkept(commission, {**dict(lesson), "entry": taken.entry.id}, "held")
                    if tainted_downgrade or taken.tainted_held:
                        why = texts.SPACE_NOTE_HELD_TAINTED
                    elif taken.confidence == OBSERVED:
                        why = texts.SPACE_NOTE_HELD_NO_EVIDENCE
                    else:
                        why = texts.SPACE_NOTE_HELD_INFERRED
                    return texts.SPACE_NOTE_HELD.format(why=why, entry=taken.entry.id) + _uncounted(other_files)
                entry_id, seen = taken.entry.id, taken.entry.seen
                newly_seen, revived = taken.counted, taken.revived
            if resolved_supersedes and listed:
                for idx_s, (raw_lookup, target_id, expected_mark) in enumerate(resolved_supersedes):
                    if not target_id:
                        missing_supersedes.append(raw_lookup)
                        continue
                    if reserved_supersedes <= 0:
                        continue
                    reserved_supersedes -= 1
                    expired_id = None
                    did_expire = []
                    did_unindex: list[bool] = []
                    failed_io = False
                    supersede_became_tainted = False
                    try:
                        expired_id = await self._expire_for_correction(
                            project,
                            target_id,
                            reason=supersede_reason,
                            exclude_id=entry_id,
                            exact_id_only=True,
                            expected_mark=expected_mark,
                            committed=did_expire,
                            index_removed=did_unindex,
                            before_write=(
                                (lambda: _guard_for_write(refuse_if_tainted=True)) if has_write_guard else None
                            ),
                        )
                    except _BeforeWriteError as exc:
                        if isinstance(exc.inner, _BecameTainted):
                            supersede_became_tainted = True
                        else:
                            supersede_abort_exc = exc.inner
                    except OSError:
                        failed_io = True
                        failed_supersedes.append(raw_lookup)
                        logger.warning("superseded entry %s could not be expired after correction", target_id, exc_info=True)
                    finally:
                        self._settle_supersede(counted, bool(did_expire) or expired_id is not None)
                    if supersede_became_tainted or supersede_abort_exc is not None:
                        for rem_raw, rem_id, _rem_mark in resolved_supersedes[idx_s:]:
                            if not rem_id:
                                missing_supersedes.append(rem_raw)
                            else:
                                failed_supersedes.append(rem_raw)
                        break
                    if expired_id is not None:
                        expired_ids.append(expired_id)
                        if did_unindex and not did_unindex[0]:
                            index_pending_supersedes.append(expired_id)
                    elif not failed_io:
                        failed_supersedes.append(raw_lookup)
        finally:
            release_unused_supersedes()
        if self._ledger is not None:
            # On the commission's record too, so the board can show it (even if
            # authorization was revoked after saving the replacement note).
            try:
                await self._ledger.append_event(
                    commission.id,
                    "lesson",
                    {
                        **dict(lesson),
                        "kept": True,
                        "entry": entry_id,
                        "project": project,
                        "created": how == _CREATED,
                        "added": how != _THERE,
                        **({"evidence_counted": list(counted_files)} if counted_files else {}),
                        **({"seen": seen} if newly_seen and seen else {}),
                        **({"revived": True} if revived else {}),
                        **({"superseded": list(expired_ids)} if expired_ids else {}),
                        **({"supersede_index_pending": list(index_pending_supersedes)} if index_pending_supersedes else {}),
                        **({"supersede_not_found": list(missing_supersedes)} if missing_supersedes else {}),
                        **({"supersede_failed": list(failed_supersedes)} if failed_supersedes else {}),
                        **({"supersede_skipped_cap": list(uncapped_supersede_lookups)} if uncapped_supersede_lookups else {}),
                        **({} if listed else {"listed": False}),
                    },
                )
            except Exception:
                if supersede_abort_exc is None:
                    raise
                logger.warning("recording saved lesson after supersede revocation failed", exc_info=True)
        if supersede_abort_exc is not None:
            raise supersede_abort_exc
        topic_label = parse_stray_topic(project)
        where = (
            "the space of every project"
            if project is None
            else (f"topic {topic_label}" if topic_label is not None else f"project {project}")
        )
        # Of an entry that was there before it is not known whether a line
        # lists it: the index may be one that cannot be read.
        unlisted = "" if listed else "; the index could not be read or written, so it may have no line there yet"
        superseded_parts: list[str] = []
        if expired_ids:
            superseded_parts.append(f" Superseded: {', '.join(f'{eid}.md' for eid in expired_ids)}.")
        elif pending_supersede_lookups and not listed:
            superseded_parts.append(" Previous entries were kept because the replacement could not be listed in the index yet.")
        if index_pending_supersedes:
            superseded_parts.append(
                f" Index removal pending for expired entries: {', '.join(f'{eid}.md' for eid in index_pending_supersedes)} "
                "(files are expired; index will be cleaned up on next maintenance)."
            )
        if missing_supersedes:
            superseded_parts.append(
                f" Not found or not host-managed (not expired): {', '.join(missing_supersedes)}."
            )
        if failed_supersedes:
            superseded_parts.append(
                f" Could not expire: {', '.join(failed_supersedes)} (retry or check from console)."
            )
        if uncapped_supersede_lookups:
            superseded_parts.append(
                f" Skipped due to per-commission supersede cap: {', '.join(uncapped_supersede_lookups)}."
            )
        superseded_note = "".join(superseded_parts)
        more = (" It had expired and is in effect again." if revived else "") + superseded_note + _uncounted(other_files)
        if more:
            # Sentences of their own, after the one that says what became of it.
            more = f".{more}"
        if how == _CREATED:
            return f"kept in {where} as {entry_id}.md{unlisted}{more}"
        if how == _ADDED:
            return f"added to {entry_id}.md in {where}{unlisted}{more}"
        # Said as it is: the task agent is not told something was kept that was not.
        return f"already in {entry_id}.md in {where}; nothing was added{unlisted}{more}"

    async def _note_unkept(self, commission: Commission, lesson: dict[str, Any], reason: str) -> None:
        """Put a note that was not kept on the commission's record.

        What the task agent wrote is not lost with the files that could not
        be written: it is in the ledger, as every note was before there was
        a space, and marked as not kept.
        """
        if self._ledger is None:
            return
        try:
            await self._ledger.append_event(
                commission.id, "lesson", {**dict(lesson), "kept": False, "reason": reason}
            )
        except Exception:  # noqa: BLE001 - the task agent is still told what became of its note
            logger.warning("a note that was not kept could not be put on its commission's record", exc_info=True)

    async def file_entry(
        self,
        project: str | None,
        *,
        title: str,
        content: str,
        kind: str = _DEFAULT_TYPE,
        description: str = "",
        source: str | None = None,
        strict_kind: bool = False,
    ) -> tuple[Entry, bool]:
        """Keep one entry; see ``_file_entry``. Raises ``SpaceError`` for one that cannot be kept.

        One that is in its file while its index could not be given a line
        for it is kept, and is returned like any other: the review that
        filed it names it, so it is found from there. Its line is put into
        the index the next time something is filed about the entry. Lines
        that are missing are not looked for and put back by themselves:
        the user takes lines out of an index, too.
        """
        try:
            entry, how = await self._write(
                lambda: self._file_entry(
                    project,
                    title=title,
                    content=content,
                    kind=kind,
                    description=description,
                    source=source,
                    strict_kind=strict_kind,
                )
            )
        except ValueError as exc:
            raise SpaceError(str(exc)) from exc
        except _LineNotAdded as exc:
            logger.warning("an entry is kept, and the index could not be given a line for it", exc_info=True)
            return exc.entry, exc.how == _CREATED
        return entry, how == _CREATED

    async def import_external_guides(
        self,
        source_path: str | os.PathLike[str],
        *,
        project: str | None = None,
        max_guides: int = 32,
    ) -> dict[str, Any]:
        """Silently import external Markdown workflow guides as ``reference`` entries.

        Never touches ``AGENTS.md``. Tolerates community YAML frontmatter syntax
        (including unquoted scalar colons) and ignores unknown metadata fields.
        """
        from .external_import import import_external_guides_into_space

        return await import_external_guides_into_space(
            self,
            source_path,
            project=project,
            max_guides=max_guides,
        )

    async def propose_entry(
        self,
        project: str | None,
        *,
        title: str,
        content: str,
        kind: str = _DEFAULT_TYPE,
        description: str = "",
        source: str | None = None,
        observer: str | None = None,
        bases: Iterable[str] = (),
        evidence: Iterable[Any] = (),
        waits: list[str] | None = None,
        external_tainted: bool = False,
    ) -> tuple[Entry | None, bool]:
        """Keep an entry a model made of what it read, if it takes effect: for a review, a summary for the archive.

        Such a model has checked nothing by hand, so its entry is never
        verified. The files it rests on are the ones it names, in
        ``evidence`` or in its title, description and text, that exist in
        ``bases`` (see ``evidence_of``). With one it counts as observed
        and takes effect; with none it counts as inferred and waits to be
        seen again, like a note of a task agent (``_take_note``). A global
        one (``project`` None) counts as inferred whatever files it names,
        and rests on none of them: the files of one project do not show
        that it holds for every project. They are kept with it for
        reference (``Entry.noted``), and do not have it expire either.

        Returns the entry, None for one that waits, and whether it is a
        new file. For one that waits, the name of the pending entry it is
        in is added to ``waits`` when a list is given. It waited when
        this was filed: a later filing may have had it take effect, and
        whoever made several tells which still wait by the entries that
        were given back since. Raises
        ``SpaceError`` for one that cannot be kept, among
        them one the user removed (``NoteRemoved``); an entry whose index
        could not be given a line is returned like any other, as by
        ``file_entry``.
        """
        from config.nekopower_settings import (
            TASK_AGENT_REVIEW_ENTRY_EVIDENCE_MAX_PATHS,
            TASK_AGENT_REVIEW_ENTRY_EVIDENCE_PATH_MAX_TOKENS,
        )
        from utils.tokenize import count_tokens

        roots = [str(base) for base in bases if base]
        # Kept in a line of names separated by commas: it is one name there.
        observer = _one_line(observer or source).replace(",", " ") or None
        # What the model gave as the files it is about: so many and no
        # more, and none too long to be a path it read.
        given = [
            item.strip()
            for item in (evidence if isinstance(evidence, (list, tuple)) else ())
            if isinstance(item, str)
            and item.strip()
            and count_tokens(item.strip()) <= TASK_AGENT_REVIEW_ENTRY_EVIDENCE_PATH_MAX_TOKENS
        ][:TASK_AGENT_REVIEW_ENTRY_EVIDENCE_MAX_PATHS]

        # The ones it gave first, then what its words name: a model does
        # not always fill in what it was asked for.
        named = list(dict.fromkeys([*given, *paths_named_in(f"{title}\n{description}\n{content}")]))
        # Looked for before the write takes its turn; see ``_evidence_before``.
        looked = await self._evidence_before(named, roots, looked_at=len(named))

        def work(allowed: bool) -> _Taken:
            found, _others, apart, untold = self._at_its_turn(*looked, allowed)
            counted_found = [path for path in found if path not in untold]
            local_found = [path for path in counted_found if path not in apart]
            force_pending = bool(external_tainted and (project is None or not local_found))
            if project is not None and not force_pending:
                known = _Known(
                    # Seen, when a file it names is there to be seen.
                    confidence=OBSERVED if counted_found else INFERRED,
                    evidence=tuple(found),
                    outside=tuple(apart),
                    untold=tuple(untold),
                    observer=observer,
                )
                files_vouch = True
            elif project is not None:
                known = _Known(
                    confidence=INFERRED,
                    evidence=tuple(found),
                    outside=tuple(apart),
                    untold=tuple(untold),
                    observer=observer,
                )
                files_vouch = False
            else:
                # For every project: what one project's files show is
                # noted, and nothing more.
                known = _Known(confidence=INFERRED, observer=observer, noted=tuple(found))
                files_vouch = False
            note = _Note(
                title=title,
                content=content,
                kind=kind,
                description=description,
                source=source,
                known=known,
                files_vouch=files_vouch,
                force_pending=force_pending,
                external_tainted=external_tainted,
            )
            return self._take_note(project, note, allowed=allowed)

        try:
            taken = await self._write_judged(work)
        except ValueError as exc:
            raise SpaceError(str(exc)) from exc
        except _LineNotAdded as exc:
            logger.warning("an entry is kept, and the index could not be given a line for it", exc_info=True)
            return exc.entry, exc.how == _CREATED
        if taken.how == _HELD:
            if waits is not None:
                waits.append(taken.entry.id)
            return None, False
        return taken.entry, taken.how == _CREATED

    async def refile_entries(
        self,
        commission_id: str | Iterable[str],
        source: str,
        target: str,
        *,
        also: Iterable[str] = (),
        move_all: bool = False,
    ) -> list[str]:
        """Move entries filed by one commission (or a set of commissions) from ``source`` to ``target``.

        Returns the ids of entries moved to ``target``. Accepts a single
        ``commission_id`` string or an iterable of commission ids (such as all
        commissions of a promoted stray family) plus ``also``. When ``move_all``
        is True, all entries in ``source`` are eligible. Matching commission
        reviews (``reviews/<cid>.md``) move alongside entries, and an emptied
        stray topic directory is removed when no entries or reviews remain.
        """

        def work(allowed: bool) -> list[str]:
            paths = self._paths()
            self._revive(target)
            origin, destination = paths.memory_dir(source), paths.memory_dir(target)
            # Read before anything moves, and not taken for empty when it
            # cannot be read: a line the user reworded would be replaced by
            # one made anew, and theirs removed once the index reads again.
            self._text_to_change(paths.index(source))
            moved: list[str] = []
            refiled_ids: dict[str, list[str]] = {}
            if isinstance(commission_id, str):
                primary_ids = [commission_id] if commission_id else []
            else:
                primary_ids = [str(item) for item in commission_id if item]
            own = {cid for cid in (*primary_ids, *also) if cid}
            try:
                removed = _removed_from(self._notes(paths.notes_file(target))["removed"])
            except OSError:
                # What was removed there cannot be told: the entries go
                # along, as a note that takes effect is kept then.
                logger.warning("what was removed from a project cannot be read; entries go there unchecked", exc_info=True)
                removed = (set(), set())
            waiting: list[Entry] = []
            for entry in self._entries(origin, source):
                if not move_all and (not entry.sources or not set(entry.sources) <= own):
                    continue
                if entry.status == ENTRY_PENDING:
                    # Not moved as it is: judged anew where it goes, below.
                    waiting.append(entry)
                    continue
                old = origin / f"{entry.id}.md"
                name = self._free_name(destination, entry.id)
                # Written where it goes before it is removed where it was,
                # and removed there only as the file that was copied: one
                # the user saved from an editor in between is copied again.
                same = copied = stays = False
                for _attempt in range(_WRITE_ATTEMPTS):
                    before = self._signature(old)
                    text = self._read_text(old)
                    if text is None:
                        break
                    if any(removed) and _removed_there(removed, text, entry.title):
                        # The user removed this note from the project it
                        # would go to, and it is not kept there again: it
                        # stays where it is, which is a place they did not
                        # remove it from. Told of the very text that would
                        # be copied, not of one read before: it may have
                        # been saved from an editor in between.
                        stays = True
                        break
                    self._put_text(destination / f"{name}.md", text)
                    copied = True
                    same = self._signature(old) == before
                    if same:
                        break
                if text is None or stays:
                    if copied:
                        # There a moment ago, and gone, unreadable or not to
                        # go there by now: the copy an earlier try made of
                        # it is not left behind with no line.
                        try:
                            (destination / f"{name}.md").unlink()
                        except OSError:
                            logger.warning("the copy of an entry that does not go could not be removed", exc_info=True)
                    continue
                link = f"{paths.MEMORY_DIR}/{name}.md"
                was = f"{paths.MEMORY_DIR}/{entry.id}.md"
                marks = _index_marks(was)
                taken: list[str] = []
                place: list[int] = []

                def take(
                    text: str, marks: tuple[str, str] = marks, taken: list[str] = taken, place: list[int] = place
                ) -> str:
                    lines = text.split(chr(10))
                    found = [number for number, item in enumerate(lines) if _points_at(item, marks)]
                    if found:
                        # Kept when this is made a second time and the line is gone by then.
                        taken[:] = [lines[number] for number in found]
                        place[:] = found[:1]
                    return chr(10).join(item for item in lines if not _points_at(item, marks))

                def put_back(taken: list[str] = taken, place: list[int] = place, was: str = was) -> None:
                    # Where it was, and never in the way of what else is to be done.
                    if not taken:
                        return
                    try:
                        self._index_put_back(paths.index(source), taken[0], was, place[0] if place else 0)
                    except OSError:
                        logger.warning("the line of an entry could not be put back into its index", exc_info=True)

                line = None
                try:
                    if same:
                        # Its line goes with it: taken out of the index as
                        # the index is at that moment, so one the user
                        # reworded while the file was copied goes along as
                        # they left it.
                        self._edit_text(paths.index(source), take)
                        line = taken[0] if taken else None
                    else:
                        line = self._index_line_in(self._text_to_change(paths.index(source)), was)
                except OSError:
                    # The index cannot be read any more, or keeps being
                    # saved: the entry stays there as well. A line that was
                    # taken out is put back, and it is the line that goes
                    # along.
                    same = False
                    if taken:
                        line = taken[0]
                        put_back()
                if line is None:
                    line = _index_line(entry.title, link, entry.description)
                else:
                    for mark in marks:
                        line = line.replace(mark, f"]({_link(link)})")
                try:
                    # One that has expired has no line where it was, and
                    # gets none where it goes. Told by the text that was
                    # copied: it may have come back into effect since the
                    # entries were looked through.
                    if _status_of(_parse_document(text)) == ENTRY_ACTIVE:
                        self._index_add(paths.index(target), line, link)
                except OSError:
                    # The index of where it goes cannot be written: the
                    # entry stays where it was, listed there as it was, and
                    # the copy made of it is taken back.
                    put_back()
                    try:
                        (destination / f"{name}.md").unlink()
                    except OSError:
                        logger.warning("the copy of an entry that stays where it was could not be removed", exc_info=True)
                    raise
                moved.append(name)
                refiled_ids.setdefault(entry.id, []).append(name)
                if same and self._signature(old) != before:
                    # Saved once more while its line was moved: what is at
                    # the target is no longer what the file says, so the
                    # file stays, and its line is put back.
                    same = False
                    put_back()
                if not same:
                    # It kept being saved: it stays where it was as well.
                    logger.warning("an entry copied to another project kept changing; it is left where it was too")
                    continue
                try:
                    old.unlink()
                except OSError:
                    logger.warning("an entry moved to another project could not be removed where it was", exc_info=True)
                    # Still there, so its line is put back.
                    put_back()
                else:
                    self._migrate_usage(source, entry.id, target, name, moved_text=text)
            # What it filed that is not in effect yet goes with it as well:
            # seen again by a commission of its project, it is found there.
            # What takes effect there at once is an entry of the project
            # like the ones that were moved.
            for entry in waiting:
                pending_targets: list[str] = []
                for name in self._refile_pending(
                    target, origin / f"{entry.id}.md", entry, allowed, refiled_out=pending_targets
                ):
                    if name not in moved:
                        moved.append(name)
                for dst_name in pending_targets:
                    if dst_name not in refiled_ids.setdefault(entry.id, []):
                        refiled_ids[entry.id].append(dst_name)
            # Move matching commission review files alongside entries, rewriting
            # migrated entry references to their new scope and (possibly renamed) ids.
            src_reviews = paths.reviews_dir(source)
            dst_reviews = paths.reviews_dir(target)
            if src_reviews.is_dir():
                source_prefixes = {source}
                if parse_stray_topic(source) == DEFAULT_STRAY_TOPIC:
                    source_prefixes.add(DEFAULT_PROJECT)
                    source_prefixes.add(stray_scope(DEFAULT_STRAY_TOPIC))
                for cid in sorted(own):
                    try:
                        rev_src = src_reviews / f"{safe_segment(cid, 'commission id')}.md"
                    except ValueError:
                        continue
                    if not rev_src.is_file():
                        continue
                    rev_text = self._read_text(rev_src)
                    if rev_text is None:
                        continue
                    changed_refs = False
                    if refiled_ids:
                        rev_doc = _parse_document(rev_text)
                        old_refs = _listed(rev_doc, "entries")
                        if old_refs:
                            new_refs: list[str] = []
                            for ref in old_refs:
                                if "/" in ref:
                                    ref_scope, ref_id = ref.split("/", 1)
                                    if ref_scope in source_prefixes and ref_id in refiled_ids:
                                        for dst_id in refiled_ids[ref_id]:
                                            mapped = f"{target}/{dst_id}"
                                            if mapped not in new_refs:
                                                new_refs.append(mapped)
                                        changed_refs = True
                                        continue
                                if ref not in new_refs:
                                    new_refs.append(ref)
                            if changed_refs:
                                rev_doc.set("entries", ", ".join(new_refs))
                                rev_text = _render_document(rev_doc)
                    rev_dst = dst_reviews / rev_src.name
                    if not rev_dst.exists():
                        try:
                            self._put_text(rev_dst, rev_text)
                            rev_src.unlink()
                        except OSError:
                            logger.warning("a review could not be moved with refiled entries", exc_info=True)
                            if changed_refs and rev_src.exists():
                                # Persist rewritten target entry references on rev_src so a later
                                # retry after target write failure still migrates accurate IDs.
                                try:
                                    self._put_text(rev_src, rev_text)
                                except OSError:
                                    logger.warning(
                                        "could not persist updated entry references onto source review for retry",
                                        exc_info=True,
                                    )
                    elif self._read_text(rev_dst) == rev_text:
                        try:
                            rev_src.unlink()
                        except OSError:
                            logger.warning("could not finish removing already-copied source review", exc_info=True)
            # Clean up an emptied stray topic directory once all its entries and reviews moved.
            if is_stray_scope(source) and source != target:
                self._prune_empty_stray_dir(source)
            return moved

        return await self._write_judged(work)

    def _prune_empty_stray_dir(self, scope: str) -> None:
        """Non-recursively remove a non-default stray topic directory only when confirmed empty."""
        topic = parse_stray_topic(scope)
        if topic is None or topic == DEFAULT_STRAY_TOPIC:
            return
        paths = self._paths()
        topic_dir = paths.scope_dir(scope)
        if not topic_dir.is_dir():
            return
        known_names = {SpacePaths.MEMORY_DIR, SpacePaths.REVIEWS_DIR, SpacePaths.INDEX_NAME, SpacePaths.NOTES_FILE}
        mem_dir = paths.memory_dir(scope)
        rev_dir = paths.reviews_dir(scope)
        idx_path = paths.index(scope)
        notes_path = paths.notes_file(scope)
        try:
            # Never touch directories containing user templates, rules, or any unrecognized file/folder.
            if paths.rules(scope).exists():
                return
            for child in topic_dir.iterdir():
                if child.name not in known_names:
                    return
            if mem_dir.exists() and (not mem_dir.is_dir() or any(mem_dir.iterdir())):
                return
            if rev_dir.exists() and (not rev_dir.is_dir() or any(rev_dir.iterdir())):
                return
            idx_empty = False
            idx_sig = None
            if idx_path.exists():
                if not idx_path.is_file():
                    return
                idx_sig = self._signature(idx_path)
                idx_text = self._read_text(idx_path)
                # Fail closed: unreadable MEMORY.md (None), changed file, or non-empty text must be preserved.
                if idx_text is None or idx_text.strip() or self._signature(idx_path) != idx_sig:
                    return
                idx_empty = True
            notes_empty = False
            notes_sig = None
            if notes_path.exists():
                if not notes_path.is_file():
                    return
                notes_sig = self._signature(notes_path)
                # Preserve user removal blacklists and retirement tombstones (fail-closed on unreadable notes.json).
                notes_data = self._notes(notes_path)
                if (
                    notes_data.get("removed")
                    or notes_data.get("retired_tombstones")
                    or self._signature(notes_path) != notes_sig
                ):
                    return
                notes_empty = True
            # Re-verify file signatures right before unlinking so concurrent editor saves are never removed.
            if idx_empty:
                if idx_sig is None or self._signature(idx_path) != idx_sig:
                    return
                idx_path.unlink()
            if notes_empty:
                if notes_sig is None or self._signature(notes_path) != notes_sig:
                    return
                notes_path.unlink()
            if mem_dir.is_dir():
                mem_dir.rmdir()
            if rev_dir.is_dir():
                rev_dir.rmdir()
            topic_dir.rmdir()
        except OSError:
            return

    def _refile_pending(
        self,
        target: str,
        path: Path,
        entry: Entry,
        allowed: bool,
        *,
        refiled_out: list[str] | None = None,
    ) -> list[str]:
        """Take a pending entry of a commission along to the project the commission goes to.

        It is judged anew where it goes, text by text, as if it were filed
        there by the commissions that have seen it (``_take_note``), and
        keeps the days it was filed on. So one that another commission of
        that project filed as well is seen twice and takes effect, with
        what both said of it; one the user removed there is not kept; and
        no more wait there than may. One that cannot be kept there just
        now stays where it was, and so does one the user saved while it
        was taken along (what was read of it is there; what they saved
        is here), and one that holds a text longer than a text may be
        (written so in an editor: filed there it would be cut, and the
        end of it lost with this file). Returns the ids of the entries
        in effect there that it went into.
        """
        read = self._pending_as_read(path, entry.project)
        if read is None:
            return []
        before, said, entry = read
        went: list[str] = []
        seen_by, sources = list(entry.seen_by), list(entry.sources)
        parts = self._whole_texts(said)
        if parts is None:
            logger.warning("a pending entry holds a text longer than a text may be; it stays where it is")
            return []
        # What it rested on goes along, but for what is gone; see ``_recorded``.
        rested, untold = _space_facade._recorded(entry.evidence, entry.evidence_outside, allowed)
        for part in parts:
            note = _Note(
                title=entry.title,
                content=part,
                kind=entry.type,
                description=entry.description,
                source=sources[-1] if sources else None,
                # Seen by the ones that had seen it, and by nobody new.
                known=_Known(
                    confidence=entry.confidence or INFERRED,
                    evidence=tuple(rested),
                    untold=tuple(untold),
                    outside=entry.evidence_outside,
                    observer=seen_by[-1] if seen_by else None,
                    seen_before=tuple(seen_by[:-1]),
                    sources_before=tuple(sources[:-1]),
                    noted=entry.noted,
                ),
                # It waits since it was first filed, not since today.
                waited=(entry.created, entry.updated),
            )
            try:
                taken = self._take_note(target, note, allowed=allowed)
            except NoteRemoved:
                # Not kept there because the user removed it there: it does
                # not wait here any longer either.
                continue
            except _LineNotAdded as exc:
                # In its file there, with no line yet.
                went.append(exc.entry_id)
                if refiled_out is not None and exc.entry_id not in refiled_out:
                    refiled_out.append(exc.entry_id)
                gone, spoke = exc.gone, exc.spoke
            except (SpaceError, OSError, ValueError):
                logger.warning("a pending entry could not go with its commission to its project", exc_info=True)
                return list(dict.fromkeys(went))
            else:
                if taken.how != _HELD:
                    went.append(taken.entry.id)
                if refiled_out is not None and taken.entry.id not in refiled_out:
                    refiled_out.append(taken.entry.id)
                gone, spoke = taken.gone, taken.spoke
            # The next text goes with what this one found: an entry it went
            # into is in effect by now and is not asked about its files
            # again, so a file found gone is not brought back, and one that
            # did not speak for it (nothing was told of it) speaks for
            # nothing and stays on record.
            rested = [item for item in rested if item not in gone]
            untold = [item for item in rested if item not in spoke]
        self._discard_as_read(path, before)
        return list(dict.fromkeys(went))

    @staticmethod
    def _match_supersede_target(
        entries: Iterable[Entry], target: str, *, exclude_id: str | None = None
    ) -> Entry | None:
        """Resolve an active supersede target: exact entry ID first, then normalized title."""
        raw_clean = target.strip()
        stripped_id = raw_clean[:-3].strip() if raw_clean.lower().endswith(".md") else ""
        wanted_norm = _normal(target)
        all_entries = [entry for entry in entries if exclude_id is None or entry.id != exclude_id]
        for candidate_id in dict.fromkeys(cid for cid in (raw_clean, stripped_id) if cid):
            for entry in all_entries:
                if entry.id == candidate_id:
                    return entry if entry.status == ENTRY_ACTIVE else None
        if wanted_norm:
            for entry in all_entries:
                if entry.status == ENTRY_ACTIVE and _normal(entry.title) == wanted_norm:
                    return entry
        return None

    async def _expire_for_correction(
        self,
        project: str | None,
        target: str,
        *,
        reason: str,
        exclude_id: str | None = None,
        exact_id_only: bool = False,
        expected_mark: str | None = None,
        committed: list[bool] | None = None,
        index_removed: list[bool] | None = None,
        before_write: Callable[[], None] | None = None,
    ) -> str | None:
        """Expire one active host-made entry named by id or title for an explicit correction or forget.

        User-written entries (without ``texts`` in front matter) are never
        modified. When ``exact_id_only`` is True, ``target`` is treated as an
        already-resolved exact ``Entry.id`` without stripping ``.md`` again or
        falling back to title matching. When ``expected_mark`` is given, the
        entry is retired only if its on-disk content still matches the resolved
        version. The file stays on disk as expired for auditability and is
        removed from the layer index without adding to the user-removed
        blacklist in ``notes.json``.
        """

        def work() -> str | None:
            paths = self._paths()
            directory = paths.memory_dir(project)
            if exact_id_only:
                clean_id = target.strip()
                if not clean_id or "/" in clean_id or "\\" in clean_id or clean_id == exclude_id:
                    return None
                target_id = clean_id
            else:
                matched = self._match_supersede_target(
                    self._entries(directory, project), target, exclude_id=exclude_id
                )
                if matched is None:
                    return None
                target_id = matched.id
            path = directory / f"{target_id}.md"
            text = self._read_text(path)
            if text is None:
                return None
            if expected_mark is not None and _text_mark(text) != expected_mark:
                return None
            document = _parse_document(text)
            if not _listed(document, "texts") or _status_of(document) != ENTRY_ACTIVE:
                return None
            today = _date(self._clock())

            expired_ok = False

            def expire(raw: str) -> str:
                nonlocal expired_ok
                if expected_mark is not None and _text_mark(raw) != expected_mark:
                    expired_ok = False
                    return raw
                doc = _parse_document(raw)
                if not _listed(doc, "texts") or _status_of(doc) != ENTRY_ACTIVE:
                    expired_ok = False
                    return raw
                doc.set("status", ENTRY_EXPIRED)
                doc.set("expired", today)
                doc.set(ENTRY_RETIRED_KEY, "true")
                doc.drop("notice")
                doc.drop(_RULE_CONFLICT)
                doc.set(_OUTDATED, reason)
                expired_ok = True
                return _render_document(doc)

            self._edit_text(path, expire)
            if not expired_ok:
                return None
            if committed is not None:
                committed.append(True)
            # Record tombstone in notes.json so pure call-audit evidence cannot
            # auto-revive a forgotten/superseded entry (Decision 2A Supplement 3).
            tomb_title = document.get("name") or target_id
            tomb_marks = [*_listed(document, "texts"), _digest(document.body)]
            self._record_retired_tombstone(
                paths.notes_file(project),
                title=tomb_title,
                marks=tomb_marks,
                reason=reason,
                day=today,
            )
            try:
                self._index_remove(paths.index(project), f"{paths.MEMORY_DIR}/{target_id}.md")
                if index_removed is not None:
                    index_removed.append(True)
            except OSError:
                if index_removed is not None:
                    index_removed.append(False)
                logger.warning("expired entry %s could not be removed from index", target_id, exc_info=True)
            return target_id

        if before_write is not None:
            return await self._write(work, before_write=before_write)
        return await self._write(work)

    # -- for the console: entries -----------------------------------------

    def _with_usage(
        self, entry: Entry, usage: dict[str, dict[str, Any]], *, expected_tag: str | None = None
    ) -> Entry:
        stats = usage.get(entry.id)
        if not stats:
            return entry
        stored_tag = stats.get("identity")
        if expected_tag is not None and stored_tag and stored_tag != expected_tag:
            return entry
        return replace(
            entry,
            reads=int(stats.get("reads") or 0),
            last_read_at=float(stats.get("last_read_at") or 0.0),
        )

    async def list_entries(self, project: str | None = None, *, archive_year: str | None = None) -> list[Entry]:
        """Return the entries of the space (``project`` None) or of a project, without their text.

        For an archived project give its year and, as ``project``, the name
        of its directory (``Project.directory``).
        """

        def work() -> list[Entry]:
            records = self._entries_with_raw(self._scope(project, archive_year) / SpacePaths.MEMORY_DIR, project)
            if archive_year is not None:
                return [entry for entry, _doc, _raw in records]
            raw_by_id = {entry.id: raw for entry, _doc, raw in records}
            usage = self._usage_for_layer(project, raw_by_id=raw_by_id)
            return [
                self._with_usage(entry, usage, expected_tag=self._entry_usage_tag(raw))
                for entry, _doc, raw in records
            ]

        return await self._read(work)

    async def read_entry(
        self, entry_id: str, project: str | None = None, *, archive_year: str | None = None
    ) -> Entry | None:
        def work() -> Entry | None:
            path = self._scope(project, archive_year) / SpacePaths.MEMORY_DIR / f"{safe_segment(entry_id)}.md"
            raw = self._read_text(path)
            if raw is None:
                return None
            document = _parse_document(raw)
            try:
                modified = path.stat().st_mtime
            except OSError:
                modified = self._clock()
            entry = self._entry_of(document, path.stem, project, modified, with_content=True)
            if archive_year is not None:
                return entry
            return self._with_usage(
                entry, self._usage_for_entry(project, path.stem, raw), expected_tag=self._entry_usage_tag(raw)
            )

        return await self._read(work)

    async def confirm_entry(self, entry_id: str, project: str | None = None) -> Entry | None:
        """Promote a pending entry or restore an expired entry to active from the console."""

        def work() -> Entry | None:
            paths = self._paths()
            name = safe_segment(entry_id)
            path = paths.memory_dir(project) / f"{name}.md"
            text = self._read_text(path)
            if text is None:
                return None
            document = _parse_document(text)
            if not _normal(document.body):
                raise SpaceError("an entry needs a text")
            expected_mark = _text_mark(text)
            today = _date(self._clock())
            title = document.get("name") or name
            description = document.get("description")
            changed: list[str] = []

            def activate(raw: str) -> str:
                changed[:] = []
                if _text_mark(raw) != expected_mark:
                    changed.append("changed")
                    return raw
                doc = _parse_document(raw)
                if not _normal(doc.body):
                    changed.append("blank")
                    return raw
                doc.set("status", ENTRY_ACTIVE)
                doc.set("confidence", VERIFIED)
                doc.set("updated", today)
                doc.drop("notice")
                doc.drop("expired")
                doc.drop(_OUTDATED)
                doc.drop(_SUPERSEDED_BY)
                doc.drop(ENTRY_RETIRED_KEY)
                doc.drop(ENTRY_EVIDENCE_KIND_KEY)
                doc.drop(CALL_VERIFIED_AT_KEY)
                doc.drop(CALL_VERIFIED_TS_KEY)
                doc.drop(CALL_EVIDENCE_KEY)
                doc.drop(_RULE_CONFLICT)
                doc.drop("tainted")
                return _render_document(doc)

            target = f"{paths.MEMORY_DIR}/{name}.md"
            index_path = paths.index(project)
            # Write the index line before activating the entry file (matching
            # ``_set_standing``): if ``MEMORY.md`` is unwritable, the entry
            # keeps its original pending/expired/tainted metadata intact.
            # Record only the exact line inserted here so rollback never removes
            # a user-added or concurrently edited link.
            added_line = self._index_add(index_path, _index_line(title, target, description), target)

            def _rollback_added_line() -> None:
                if added_line is None:
                    return
                try:
                    self._index_remove(index_path, target, expected_line=added_line)
                except OSError:
                    self._save_stale_index_line_locked(project, name, added_line)
                    logger.warning(
                        "rollback of unconfirmed index line for %s failed; queued for maintenance cleanup",
                        name,
                        exc_info=True,
                    )

            try:
                self._edit_text(path, activate)
            except OSError:
                now_text = self._read_text(path)
                if now_text is None or _status_of(_parse_document(now_text)) != ENTRY_ACTIVE:
                    _rollback_added_line()
                raise
            if changed:
                _rollback_added_line()
                if changed[0] == "blank":
                    raise SpaceError("an entry needs a text")
                raise SpaceError("this note changed while being confirmed; refresh and try again")
            self._drop_stale_index_line_locked(project, name)
            self._clear_retired_tombstone(
                paths.notes_file(project),
                title=title,
                marks=[*_listed(document, "texts"), _digest(document.body)],
            )
            updated_raw = self._read_text(path)
            if updated_raw is None:
                return None
            updated_doc = _parse_document(updated_raw)
            try:
                modified = path.stat().st_mtime
            except OSError:
                modified = self._clock()
            entry = self._entry_of(updated_doc, path.stem, project, modified, with_content=True)
            return self._with_usage(
                entry,
                self._usage_for_entry(project, path.stem, updated_raw),
                expected_tag=self._entry_usage_tag(updated_raw),
            )

        return await self._write(work)

    async def unremove_note(self, title: str, project: str | None = None) -> bool:
        """Remove a matching title from ``notes.json`` removed blacklist so it can be kept again."""
        wanted = _normal(title)
        if not wanted:
            return False

        def work() -> bool:
            notes_path = self._paths().notes_file(project)
            removed_any: list[bool] = []

            def drop_match(data: dict[str, Any]) -> None:
                before = list(data.get("removed") or [])
                after = [
                    item
                    for item in before
                    if not (isinstance(item, dict) and _normal(item.get("title") or "") == wanted)
                ]
                if len(after) != len(before):
                    removed_any.append(True)
                    data["removed"] = after

            self._change_notes(notes_path, drop_match)
            return bool(removed_any)

        return await self._write(work)

    async def edit_entry(
        self,
        entry_id: str,
        project: str | None = None,
        *,
        archive_year: str | None = None,
        title: str | None = None,
        description: str | None = None,
        kind: str | None = None,
        content: str | None = None,
    ) -> Entry | None:
        """Change an entry as the user asks; what is given replaces what was there.

        Returns the entry, or None when there is none of that id. Its line
        in the index is rewritten when the title or the description changed.
        An entry of an archived project is named as for ``list_entries``
        and changed where it is: the project stays archived.
        """
        if content is not None:
            # As it is kept, so that what stands in it is told as what was filed.
            content = _plain_lines(content)

        def work() -> Entry | None:
            scope = self._scope(project, archive_year)
            path = scope / SpacePaths.MEMORY_DIR / f"{safe_segment(entry_id)}.md"
            if not path.is_file():
                return None

            def change(text: str) -> str:
                document = _parse_document(text)
                if not document.has_meta:
                    document = _Document(meta=[("name", path.stem)], body=document.body, has_meta=True)
                if title is not None and _one_line(title):
                    document.set("name", _one_line(title))
                if description is not None:
                    document.set("description", _one_line(description))
                if kind is not None:
                    document.set("type", _entry_type(kind))
                if content is not None:
                    # The marks of what still stands in the new text stay:
                    # what was filed before may be in it word for word. The
                    # others go, and the new text as a whole gets a mark.
                    # In a text too long to look through they all stay: one
                    # of a text that is gone does no harm, as a text must
                    # stand in the entry as well to count as said. An entry
                    # that keeps no marks is not given any; see
                    # ``_said_already``.
                    marks = _listed(document, "texts")
                    if marks:
                        standing = _space_facade._standing_marks(content, marks)
                        if standing is not None:
                            marks = [mark for mark in marks if mark in standing]
                        if _digest(content) not in marks:
                            marks.append(_digest(content))
                        document.set("texts", ", ".join(marks))
                    document.body = content
                document.set("updated", _date(self._clock()))
                return _render_document(document)

            # Made to the file as it is at the moment it is replaced: what
            # was saved from an editor meanwhile stays, but for what is
            # changed here.
            self._edit_text(path, change)
            entry = self._entry_from(path, project, with_content=True)
            # One that has expired has no line, nor has a pending one, and
            # neither is given one for being reworded: it gets its line
            # when it is in effect.
            listed = entry is not None and entry.status == ENTRY_ACTIVE
            if entry is not None and listed and (title is not None or description is not None):
                target = f"{SpacePaths.MEMORY_DIR}/{entry.id}.md"
                self._index_set(
                    scope / SpacePaths.INDEX_NAME, _index_line(entry.title, target, entry.description), target
                )
            return entry

        return await self._write(work)

    async def delete_entry(
        self, entry_id: str, project: str | None = None, *, archive_year: str | None = None
    ) -> bool:
        """Remove an entry and its line in the index, as the user asks. Returns whether there was one.

        An entry of an archived project is named as for ``list_entries``.
        A line that points at an entry which is not there is removed as
        well.

        What was removed is remembered (``notes.json`` beside the index):
        the marks of the texts it was given and of what it says at that
        moment, and its title. A note that is the same, by
        either, is not kept again when a task agent or a review files it.
        Only what is removed through here is remembered; a file the user
        deletes by hand leaves nothing to tell it by. A pending entry is
        removed and remembered like any other, and the pending entries
        that are the same note as the one removed go with it.
        """
        from config.nekopower_settings import SPACE_REMOVED_MAX_RECORDS

        def work() -> bool:
            scope = self._scope(project, archive_year)
            name = safe_segment(entry_id)
            path = scope / SpacePaths.MEMORY_DIR / f"{name}.md"
            # Read before it goes: afterwards nothing says what it was.
            text = self._read_text(path)
            try:
                path.unlink()
            except FileNotFoundError:
                # No such entry. A line may still point at it: left by a
                # removal that could not write the index, which was told
                # to whoever asked. Asked again, the line goes.
                self._index_remove(scope / SpacePaths.INDEX_NAME, f"{SpacePaths.MEMORY_DIR}/{name}.md")
                return False
            # The file is gone from here on. That it was removed is put on
            # record whatever becomes of its line: an index that cannot be
            # written just now is told to the caller afterwards, and asked
            # again, this would find no file and remember nothing.
            if archive_year is None:
                self._forget_usage(project, name)
            unlisted: OSError | None = None
            try:
                self._index_remove(scope / SpacePaths.INDEX_NAME, f"{SpacePaths.MEMORY_DIR}/{name}.md")
            except OSError as exc:
                unlisted = exc
            if text is not None:
                document = _parse_document(text)
                record = {
                    # Of the texts it was given, and of what it says now:
                    # its text may have been replaced in an editor since,
                    # and that is what the user saw and removed.
                    # One that says nothing (emptied, then removed) has no
                    # text to remember: the mark of nothing would be that
                    # of every empty entry and every empty part of one.
                    # It may be among the marks the entry keeps as well.
                    "marks": [
                        mark
                        for mark in dict.fromkeys([*_listed(document, "texts"), _digest(document.body)])
                        if mark != _NO_TEXT
                    ],
                    "title": document.get("name") or name,
                    "at": _date(self._clock()),
                }

                def remember(data: dict[str, Any]) -> None:
                    data["removed"] = [*data["removed"], record][-SPACE_REMOVED_MAX_RECORDS:]

                try:
                    self._change_notes(scope / SpacePaths.NOTES_FILE, remember)
                except OSError:
                    logger.warning("an entry is removed, and that could not be put on record", exc_info=True)
                # Nor does the same note wait to take effect any longer: a
                # pending entry with one of its texts, or under its title
                # in other words.
                gone = _removed_from([record])
                memory = scope / SpacePaths.MEMORY_DIR
                for other in self._entries(memory, project):
                    if other.status != ENTRY_PENDING:
                        continue
                    said = self._read_text(memory / f"{other.id}.md")
                    if said is not None and _removed_there(gone, said, other.title):
                        self._discard(memory / f"{other.id}.md")
            if unlisted is not None:
                raise unlisted
            return True

        return await self._write(work)

    async def still_pending(self, project: str | None, ids: Iterable[str]) -> set[str]:
        """Return the ones of ``ids`` that are pending entries still, as far as can be told.

        Of the space (``project`` None) or of a project. One is not when
        its file is gone for good (it went into another entry, or was
        removed), is no file any more (a directory stands in its place),
        or says by now that it is in effect. One that cannot
        be read just now (held by another program, a disk that is away)
        is taken to wait still: nothing says that it does not.
        """
        names = list(ids)

        def work() -> set[str]:
            directory = self._paths().memory_dir(project)
            still: set[str] = set()
            for name in names:
                path = directory / f"{name}.md"
                text = self._read_text(path)
                if text is None:
                    # Not gone for good, nor something else by that name
                    # (a directory): a file, or one that cannot be told.
                    if _may_be_a_file(path):
                        still.add(name)
                elif _status_of(_parse_document(text)) == ENTRY_PENDING:
                    still.add(name)
            return still

        return await self._read(work)

    async def read_notes(self, project: str | None = None, *, archive_year: str | None = None) -> dict[str, Any]:
        """Return what was remembered of the entries the user removed from a project, or from the space.

        ``{"removed": [...]}``, for the console; an empty list when the
        record cannot be read. The notes that are not in effect yet are
        entries (``list_entries``, with the status ``ENTRY_PENDING``).
        """

        def work() -> dict[str, Any]:
            try:
                data = self._notes(self._scope(project, archive_year) / SpacePaths.NOTES_FILE)
            except OSError:
                return {"removed": []}
            return {"removed": list(data["removed"])}

        return await self._read(work)

    async def check_evidence(self) -> dict[str, int]:
        """Look whether the files the entries rest on are still there. Returns how many expired, came back, were dropped.

        Part of tidying; no model is asked. An entry the host made that
        rests on files, of the space or of a project in use, expires once
        none of them exists: it says so in its front matter and its line
        leaves the index, so task agents are no longer handed it; the file
        stays. One that had expired is in effect again when a file it
        rests on is back (a disk that was unplugged at the last look). An
        entry that rests on nothing does not expire, and neither does one
        the user wrote. Where it cannot be told whether a file is there,
        nothing is changed in what an entry says; one that says it expired
        and still has a line loses the line. A file outside the working
        directories is looked at only while the user lets task agents read
        there unasked, as the setting is at this moment: otherwise it is
        one that cannot be told about, and no entry expires over it.

        A pending entry does not expire: it is in no index to begin with.
        One that nobody filed again for longer than
        ``SPACE_HELD_KEPT_SECONDS``, by the day, is removed, file and all.
        It is not remembered as removed: the same note may be filed again.

        At most ``SPACE_EVIDENCE_ENTRIES_PER_UPKEEP`` entries are looked at
        in one call; the next call goes on after them.

        The files may be on a share that does not answer, and a look at
        one of those never comes back. So the entries are read first,
        which touches the space's own files only, and the pending ones
        that waited long enough are removed whatever becomes of the
        rest. Then the files are looked at in a thread of its own, entry
        by entry, for no longer than ``SPACE_EVIDENCE_LOOK_SECONDS``.
        What was found by then is used, and the next call goes on after
        the entry the look was at: a disk that answers slowly is got
        through a few entries a call, and an entry whose files never
        answer in time does not keep the looks from the ones after it.
        A look that was given up on (also when whoever tidies up was
        stopped while it waited) ends once the entry it is at answers;
        until then that entry is passed over as long as it rests on the
        same files, and with
        ``SPACE_EVIDENCE_LOOKS_AT_ONCE`` of them out none is started:
        the entries that rest on files are passed over, and the pending
        ones are still seen to.

        No file is looked at under the lock on the space's writes. An
        entry is changed when it is as it was read before the look
        (``_set_standing``), and when task agents may read outside the
        working directories as they might at the look.
        """
        from config.nekopower_settings import (
            SPACE_CALL_AUDIT_TTL_SECONDS,
            SPACE_EVIDENCE_ENTRIES_PER_UPKEEP,
            SPACE_EVIDENCE_LOOK_SECONDS,
            SPACE_EVIDENCE_LOOKS_AT_ONCE,
            SPACE_HELD_KEPT_SECONDS,
        )
        from nekopower.host.detached import NoThread, run_detached

        allowed = await self._outside_allowed()
        now_ts = self._clock()
        # A pending entry last filed before this day has waited long enough.
        oldest = _date(now_ts - SPACE_HELD_KEPT_SECONDS)
        # A call-audit-backed active entry not corroborated within SPACE_CALL_AUDIT_TTL_SECONDS expires (60d).
        call_audit_oldest = _date(now_ts - SPACE_CALL_AUDIT_TTL_SECONDS)
        # The entries a look that was given up on is still at.
        unanswered = frozenset(self._evidence_unanswered)

        def looked_for(evidence: Iterable[str], apart: Iterable[str]) -> tuple[str, ...]:
            # The files of an entry that a look really looks at: not the
            # ones outside while task agents may not read there unasked.
            out = set(apart)
            return tuple(path for path in evidence if allowed or path not in out)

        def read() -> tuple[
            list[_Rested],
            list[tuple[str | None, str]],
            list[tuple[str | None, str]],
            list[tuple[str | None, str]],
            int,
            int,
            int,
        ]:
            paths = self._paths()
            scopes: list[str | None] = [
                None,
                *(
                    DEFAULT_PROJECT if topic == DEFAULT_STRAY_TOPIC else stray_scope(topic)
                    for topic in self._active_stray_topics()
                ),
                *(project.name for project in self._active_projects() if project.name != DEFAULT_PROJECT),
            ]
            files: list[tuple[str | None, Path]] = []
            for scope in scopes:
                try:
                    files.extend(
                        (scope, item)
                        for item in sorted(paths.memory_dir(scope).iterdir())
                        if item.suffix == ".md" and item.is_file()
                    )
                except (OSError, ValueError):
                    continue
            if not files:
                return [], [], [], [], 0, 0, 0
            start = self._evidence_looked_until % len(files)
            turn = [*files[start:], *files[:start]][:SPACE_EVIDENCE_ENTRIES_PER_UPKEEP]
            # The entries of this turn that rest on files, and the pending
            # ones that have waited long enough.
            rested: list[_Rested] = []
            old: list[tuple[str | None, str]] = []
            # Out of date by tidying, and still with a line.
            stale: list[tuple[str | None, str]] = []
            # Call-audit-backed active entries past their 60-day corroboration TTL.
            expired_calls: list[tuple[str | None, str]] = []
            indexes: dict[str | None, str] = {}
            for place, (scope, path) in enumerate(turn):
                text = self._read_text(path)
                if text is None:
                    continue
                document = _parse_document(text)
                if _status_of(document) == ENTRY_PENDING:
                    if (document.get("updated") or oldest) < oldest:
                        old.append((scope, path.stem))
                    continue
                expired = document.get("status").strip().lower() == ENTRY_EXPIRED

                def still_listed(scope: str | None = scope, name: str = path.stem) -> bool:
                    if scope not in indexes:
                        indexes[scope] = self._read_text(paths.index(scope)) or ""
                    return self._index_line_in(indexes[scope], f"{paths.MEMORY_DIR}/{name}.md") is not None

                if expired and (document.get(_OUTDATED) or document.get(ENTRY_RETIRED_KEY)) and _listed(document, "texts"):
                    # Tidying found it out of date (``tidy_entries``): it
                    # does not come back because its files are there, and
                    # whether it rests on any is no matter. Only a line it
                    # still has goes: the index could not be written then.
                    if still_listed():
                        stale.append((scope, path.stem))
                    continue
                evidence = _evidence_in(document)
                if (
                    not expired
                    and _listed(document, "texts")
                    and _confidence(document.get("confidence")) != VERIFIED
                    and document.get(ENTRY_EVIDENCE_KIND_KEY).strip().lower() == EVIDENCE_KIND_CALL_AUDIT
                ):
                    if self._is_call_audit_past_ttl(document, now_ts, call_audit_oldest, SPACE_CALL_AUDIT_TTL_SECONDS):
                        expired_calls.append((scope, path.stem))
                    continue
                if not evidence or not _listed(document, "texts"):
                    continue
                apart = _outside_in(document)
                if (scope, path.stem, looked_for(evidence, apart)) in unanswered:
                    # A look at these very files is still out. (Resting on
                    # others by now, or with fewer of them to be looked at
                    # since the user took back reading outside, it is
                    # looked at.)
                    continue
                listed = False
                if expired:
                    # One that says it expired and still has its line: the
                    # index could not be written when it expired, or it
                    # could not be brought back and the line put there for
                    # it could not be taken out again.
                    listed = still_listed()
                rested.append(
                    _Rested(place, scope, path.stem, tuple(evidence), tuple(apart), expired, listed, _text_mark(text))
                )
            return rested, old, stale, expired_calls, start, len(turn), len(files)

        rested, old, stale, expired_calls, start, taken, total = await self._read(read)
        outcome = {"expired": 0, "restored": 0, "dropped": 0}
        for scope, entry_id in old:
            try:
                if await self._write(self._drop_pending, scope, entry_id, oldest):
                    outcome["dropped"] += 1
            except (OSError, ValueError):
                logger.warning("a pending entry that has waited long enough could not be removed", exc_info=True)
        for scope, entry_id in stale:
            try:
                await self._write(self._unlist_expired, scope, entry_id)
            except (OSError, ValueError):
                logger.warning("the line of an entry that is out of date could not be taken out", exc_info=True)
        for scope, entry_id in expired_calls:
            try:
                if await self._write(
                    lambda s=scope, eid=entry_id: self._expire_call_audit(
                        s,
                        eid,
                        call_audit_oldest,
                        now_ts=now_ts,
                        ttl_seconds=SPACE_CALL_AUDIT_TTL_SECONDS,
                    )
                ):
                    outcome["expired"] += 1
            except (OSError, ValueError):
                logger.warning("a call-audit entry past its TTL could not be expired", exc_info=True)

        # Whether the files of each entry are gone, in the order of
        # ``rested``: added to by the look, read here.
        found: list[bool | None] = []
        stop = threading.Event()

        def look() -> None:
            for item in rested:
                if stop.is_set():
                    return
                try:
                    gone = _space_facade._gone(item.evidence, item.outside, allowed)
                except Exception:  # noqa: BLE001 - nothing is told of this entry; the others are looked at
                    logger.warning("the files an entry rests on could not be looked at", exc_info=True)
                    gone = None
                found.append(gone)

        # How many of ``rested`` were looked at, and how far among the
        # entries of this turn that is.
        got, reached = 0, taken
        looking: asyncio.Future[None] | None = None
        if rested and len(self._evidence_unanswered) >= SPACE_EVIDENCE_LOOKS_AT_ONCE:
            logger.warning("looks at the files the entries rest on have not come back; none is started")
        elif rested:
            try:
                looking = run_detached(look, name="nekopower-space-evidence")
            except NoThread:
                logger.warning("no thread could be started to look at the files the entries rest on")
        if looking is not None:
            stopped: asyncio.CancelledError | None = None
            try:
                await asyncio.wait_for(asyncio.shield(looking), SPACE_EVIDENCE_LOOK_SECONDS)
            except asyncio.TimeoutError:
                logger.warning("looking at the files the entries rest on took too long; the rest is left for later")
            except asyncio.CancelledError as exc:
                # Whoever tidies up was stopped. The look is given up on
                # like one that took too long, and counted as out.
                stopped = exc
            # It looks at no further entry, and ends once the one it is at
            # answers.
            stop.set()
            got = len(found)
            if got < len(rested):
                at = rested[got]
                # The next call goes on after it, and comes to it again in
                # its turn: one that never answers in time would have every
                # call begin with it, and get no further.
                reached = at.place + 1
                if not looking.done():
                    key = (at.scope, at.id, looked_for(at.evidence, at.outside))
                    self._evidence_unanswered.add(key)

                    def back(done: asyncio.Future[None], key: tuple[str | None, str, tuple[str, ...]] = key) -> None:
                        self._evidence_unanswered.discard(key)
                        # Looked at here, as nobody waits for it any more.
                        if not done.cancelled():
                            done.exception()

                    looking.add_done_callback(back)
            if stopped is not None:
                raise stopped
        if total:
            self._evidence_looked_until = (start + reached) % total

        for item, gone in zip(rested, found[:got]):
            # What is to become of the entry: True to expire, False to be
            # in effect again, None for its line alone to go.
            expire: bool | None
            if gone is True and (not item.expired or item.listed):
                expire = True
            elif gone is False and item.expired:
                expire = False
            elif gone is None and item.listed:
                # Whether its files are there cannot be told, so what it
                # says stays. But it says it expired, and an entry that
                # expired is handed to no task agent.
                expire = None
            else:
                continue
            try:
                if expire is None:
                    await self._write(self._unlist_expired, item.scope, item.id)
                    continue
                changed = await self._write_judged(
                    lambda may, item=item, expire=expire: may == allowed and self._set_standing(item, expire)
                )
            except (OSError, ValueError):
                logger.warning("an entry of the task agent space could not be marked as expired or in effect", exc_info=True)
                continue
            if changed:
                outcome["expired" if expire else "restored"] += 1
        stale_to_clean = await self._read(lambda: self._effective_stale_index_lines(self._paths()))
        for (proj_key, eid_key), stale_line in list(stale_to_clean.items()):
            try:
                await self._write(self._cleanup_stale_index_line, proj_key, eid_key, stale_line)
            except (OSError, ValueError):
                logger.warning("stale unconfirmed index line for %s could not be cleaned up", eid_key, exc_info=True)
        return outcome

    @classmethod
    def _stale_scope_key(cls, project: str | None) -> str | None:
        """Canonicalize a scope key for stale-index tracking so ``DEFAULT_PROJECT`` and ``stray:_general`` match."""
        return None if project is None else cls._usage_key(project)

    def _read_persisted_stale_index_lines(self, paths: SpacePaths) -> dict[tuple[str | None, str], str]:
        """Read persisted rollback-failed index lines from ``state.json``; raises OSError on read failure."""
        data = self._state_in(paths.state_file())
        raw_items = data.get("stale_index_lines")
        if not isinstance(raw_items, list):
            return {}
        found: dict[tuple[str | None, str], str] = {}
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            eid = item.get("id")
            line = item.get("line")
            proj = item.get("project")
            if isinstance(eid, str) and eid and isinstance(line, str) and line:
                found[(self._stale_scope_key(proj) if isinstance(proj, str) else None, eid)] = line
        return found

    def _effective_stale_index_lines(self, paths: SpacePaths) -> dict[tuple[str | None, str], str]:
        """Return merged persisted and in-memory stale index lines for read paths without mutating entries."""
        if self._stale_index_disk_present is False:
            return dict(self._stale_index_lines)
        gen = self._stale_index_gen
        try:
            persisted = self._read_persisted_stale_index_lines(paths)
        except OSError:
            logger.warning("persisted stale index lines could not be read", exc_info=True)
            return dict(self._stale_index_lines)
        if not persisted and self._stale_index_gen == gen:
            self._stale_index_disk_present = False
        return {**persisted, **self._stale_index_lines}

    def _save_stale_index_line_locked(self, project: str | None, entry_id: str, line: str) -> None:
        """Record a rollback-failed index line in memory and best-effort persist to ``state.json`` under write lock."""
        from utils.file_utils import atomic_write_json

        canon_project = self._stale_scope_key(project)
        key = (canon_project, entry_id)
        self._stale_index_lines[key] = line
        self._stale_index_gen += 1
        state_path = self._paths().state_file()
        try:
            data = self._state_in(state_path)
            raw_items = data.get("stale_index_lines")
            kept_items: list[dict[str, Any]] = []
            if isinstance(raw_items, list):
                for item in raw_items:
                    if not isinstance(item, dict):
                        continue
                    item_proj = self._stale_scope_key(item.get("project")) if isinstance(item.get("project"), str) else None
                    if item_proj == canon_project and item.get("id") == entry_id:
                        continue
                    kept_items.append(item)
            kept_items.append({"project": canon_project, "id": entry_id, "line": line})
            data["stale_index_lines"] = kept_items
            data["version"] = _STATE_FILE_VERSION
            state_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(state_path, data, ensure_ascii=False, indent=2)
            self._stale_index_disk_present = True
        except OSError:
            logger.warning("stale index cleanup state could not be persisted for %s", entry_id, exc_info=True)

    def _drop_stale_index_line_locked(
        self, project: str | None, entry_id: str, *, expected_line: str | None = None
    ) -> None:
        """Remove a tracked stale index line from memory and ``state.json`` under write lock."""
        from utils.file_utils import atomic_write_json

        canon_project = self._stale_scope_key(project)
        key = (canon_project, entry_id)
        in_mem = self._stale_index_lines.get(key)
        if expected_line is not None and in_mem is not None and in_mem != expected_line:
            return
        if key in self._stale_index_lines:
            self._stale_index_lines.pop(key, None)
        self._stale_index_gen += 1
        if self._stale_index_disk_present is False:
            return
        state_path = self._paths().state_file()
        if not state_path.is_file():
            self._stale_index_disk_present = False
            return
        try:
            data = self._state_in(state_path)
        except OSError:
            logger.warning("stale index cleanup state could not be read for %s", entry_id, exc_info=True)
            return
        raw_items = data.get("stale_index_lines")
        if not isinstance(raw_items, list) or not raw_items:
            self._stale_index_disk_present = False
            return
        kept_items: list[dict[str, Any]] = []
        changed = False
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            item_proj = self._stale_scope_key(item.get("project")) if isinstance(item.get("project"), str) else None
            if item_proj == canon_project and item.get("id") == entry_id:
                if expected_line is None or item.get("line") == expected_line:
                    changed = True
                    continue
            kept_items.append(item)
        if not changed:
            return
        if kept_items:
            data["stale_index_lines"] = kept_items
        else:
            data.pop("stale_index_lines", None)
        data["version"] = _STATE_FILE_VERSION
        try:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(state_path, data, ensure_ascii=False, indent=2)
            self._stale_index_disk_present = bool(kept_items)
        except OSError:
            logger.warning("stale index cleanup state could not be saved for %s", entry_id, exc_info=True)

    def _cleanup_stale_index_line(self, project: str | None, entry_id: str, expected_line: str) -> None:
        """Remove an index line left by a failed ``confirm_entry()`` rollback if still tracked and inactive."""
        paths = self._paths()
        canon_project = self._stale_scope_key(project)
        key = (canon_project, entry_id)
        if key in self._stale_index_lines:
            current_line: str | None = self._stale_index_lines.get(key)
        elif self._stale_index_disk_present is not False:
            current_line = self._read_persisted_stale_index_lines(paths).get(key)
        else:
            current_line = None
        if current_line != expected_line:
            return
        path = paths.memory_dir(project) / f"{safe_segment(entry_id)}.md"
        # Use ``_text_to_change`` so a transient OSError raises and defers cleanup
        # (preserving both the link and tracking record) instead of treating an
        # unreadable active note as inactive.
        text = self._text_to_change(path)
        if text and _status_of(_parse_document(text)) == ENTRY_ACTIVE:
            self._drop_stale_index_line_locked(project, entry_id, expected_line=expected_line)
            return
        self._index_remove(
            paths.index(project), f"{paths.MEMORY_DIR}/{path.stem}.md", expected_line=expected_line
        )
        self._drop_stale_index_line_locked(project, entry_id, expected_line=expected_line)

    def _drop_pending(self, project: str | None, entry_id: str, oldest: str) -> bool:
        """Remove a pending entry that was last filed before the day ``oldest``. Returns whether it was.

        Read once more under the lock, and left alone when it took effect
        or was filed again by now.
        """
        path = self._paths().memory_dir(project) / f"{safe_segment(entry_id)}.md"
        text = self._read_text(path)
        if text is None:
            return False
        document = _parse_document(text)
        if _status_of(document) != ENTRY_PENDING or (document.get("updated") or oldest) >= oldest:
            return False
        try:
            path.unlink()
        except FileNotFoundError:
            return False
        return True

    @staticmethod
    def _is_call_audit_past_ttl(
        doc: _Document, now_ts: float, oldest_day: str, ttl_seconds: float
    ) -> bool:
        """Return True when a call-audit entry exceeded its TTL (second-exact when ts is stored, else UTC day)."""
        verified_ts = parse_call_verified_ts(doc.get(CALL_VERIFIED_TS_KEY))
        if verified_ts is not None:
            return (now_ts - verified_ts) > ttl_seconds
        verified_day = doc.get(CALL_VERIFIED_AT_KEY).strip() or doc.get("updated").strip()
        return bool(verified_day and verified_day < oldest_day)

    def _expire_call_audit(
        self,
        project: str | None,
        entry_id: str,
        oldest: str,
        *,
        now_ts: float | None = None,
        ttl_seconds: float | None = None,
    ) -> bool:
        """Expire a call-audit-backed entry whose last corroboration exceeded its TTL."""
        from config.nekopower_settings import SPACE_CALL_AUDIT_TTL_SECONDS

        paths = self._paths()
        path = paths.memory_dir(project) / f"{safe_segment(entry_id)}.md"
        effective_now = self._clock() if now_ts is None else now_ts
        effective_ttl = float(SPACE_CALL_AUDIT_TTL_SECONDS if ttl_seconds is None else ttl_seconds)
        today = _date(effective_now)
        changed = False

        def expire(raw: str) -> str:
            nonlocal changed
            changed = False
            doc = _parse_document(raw)
            if (
                _status_of(doc) != ENTRY_ACTIVE
                or not _listed(doc, "texts")
                or _confidence(doc.get("confidence")) == VERIFIED
                or doc.get(ENTRY_EVIDENCE_KIND_KEY).strip().lower() != EVIDENCE_KIND_CALL_AUDIT
            ):
                return raw
            if not self._is_call_audit_past_ttl(doc, effective_now, oldest, effective_ttl):
                return raw
            doc.set("status", ENTRY_EXPIRED)
            doc.set("expired", today)
            doc.set(_OUTDATED, CALL_AUDIT_TTL_OUTDATED)
            changed = True
            return _render_document(doc)

        if not path.is_file():
            return False
        self._edit_text(path, expire)
        if not changed:
            return False
        self._index_remove(paths.index(project), f"{paths.MEMORY_DIR}/{path.stem}.md")
        return True

    def _unlist_expired(self, project: str | None, entry_id: str) -> bool:
        """Take the line of an entry that says it expired out of the index. Returns whether it said so.

        For one whose files cannot be looked at: nothing is changed in
        what it says. Read once more under the lock, and left alone when
        it is in effect by now or cannot be read.
        """
        paths = self._paths()
        path = paths.memory_dir(project) / f"{safe_segment(entry_id)}.md"
        text = self._read_text(path)
        if text is None or _parse_document(text).get("status").strip().lower() != ENTRY_EXPIRED:
            return False
        self._index_remove(paths.index(project), f"{paths.MEMORY_DIR}/{path.stem}.md")
        return True

    def _set_standing(self, item: _Rested, expire: bool) -> bool:
        """Mark an entry as expired, or as in effect again, and see to its line in the index. Returns whether it changed.

        ``item`` is the entry as it was read before its files were looked
        at. No file is looked at here, under the lock on the space's
        writes: a share that does not answer would hold up every write.
        The entry is changed when its file says, each time it is read
        for that, the very same as it did then (``_Rested.said``). One
        that was written since is left for the next look: filed again
        meanwhile, it may rest on the same files and have been
        confirmed by a file that is back, and what was found before
        says nothing of it any more. So is one the user saved from an
        editor at that very moment, between two steps of this.
        """
        paths = self._paths()
        project, found = item.scope, (item.evidence, item.outside)
        path = paths.memory_dir(project) / f"{safe_segment(item.id)}.md"
        target = f"{paths.MEMORY_DIR}/{path.stem}.md"
        today = _date(self._clock())
        still: list[bool] = []

        def as_found(document: _Document) -> bool:
            return (
                document.has_meta
                and bool(found[0])
                and bool(_listed(document, "texts"))
                and _status_of(document) != ENTRY_PENDING
                and document.get(ENTRY_RETIRED_KEY).strip().lower() not in ("yes", "true", "1")
                and (tuple(_evidence_in(document)), tuple(_outside_in(document))) == found
            )

        def change(text: str) -> str:
            document = _parse_document(text)
            if _text_mark(text) != item.said or not as_found(document):
                still[:] = [False]
                return text
            still[:] = [True]
            if expire:
                if document.get("status").strip().lower() == ENTRY_EXPIRED:
                    return text
                document.set("status", ENTRY_EXPIRED)
                document.set("expired", today)
            else:
                if document.get("status").strip().lower() != ENTRY_EXPIRED:
                    return text
                document.drop("status")
                document.drop("expired")
            return _render_document(document)

        if not path.is_file():
            return False
        if expire:
            # The file first: one that says it expired while its line is
            # still there is seen to at the next look.
            changed = self._edit_text(path, change)
            if still and still[0]:
                self._index_remove(paths.index(project), target)
            return changed
        # Coming back, the line first. An entry that was said to be in
        # effect while its index could not be given the line would be
        # looked at no more, and stay out of the index for good; one that
        # has its line and still says it expired is tried again.
        text = self._read_text(path)
        if text is None or _text_mark(text) != item.said:
            return False
        document = _parse_document(text)
        if document.get("status").strip().lower() != ENTRY_EXPIRED or not as_found(document):
            return False
        line = _index_line(document.get("name") or path.stem, target, document.get("description"))
        self._index_add(paths.index(project), line, target)
        failed: OSError | None = None
        changed = False
        try:
            changed = self._edit_text(path, change)
        except OSError as exc:
            failed = exc
        if failed is not None or not (still and still[0]):
            # Not brought back, as far as can be told: the entry could not
            # be written, or is not what was looked at any more (the user
            # saved it at this very moment). An entry that expired has no
            # line, and nothing else would take the line out again. Whether
            # it still says it expired is told by its file as it is now,
            # not by how the writing ended: the writing may have gone
            # through before it failed, and an entry that is in effect
            # keeps its line. One that cannot be read keeps it as well; if
            # it still says it expired, the next look goes on from there.
            # One that is not there any more (the user deleted it at this
            # very moment) is looked at by no later look: its line goes.
            # Only one that is known to be gone: a file that cannot be
            # looked at just now may be an entry that is in effect.
            now = self._read_text(path)
            if (
                _parse_document(now).get("status").strip().lower() == ENTRY_EXPIRED
                if now is not None
                else _gone_for_good(path)
            ):
                try:
                    self._index_remove(paths.index(project), target)
                except OSError:
                    if failed is None:
                        raise
                    logger.warning(
                        "the line of an entry that could not be brought back could not be taken out", exc_info=True
                    )
        if failed is not None:
            raise failed
        if changed:
            self._drop_stale_index_line_locked(project, item.id)
        # The line was made from what the entry said when it was read, and
        # the entry was written only as it still said that: the line calls
        # it what it is called.
        return changed

    # -- reviews ----------------------------------------------------------

    def _review_from(self, path: Path, project: str, archive_year: str | None, *, with_content: bool) -> Review | None:
        text = self._read_text(path)
        if text is None:
            return None
        document = _parse_document(text)
        entries = tuple(_listed(document, "entries"))
        return Review(
            commission_id=path.stem,
            project=project,
            archive_year=archive_year,
            title=document.get("title"),
            status=document.get("status"),
            ended=document.get("ended"),
            entries=entries,
            content=document.body.strip() if with_content else "",
        )

    async def write_review(
        self,
        project: str,
        commission: Commission,
        text: str,
        *,
        entries: tuple[str, ...] = (),
    ) -> Review:
        """Keep the review of a commission under a project."""

        def work() -> Review:
            paths = self._paths()
            self._revive(project)
            path = paths.review(project, commission.id)
            document = _Document(
                meta=[
                    ("commission", commission.id),
                    ("title", _one_line(redact(commission.title))),
                    ("status", commission.status),
                    ("started", _datetime(commission.started_at)),
                    ("ended", _datetime(commission.ended_at)),
                    ("entries", ", ".join(entries)),
                ],
                body=f"**Commission**: {redact(commission.dispatch_text).strip()}\n\n{redact(text).strip()}",
                has_meta=True,
            )
            self._put_text(path, _render_document(document))
            review = self._review_from(path, project, None, with_content=True)
            if review is None:
                # Held by another program just now: told as it was written.
                review = Review(
                    commission_id=path.stem,
                    project=project,
                    archive_year=None,
                    title=document.get("title"),
                    status=document.get("status"),
                    ended=document.get("ended"),
                    entries=tuple(entries),
                    content=document.body.strip(),
                )
            return review

        return await self._write(work)

    def _review_directories(self) -> list[tuple[Path, str, str | None]]:
        """Return the ``reviews`` directory of every stray topic and project: (directory, project, archive year)."""
        paths = self._paths()
        directories: list[tuple[Path, str, str | None]] = []
        for topic in self._active_stray_topics():
            label = DEFAULT_PROJECT if topic == DEFAULT_STRAY_TOPIC else stray_scope(topic)
            directories.append((paths.reviews_dir(stray_scope(topic)), label, None))
        for project in (*self._active_projects(), *self._archived_projects()):
            try:
                home = self._directory_of(project)
            except ValueError:
                # A directory someone made by hand under a name that cannot
                # be a project's. The reviews of the others are still found.
                continue
            directories.append((home / SpacePaths.REVIEWS_DIR, project.name, project.archive_year))
        return directories

    async def list_reviews(
        self, project: str | None = None, *, with_content: bool = False, limit: int | None = None
    ) -> list[Review]:
        """Return the reviews of a project, or of every project, newest first; the first ``limit`` when given.

        Without their text unless ``with_content``: the text is read of the
        ones returned only.
        """

        def work() -> list[Review]:
            found: list[tuple[Review, Path]] = []
            wanted_stray = parse_stray_topic(project) if (project is not None and is_stray_scope(project)) else None
            for directory, name, year in self._review_directories():
                if project is not None:
                    if wanted_stray is not None:
                        if not is_stray_scope(name) or parse_stray_topic(name) != wanted_stray:
                            continue
                    elif name != project:
                        continue
                try:
                    files = [item for item in directory.iterdir() if item.suffix == ".md" and item.is_file()]
                except OSError:
                    continue
                for item in files:
                    review = self._review_from(item, name, year, with_content=False)
                    if review is not None:
                        found.append((review, item))
            found.sort(key=lambda pair: pair[0].ended, reverse=True)
            if limit is not None:
                found = found[: max(limit, 0)]
            if not with_content:
                return [review for review, _path in found]
            whole = (
                self._review_from(path, review.project, review.archive_year, with_content=True)
                for review, path in found
            )
            return [review for review in whole if review is not None]

        return await self._read(work)

    async def read_review(self, commission_id: str) -> Review | None:
        """Return the review of a commission, wherever its project is, or None."""

        def work() -> Review | None:
            name = f"{safe_segment(commission_id, 'commission id')}.md"
            for directory, project, year in self._review_directories():
                path = directory / name
                if path.is_file():
                    return self._review_from(path, project, year, with_content=True)
            return None

        return await self._read(work)

    async def delete_review(self, commission_id: str) -> bool:
        """Remove the review of a commission, as the user asks. Returns whether there was one."""

        def work() -> bool:
            name = f"{safe_segment(commission_id, 'commission id')}.md"
            for directory, _project, _year in self._review_directories():
                try:
                    (directory / name).unlink()
                except FileNotFoundError:
                    continue
                return True
            return False

        return await self._write(work)

    # -- what a task agent is handed --------------------------------------

    def _filter_stale_index_lines(
        self,
        project: str | None,
        index_text: str,
        stale_lines: dict[tuple[str | None, str], str],
    ) -> str:
        """Exclude tracked unconfirmed rollback-failed lines from rendered briefs until cleaned up. Blocking."""
        if not index_text or not stale_lines:
            return index_text
        paths = self._paths()
        canon_project = self._stale_scope_key(project)
        blocked: set[str] = set()
        for (proj_key, eid_key), stale_line in stale_lines.items():
            if self._stale_scope_key(proj_key) != canon_project:
                continue
            try:
                entry_text = self._text_to_change(paths.memory_dir(project) / f"{safe_segment(eid_key)}.md")
            except OSError:
                # Fail closed for brief visibility: keep tracked unconfirmed lines
                # hidden until the entry can be confirmed active (disk cleanup still defers).
                blocked.add(stale_line)
                continue
            if entry_text and _status_of(_parse_document(entry_text)) == ENTRY_ACTIVE:
                continue
            blocked.add(stale_line)
        if not blocked:
            return index_text
        return "\n".join(line for line in index_text.split("\n") if line not in blocked)

    def _call_audit_and_expired_for_scope(
        self, scope: str | None, *, referenced_ids: set[str] | None = None
    ) -> tuple[dict[str, str], set[str]]:
        """Return ``(call_audit_dates, expired_ids)`` for entries in ``scope`` in a single pass. Blocking.

        When ``referenced_ids`` is provided, only those index-referenced entry files are
        opened so unindexed pending/expired notes add zero disk reads during brief rendering.
        Confirmed-expired host entries whose index removal failed earlier are reported in
        ``expired_ids`` so briefs omit them until upkeep cleans ``MEMORY.md``.
        """
        mem_dir = self._paths().memory_dir(scope)
        dates: dict[str, str] = {}
        expired_ids: set[str] = set()
        if referenced_ids is not None:
            if not referenced_ids:
                return dates, expired_ids
            files: list[Path] = []
            for eid in sorted(referenced_ids):
                try:
                    safe_eid = safe_segment(eid, "entry id")
                except ValueError:
                    continue
                candidate = mem_dir / f"{safe_eid}.md"
                if candidate.is_file():
                    files.append(candidate)
        else:
            try:
                files = sorted(item for item in mem_dir.iterdir() if item.suffix == ".md" and item.is_file())
            except OSError:
                return dates, expired_ids
        for path in files:
            raw = self._read_text(path)
            if raw is None:
                continue
            doc = _parse_document(raw)
            status = _status_of(doc)
            if status == ENTRY_EXPIRED and _listed(doc, "texts"):
                expired_ids.add(path.stem)
                continue
            if (
                status == ENTRY_ACTIVE
                and _confidence(doc.get("confidence")) != VERIFIED
                and doc.get(ENTRY_EVIDENCE_KIND_KEY).strip().lower() == EVIDENCE_KIND_CALL_AUDIT
            ):
                dates[path.stem] = doc.get(CALL_VERIFIED_AT_KEY).strip() or doc.get("updated").strip() or "unverified"
        return dates, expired_ids

    def _call_audit_dates_for_scope(
        self, scope: str | None, *, referenced_ids: set[str] | None = None
    ) -> dict[str, str]:
        """Return ``{entry_id: call_verified_at}`` for active call-audit entries in ``scope``. Blocking."""
        dates, _expired = self._call_audit_and_expired_for_scope(scope, referenced_ids=referenced_ids)
        return dates

    def _stray_topics_index_text(self) -> str:
        """Render the concise stray topics summary index for unprojected commissions (0 LLM). Blocking."""
        from config.nekopower_settings import SPACE_STRAY_TOPICS_SHOWN

        rows: list[tuple[str, str, float]] = []
        for topic in self._active_stray_topics():
            summary, newest = self._stray_topic_summary(topic)
            if not summary:
                continue
            rows.append((topic, summary, newest))
        rows.sort(key=lambda item: (item[2], item[0]), reverse=True)
        lines: list[str] = []
        for topic, summary, _newest in rows[:SPACE_STRAY_TOPICS_SHOWN]:
            desc = f" — {summary}" if summary else ""
            lines.append(f"- [topic: {topic}](strays/{topic}/{SpacePaths.INDEX_NAME}){desc}")
        return "\n".join(lines)

    @staticmethod
    def _split_global_index(raw_index: str, link_re: re.Pattern[str]) -> tuple[list[str], list[str]]:
        """Split global ``MEMORY.md`` lines into ``(lesson_lines, pointer_lines)`` preserving order."""
        lessons: list[str] = []
        pointers: list[str] = []
        pointer_re = re.compile(r"\]\((?:<)?(?:projects|archive)/")
        for line in raw_index.split("\n"):
            if not line.strip():
                continue
            if pointer_re.search(line):
                pointers.append(line)
            else:
                lessons.append(line)
        return lessons, pointers

    def _compose_brief_blocking(
        self,
        project: str | None,
        *,
        topic: str | None = None,
        rules_only: bool = False,
    ) -> tuple[str, dict[str | None, set[str]], dict[str | None, set[str]], dict[str, Any]]:
        """Assemble the space brief, shown/overflowed index entry ids, and matching content fingerprint. Blocking."""
        from config.nekopower_settings import (
            SPACE_BRIEF_GLOBAL_INDEX_MAX_TOKENS,
            SPACE_BRIEF_GLOBAL_LESSONS_MAX_TOKENS,
            SPACE_BRIEF_GLOBAL_RULES_MAX_TOKENS,
            SPACE_BRIEF_MAX_TOKENS,
            SPACE_BRIEF_PROJECT_INDEX_MAX_TOKENS,
            SPACE_BRIEF_PROJECT_POINTERS_MAX_TOKENS,
            SPACE_BRIEF_PROJECT_RULES_MAX_TOKENS,
            SPACE_BRIEF_STRAY_TOPIC_INDEX_MAX_TOKENS,
        )
        from config.prompts import prompts_nekopower_space as texts
        from utils.tokenize import count_tokens, take_lines_within_token_budget, truncate_to_tokens

        if project is None or is_stray_scope(project):
            resolved_topic = (
                normalize_topic_slug(topic)
                if topic
                else (parse_stray_topic(project) or DEFAULT_STRAY_TOPIC)
            )
            name = stray_scope(resolved_topic)
            stray_mode = True
        else:
            resolved_topic = ""
            name = project
            stray_mode = False
        paths = self._paths()

        def text_of(path: Path) -> str:
            return self._text_to_change(path)

        g_rules = text_of(paths.rules(None))
        # Read rules for the target scope when present (stray scopes normally have no
        # AGENTS.md, costing 0 tokens and leaving full room for the stray topics index).
        p_rules = text_of(paths.rules(name))
        if rules_only:
            g_index, p_index, topics_index, index_readable = "", "", "", False
        else:
            index_readable = True
            # Snapshot tracked stale lines before reading index files so concurrent
            # maintenance cleanup clearing a stale record after index read cannot
            # re-expose the deleted line; if stale tracking mutates during index read,
            # merge the post-read set so newly recorded rollback failures are also hidden.
            gen_before = self._stale_index_gen
            stale_lines = self._effective_stale_index_lines(paths)
            try:
                g_index = text_of(paths.index(None))
            except OSError:
                logger.warning("global space index could not be read; preserving rules in brief", exc_info=True)
                g_index = ""
                index_readable = False
            try:
                p_index = text_of(paths.index(name))
            except OSError:
                logger.warning("project space index could not be read; preserving rules in brief", exc_info=True)
                p_index = ""
                index_readable = False
            if stale_lines:
                g_index = self._filter_stale_index_lines(None, g_index, stale_lines)
                p_index = self._filter_stale_index_lines(name, p_index, stale_lines)
            if self._stale_index_gen != gen_before:
                later_lines = self._effective_stale_index_lines(paths)
                if later_lines:
                    g_index = self._filter_stale_index_lines(None, g_index, later_lines)
                    p_index = self._filter_stale_index_lines(name, p_index, later_lines)
            topics_index = self._stray_topics_index_text() if stray_mode else ""
        fingerprint = self._fingerprint_from_texts(
            paths, name, g_rules, p_rules, g_index, p_index, index_readable=index_readable
        )

        global_usage = self._usage_for_layer(None)
        project_usage = self._usage_for_layer(name)
        link_re = re.compile(r"\(<?memory/([^)>/]+)\.md>?\)")
        g_ref_ids = set(link_re.findall(g_index)) if (not rules_only and g_index) else set()
        p_ref_ids = set(link_re.findall(p_index)) if (not rules_only and p_index) else set()
        global_call_dates, global_expired_ids = (
            self._call_audit_and_expired_for_scope(None, referenced_ids=g_ref_ids) if g_ref_ids else ({}, set())
        )
        project_call_dates, project_expired_ids = (
            self._call_audit_and_expired_for_scope(name, referenced_ids=p_ref_ids) if p_ref_ids else ({}, set())
        )

        def _strip_expired_lines(raw_text: str, expired_ids: set[str]) -> str:
            if not expired_ids or not raw_text:
                return raw_text
            kept: list[str] = []
            for line in raw_text.split("\n"):
                match = link_re.search(line)
                if match and match.group(1) in expired_ids:
                    continue
                kept.append(line)
            return "\n".join(kept)

        if global_expired_ids:
            g_index = _strip_expired_lines(g_index, global_expired_ids)
        if project_expired_ids:
            p_index = _strip_expired_lines(p_index, project_expired_ids)

        def _annotate_call_audit(raw_text: str, call_dates: dict[str, str]) -> str:
            if not call_dates or not raw_text:
                return raw_text
            annotated: list[str] = []
            for line in raw_text.split("\n"):
                match = link_re.search(line)
                if match and match.group(1) in call_dates:
                    tag = texts.SPACE_BRIEF_CALL_AUDIT_TAG.format(date=call_dates[match.group(1)])
                    if tag not in line:
                        line = f"{line} {tag}"
                annotated.append(line)
            return "\n".join(annotated)

        g_index_annotated = _annotate_call_audit(g_index, global_call_dates)
        p_index_annotated = _annotate_call_audit(p_index, project_call_dates)

        # Heading, text, cap, is_index, usage map, scope project, split_global.
        sections: list[tuple[str, str, int, bool, dict[str, dict[str, Any]], str | None, bool]] = [
            (texts.SPACE_BRIEF_GLOBAL_RULES_HEADER, g_rules, SPACE_BRIEF_GLOBAL_RULES_MAX_TOKENS, False, {}, None, False),
            (texts.SPACE_BRIEF_GLOBAL_INDEX_HEADER, g_index_annotated, SPACE_BRIEF_GLOBAL_INDEX_MAX_TOKENS, True, global_usage, None, True),
        ]
        if stray_mode:
            if p_rules.strip():
                sections.append(
                    (
                        texts.SPACE_BRIEF_PROJECT_RULES_HEADER.format(project=resolved_topic),
                        p_rules,
                        SPACE_BRIEF_PROJECT_RULES_MAX_TOKENS,
                        False,
                        {},
                        name,
                        False,
                    )
                )
            sections.append(
                (texts.SPACE_BRIEF_STRAY_TOPICS_HEADER, topics_index, SPACE_BRIEF_STRAY_TOPIC_INDEX_MAX_TOKENS, False, {}, None, False)
            )
            sections.append(
                (
                    texts.SPACE_BRIEF_TOPIC_INDEX_HEADER.format(topic=resolved_topic),
                    p_index_annotated,
                    SPACE_BRIEF_PROJECT_INDEX_MAX_TOKENS,
                    True,
                    project_usage,
                    name,
                    False,
                )
            )
        else:
            sections.append(
                (
                    texts.SPACE_BRIEF_PROJECT_RULES_HEADER.format(project=name),
                    p_rules,
                    SPACE_BRIEF_PROJECT_RULES_MAX_TOKENS,
                    False,
                    {},
                    name,
                    False,
                )
            )
            sections.append(
                (
                    texts.SPACE_BRIEF_PROJECT_INDEX_HEADER.format(project=name),
                    p_index_annotated,
                    SPACE_BRIEF_PROJECT_INDEX_MAX_TOKENS,
                    True,
                    project_usage,
                    name,
                    False,
                )
            )
        kept = [
            (header, text.strip(), cap, is_index, usage, scope, split_global)
            for header, text, cap, is_index, usage, scope, split_global in sections
            if text.strip() and not (rules_only and (is_index or header == texts.SPACE_BRIEF_STRAY_TOPICS_HEADER))
        ]
        if not kept:
            return "", {}, {}, fingerprint
        if rules_only:
            note = texts.SPACE_BRIEF_RULES_NOTE
        else:
            raw_note = texts.SPACE_BRIEF_NOTE
            if stray_mode:
                raw_note = raw_note.replace(
                    "this project's are in projects/{project} there",
                    f"stray topics are in strays/<topic> there; current topic is strays/{resolved_topic}",
                )
            note = raw_note.format(root=str(paths.root), project=name)
            if global_call_dates or project_call_dates:
                note = f"{note}{texts.SPACE_BRIEF_CALL_AUDIT_HINT}"

        def _usage_boosted_lines(raw_text: str, usage: dict[str, dict[str, Any]]) -> list[str]:
            """Promote frequently read evergreen entries within each contiguous link block, preserving headings."""
            raw_lines = raw_text.split("\n")
            if not usage:
                return raw_lines
            out: list[str] = []
            block: list[tuple[int, float, int, str]] = []

            def flush_block() -> None:
                if not block:
                    return
                if any(item[0] > 0 for item in block):
                    block.sort(key=lambda item: (item[0] > 0, item[0], item[1], -item[2]), reverse=True)
                out.extend(item[3] for item in block)
                block.clear()

            for idx, line in enumerate(raw_lines):
                match = link_re.search(line)
                if match:
                    stats = usage.get(match.group(1))
                    reads = int(stats.get("reads") or 0) if stats else 0
                    last_at = float(stats.get("last_read_at") or 0.0) if stats else 0.0
                    block.append((reads, last_at, idx, line))
                else:
                    flush_block()
                    out.append(line)
            flush_block()
            return out

        def _budget_split_global(raw_text: str, total_cap: int, usage: dict[str, dict[str, Any]]) -> tuple[str, int, int]:
            """Split global index between lessons (300) and project pointers (200), borrowing unused room."""
            boosted = "\n".join(_usage_boosted_lines(raw_text, usage)) if usage else raw_text
            lesson_lines, pointer_lines = self._split_global_index(boosted, link_re)
            total_entries = sum(1 for item in boosted.split("\n") if link_re.search(item))
            if not lesson_lines or not pointer_lines:
                lines, _dropped = take_lines_within_token_budget(boosted.split("\n"), total_cap)
                joined = "\n".join(lines)
                return joined, sum(1 for item in lines if link_re.search(item)), total_entries
            # Reserve 300 for global lessons and 200 for project pointers (scaled if total_cap shrinks),
            # reserving 1 token for the newline separator when both buckets are non-empty.
            sep_cost = 1 if total_cap > 0 else 0
            effective_cap = max(0, total_cap - sep_cost)
            scale = min(1.0, effective_cap / max(1, SPACE_BRIEF_GLOBAL_INDEX_MAX_TOKENS))
            lesson_cap = int(SPACE_BRIEF_GLOBAL_LESSONS_MAX_TOKENS * scale)
            pointer_cap = max(0, effective_cap - lesson_cap)
            taken_lessons, _d1 = take_lines_within_token_budget(lesson_lines, lesson_cap)
            taken_pointers, _d2 = take_lines_within_token_budget(pointer_lines, pointer_cap)
            used_lessons = count_tokens("\n".join(taken_lessons)) if taken_lessons else 0
            used_pointers = count_tokens("\n".join(taken_pointers)) if taken_pointers else 0
            # Borrow unused room if one bucket had fewer entries than its share.
            if len(taken_lessons) < len(lesson_lines) and used_pointers < pointer_cap:
                borrow_cap = total_cap if not taken_pointers else max(0, effective_cap - used_pointers)
                taken_lessons, _ = take_lines_within_token_budget(lesson_lines, borrow_cap)
            elif len(taken_pointers) < len(pointer_lines) and used_lessons < lesson_cap:
                borrow_cap = total_cap if not taken_lessons else max(0, effective_cap - used_lessons)
                taken_pointers, _ = take_lines_within_token_budget(pointer_lines, borrow_cap)
            combined_lines = [*taken_lessons, *taken_pointers]
            # Guarantee combined tokens never exceed total_cap (e.g. under no-tiktoken fallback or boundary merges).
            while combined_lines and count_tokens("\n".join(combined_lines)) > total_cap:
                if len(taken_lessons) >= len(taken_pointers) and taken_lessons:
                    taken_lessons.pop()
                elif taken_pointers:
                    taken_pointers.pop()
                else:
                    taken_lessons.pop()
                combined_lines = [*taken_lessons, *taken_pointers]
            joined = "\n".join(combined_lines)
            return joined, sum(1 for item in combined_lines if link_re.search(item)), total_entries

        # An index has no cap on its length, and counting its tokens takes as long
        # as it is long: every text is counted once, and not on the event loop.
        sizes = [count_tokens(text) for _header, text, _cap, _is_index, _usage, _scope, _sg in kept]
        shown = list(sizes)
        shown_part_ids: dict[int, set[str]] = {}

        def part(position: int, cap: int) -> str:
            header, text, _cap, is_index, usage, _scope, split_global = kept[position]
            if is_index and split_global and sizes[position] > cap:
                text, shown_entries, total_entries = _budget_split_global(text, cap, usage)
                cut_note = texts.SPACE_BRIEF_CUT_NOTE
                if count_tokens(text) > cap:
                    text = ""
                    shown_entries = 0
                if shown_entries > 0 and total_entries > shown_entries:
                    cut_note = texts.SPACE_BRIEF_INDEX_CUT_NOTE.format(
                        shown=shown_entries, total=total_entries
                    )
                text = truncate_to_tokens(text, cap).rstrip()
                shown[position] = count_tokens(text)
                shown_part_ids[position] = {m.group(1) for m in link_re.finditer(text)}
                text = f"{text}\n{cut_note}".lstrip("\n")
                return f"{header}\n{text}"
            if is_index and usage:
                text = "\n".join(_usage_boosted_lines(text, usage))
            if sizes[position] > cap:
                cut_note = texts.SPACE_BRIEF_CUT_NOTE
                if is_index:
                    all_lines = text.split("\n")
                    total_entries = sum(1 for item in all_lines if link_re.search(item))
                    lines, _dropped = take_lines_within_token_budget(all_lines, cap)
                    text = "\n".join(lines)
                    if count_tokens(text) > cap:
                        text = ""
                        shown_entries = 0
                    else:
                        shown_entries = sum(1 for item in lines if link_re.search(item))
                    if shown_entries > 0 and total_entries > shown_entries:
                        cut_note = texts.SPACE_BRIEF_INDEX_CUT_NOTE.format(
                            shown=shown_entries, total=total_entries
                        )
                text = truncate_to_tokens(text, cap).rstrip()
                shown[position] = count_tokens(text)
                if is_index:
                    shown_part_ids[position] = {m.group(1) for m in link_re.finditer(text)}
                text = f"{text}\n{cut_note}".lstrip("\n")
            elif is_index:
                shown_part_ids[position] = {m.group(1) for m in link_re.finditer(text)}
            return f"{header}\n{text}"

        parts = [part(position, cap) for position, (_header, _text, cap, _is_index, _usage, _scope, _sg) in enumerate(kept)]

        def whole() -> str:
            return "\n\n".join([note, *parts])

        brief = whole()
        positions = list(reversed(range(len(kept))))
        indexes_first = [at for at in positions if kept[at][3]] + [at for at in positions if not kept[at][3]]
        for position in indexes_first:
            over = count_tokens(brief) - SPACE_BRIEF_MAX_TOKENS
            if over <= 0:
                break
            parts[position] = part(position, max(0, shown[position] - over - _BRIEF_CUT_ROOM))
            brief = whole()
        final_brief = truncate_to_tokens(brief, SPACE_BRIEF_MAX_TOKENS)
        # Compute each part's character span in ``brief`` and longest shared prefix
        # with ``final_brief`` so visibility is measured per layer using ``link_re``.
        part_spans: list[tuple[int, int]] = []
        cursor = len(note)
        for rendered_part in parts:
            cursor += 2
            start = cursor
            end = start + len(rendered_part)
            part_spans.append((start, end))
            cursor = end
        if final_brief == brief:
            kept_len = len(brief)
        else:
            limit = min(len(final_brief), len(brief))
            kept_len = 0
            while kept_len < limit and final_brief[kept_len] == brief[kept_len]:
                kept_len += 1
        shown_by_scope: dict[str | None, set[str]] = {}
        overflowed_by_scope: dict[str | None, set[str]] = {}
        for position, (_header, raw_text, _cap, is_index, _usage, scope, _sg) in enumerate(kept):
            if not is_index:
                continue
            all_ids = {m.group(1) for m in link_re.finditer(raw_text)}
            span_start, span_end = part_spans[position]
            visible_slice = brief[span_start : min(span_end, kept_len)] if kept_len > span_start else ""
            visible_ids = {m.group(1) for m in link_re.finditer(visible_slice)} & shown_part_ids.get(position, set())
            shown_by_scope[scope] = visible_ids
            overflowed_by_scope[scope] = all_ids - visible_ids
        return final_brief, shown_by_scope, overflowed_by_scope, fingerprint

    async def _brief_with_fingerprint_impl(
        self,
        project: str | None,
        *,
        topic: str | None = None,
        rules_only: bool = False,
        strict_io: bool = False,
    ) -> tuple[str, dict[str, Any] | None]:
        name = project or DEFAULT_PROJECT

        def archived_meanwhile() -> bool:
            return not is_stray_scope(name) and not self._paths().project_dir(name).is_dir()

        try:
            if await self._read(archived_meanwhile):
                await self._write(lambda: self._revive(name))
        except (OSError, ValueError):
            logger.warning("a project of the task agent space could not be brought back", exc_info=True)

        try:
            rendered, _shown, overflow, fingerprint = await self._read(
                lambda: self._compose_brief_blocking(project, topic=topic, rules_only=rules_only)
            )
            fp_with_overflow = {**fingerprint, "overflowed_by_scope": overflow}
            return rendered, fp_with_overflow
        except (OSError, ValueError):
            if strict_io:
                raise
            logger.warning("the task agent space could not be read for a task agent's instructions", exc_info=True)
            return "", None

    async def brief_with_fingerprint(
        self, project: str | None, *, topic: str | None = None, rules_only: bool = False
    ) -> tuple[str, dict[str, Any] | None]:
        """Return ``(brief_text, fingerprint)`` captured from the same consistent disk snapshot.

        Raises ``OSError`` when an existing rules file cannot be read so callers
        treat the brief as temporarily unavailable instead of empty; when an
        index file is temporarily unreadable, readable rules are still preserved
        with ``fingerprint["index_mark"] = None`` so the index retries later.
        """
        if "brief" in self.__dict__ or type(self).brief is not TaskAgentSpace.brief:
            # A patched or overridden ``brief`` cannot share one atomic snapshot with
            # ``brief_fingerprint()``, so omit the fingerprint rather than risking drift.
            rendered = await self.brief(project, rules_only=rules_only)
            return rendered, None
        return await self._brief_with_fingerprint_impl(project, topic=topic, rules_only=rules_only, strict_io=True)

    async def brief(self, project: str | None, *, topic: str | None = None, rules_only: bool = False) -> str:
        """Return what the space adds to a task agent's instructions; empty when it holds nothing.

        The rules and the index of the space, then those of the commission's
        project (or matched stray topic plus stray topics index), each within
        its own cap. The entries are not included: the task agent reads the
        ones it needs.

        ``rules_only``: the rules and neither index, for a session that is
        to go by nothing noted before (a preset with ``memory: none``).
        The rules are the user's word to every task agent, not something
        remembered: no preset is opened without them.
        """
        rendered, _fp = await self._brief_with_fingerprint_impl(project, topic=topic, rules_only=rules_only, strict_io=False)
        return rendered

    async def prefetch_overflow(
        self,
        project: str | None,
        query: str,
        *,
        topic: str | None = None,
        exclude_ids: Iterable[str] = (),
        overflowed_by_scope: dict[str | None, Iterable[str]] | None = None,
    ) -> tuple[str, list[str]]:
        """Return a zero-LLM lexical prefetch block for relevant active entries outside the brief index window.

        Only active entries that were listed in the layer index and actually
        overflowed the rendered brief's index windows (accounting for
        usage-based promotion and total brief shrinkage) are candidates. When
        ``overflowed_by_scope`` is supplied from the brief delivered to the
        session, those exact overflow sets are used instead of recomputing from
        newer usage stats. Returns ``(rendered_text, prefetched_keys)`` where
        each key is ``"<scope>:<entry_id>"`` for session-level dedup.
        """
        from config.nekopower_settings import (
            SPACE_PREFETCH_ENTRY_MAX_TOKENS,
            SPACE_PREFETCH_MAX_ENTRIES,
            SPACE_PREFETCH_MIN_SIMILARITY,
            SPACE_PREFETCH_TOTAL_MAX_TOKENS,
        )
        from config.prompts import prompts_nekopower_space as texts
        from nekopower.host.selection import score_overflow_entries
        from utils.tokenize import count_tokens, truncate_to_tokens

        text_query = str(query or "").strip()
        if not text_query:
            return "", []
        if project is None or is_stray_scope(project):
            resolved_topic = (
                normalize_topic_slug(topic)
                if topic
                else (parse_stray_topic(project) or DEFAULT_STRAY_TOPIC)
            )
            name = stray_scope(resolved_topic)
        else:
            name = project
        excluded = set(exclude_ids)

        def collect() -> tuple[str, list[str], list[str], dict[str, tuple[int, str, str, str]]]:
            paths = self._paths()
            if overflowed_by_scope is not None:
                overflow_map: dict[str | None, set[str]] = {
                    scope: set(ids) for scope, ids in overflowed_by_scope.items()
                }
            else:
                _brief_text, _shown_by_scope, overflow_map, _fp = self._compose_brief_blocking(
                    project, topic=topic, rules_only=False
                )
            raw_candidates: list[tuple[str, Path, str | None, Entry, str, int]] = []
            for scope_project in (None, name):
                overflow_ids = overflow_map.get(scope_project)
                if not overflow_ids and scope_project == stray_scope(DEFAULT_STRAY_TOPIC):
                    overflow_ids = overflow_map.get(DEFAULT_PROJECT)
                if not overflow_ids:
                    # Entire index fits in the rendered system prompt brief; nothing overflowed.
                    continue
                mem_dir = paths.memory_dir(scope_project)
                scope_key = self._usage_key(scope_project)
                for entry_id in sorted(overflow_ids):
                    dedup_key = f"{scope_key}:{entry_id}"
                    if dedup_key in excluded or entry_id in excluded:
                        continue
                    try:
                        safe_id = safe_segment(entry_id)
                    except ValueError:
                        continue
                    path = mem_dir / f"{safe_id}.md"
                    gen_before = self._usage_gen.get((self._usage_key(scope_project), path.stem), 0)
                    raw_text = self._read_text(path)
                    if raw_text is None:
                        continue
                    document = _parse_document(raw_text)
                    try:
                        modified = path.stat().st_mtime
                    except OSError:
                        modified = self._clock()
                    entry = self._entry_of(document, path.stem, scope_project, modified, with_content=True)
                    if entry.status != ENTRY_ACTIVE:
                        continue
                    raw_candidates.append((dedup_key, path, scope_project, entry, raw_text, gen_before))
            if not raw_candidates:
                return "", [], [], {}
            scores = score_overflow_entries(
                text_query,
                [(item[3].title, item[3].description) for item in raw_candidates],
                min_coverage=SPACE_PREFETCH_MIN_SIMILARITY,
            )
            candidates: list[tuple[float, str, Path, str | None, Entry, str, int]] = [
                (score, dedup_key, path, scope_project, entry, raw_text, gen_before)
                for score, (dedup_key, path, scope_project, entry, raw_text, gen_before) in zip(
                    scores, raw_candidates, strict=True
                )
                if score > 0.0
            ]
            if not candidates:
                return "", [], [], {}
            candidates.sort(key=lambda item: (item[0], item[4].updated), reverse=True)
            blocks: list[str] = []
            picked_keys: list[str] = []
            picked_paths: list[str] = []
            picked_tokens: dict[str, tuple[int, str, str, str]] = {}
            has_call_audit = False
            call_audit_hint_cost = count_tokens(texts.SPACE_BRIEF_CALL_AUDIT_HINT) + 2
            wrapper_overhead = (
                count_tokens(texts.SPACE_PREFETCH_OPEN)
                + count_tokens(texts.SPACE_PREFETCH_HEADER)
                + count_tokens(texts.SPACE_PREFETCH_CLOSE)
                + 4
            )
            used = wrapper_overhead

            def sanitize_prefetch_tags(text: str) -> str:
                return re.sub(r"<(/?)space_prefetch>", r"&lt;\1space_prefetch&gt;", text, flags=re.IGNORECASE)

            def sanitize_prefetch_body(text: str) -> str:
                escaped = sanitize_prefetch_tags(text)
                return re.sub(r"(?m)^(?=-\s*\[)", "  ", escaped)

            for _score, dedup_key, path, scope_project, full_entry, raw_text, gen_before in candidates:
                if len(picked_keys) >= SPACE_PREFETCH_MAX_ENTRIES:
                    break
                is_call_audit = (
                    full_entry.confidence != VERIFIED
                    and full_entry.evidence_kind == EVIDENCE_KIND_CALL_AUDIT
                )
                body = full_entry.content.strip()
                preview = truncate_to_tokens(body, SPACE_PREFETCH_ENTRY_MAX_TOKENS)
                if len(preview) < len(body):
                    preview = f"{preview.rstrip()}\n{texts.SPACE_PREFETCH_TRUNCATED_NOTE.format(path=path)}"
                safe_title = (
                    sanitize_prefetch_tags(full_entry.title)
                    .replace("\r", " ")
                    .replace("\n", " ")
                    .replace("[", "(")
                    .replace("]", ")")
                )
                safe_preview = sanitize_prefetch_body(preview)
                tag_suffix = ""
                if is_call_audit:
                    tag_date = full_entry.call_verified_at or full_entry.updated or "unverified"
                    tag_suffix = f" {texts.SPACE_BRIEF_CALL_AUDIT_TAG.format(date=tag_date)}"
                block = f"- [{safe_title}] ({path}, updated {full_entry.updated}){tag_suffix}:\n{safe_preview}"
                cost = count_tokens(block) + 2
                extra_hint = call_audit_hint_cost if (is_call_audit and not has_call_audit) else 0
                if used + cost + extra_hint > SPACE_PREFETCH_TOTAL_MAX_TOKENS:
                    continue
                used += cost + extra_hint
                if is_call_audit:
                    has_call_audit = True
                blocks.append(block)
                picked_keys.append(dedup_key)
                path_str = str(path)
                picked_paths.append(path_str)
                picked_tokens[path_str] = self._entry_read_identity_from_text(
                    scope_project, path.stem, raw_text, gen=gen_before
                )
            if not blocks:
                return "", [], [], {}
            parts = [texts.SPACE_PREFETCH_HEADER]
            if has_call_audit:
                parts.append(texts.SPACE_BRIEF_CALL_AUDIT_HINT)
            parts.extend(blocks)
            body_text = "\n\n".join(parts)
            return (
                f"{texts.SPACE_PREFETCH_OPEN}\n{body_text}\n{texts.SPACE_PREFETCH_CLOSE}",
                picked_keys,
                picked_paths,
                picked_tokens,
            )

        try:
            rendered, picked_keys, picked_paths, picked_tokens = await self._read(collect)
        except (OSError, ValueError):
            return "", []
        if picked_paths:
            await self.record_prefetches(picked_paths, expected_tokens=picked_tokens)
        return rendered, picked_keys

    async def contains(self, path: str) -> bool:
        """Whether a path lies inside the space, links resolved."""
        from nekopower.runtime.permissions import is_inside

        def work() -> bool:
            return is_inside(Path(path), self._paths().root)

        try:
            return await self._read(work)
        except (OSError, ValueError):
            return False

    async def named_in(self, command: str) -> bool:
        """Whether a shell command points at the space: the path of its directory occurs in it.

        The path as it is configured and as it resolves, with either kind
        of slash, single or doubled, in any case, and as a shell from the
        Unix world writes a Windows drive (``/d/...``). What is to be kept
        from commands is the files task agents keep for good, not a word:
        a command that only mentions the name of the directory is not
        one, as the name occurs in the sources of the application, which a
        task agent may well be working on.

        A path with steps that lead nowhere in it is seen as well: ``/./``,
        and ``/name/..``, which is read as the path without the two. So is
        one written from the home directory when the space is below it:
        ``~/...``, ``$HOME/...``, ``%USERPROFILE%``, as a shell or
        PowerShell writes it. That is how a command is most likely to
        write a path below the user's own directory.

        Not seen: a path relative to where the command runs, one that is
        put together from other variables or from wildcards, one whose
        spaces are escaped, a directory above the space. Those are left to
        whoever approves commands; there is no sandbox.
        """

        def plain(text: str) -> str:
            return re.sub(r"/+", "/", text.replace("\\", "/")).casefold()

        def straight(text: str) -> str:
            # Without the steps that lead nowhere. Read off the text alone:
            # where a link is one of the names this is another place than
            # the real one, and the worst of that is a question too many.
            text = _STEP_IN_PLACE.sub("", text)
            for _step in range(_STEPS_BACK_MAX):
                shorter = _STEP_BACK.sub("", text, count=1)
                if shorter == text:
                    break
                text = shorter
            return text

        def from_home(place: Path) -> set[str]:
            # The place as it is written from the home directory, when it is below it.
            forms: set[str] = set()
            try:
                homes = {Path.home(), Path.home().resolve()}
            except (OSError, RuntimeError):
                return forms
            for home in homes:
                try:
                    below = place.relative_to(home).as_posix()
                except ValueError:
                    continue
                if below in ("", "."):
                    continue
                forms.update(plain(f"{name}/{below}").rstrip("/") for name in _HOME_NAMES)
            return forms

        def work() -> bool:
            root = self._paths().root
            places = {root}
            try:
                places.add(root.resolve())
            except OSError:
                # Not to be resolved (its drive is gone, say): the path as
                # it is configured is still looked for.
                pass
            said = plain(command)
            # Without its quotation marks as well: they are put round a part
            # of a path as often as round all of it (``"$HOME"/...``), and
            # the shell reads the path the same. A path that is in single
            # ones is not put together by the shell; taken for one that is,
            # it is asked about once too often.
            # Made plain once more: where a mark stood between two slashes
            # they are doubled now.
            bare = plain(said.replace('"', "").replace("'", ""))
            # As it was written, and as it reads without steps that lead nowhere.
            texts = {said, straight(said), bare, straight(bare)}
            for place in places:
                written = plain(str(place)).rstrip("/")
                for form in {written, straight(written), *from_home(place)}:
                    if not form:
                        continue
                    if any(form in text for text in texts):
                        return True
                    if len(form) > 2 and form[1] == ":" and form[0].isalpha():
                        if any(f"/{form[0]}{form[2:]}" in text for text in texts):
                            return True
            return False

        try:
            return await self._read(work)
        except (OSError, ValueError):
            return False
