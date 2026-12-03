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

"""Entry and index tidying mixin for ``TaskAgentSpace``.

Method-only mixin: every instance attribute is initialized in
``TaskAgentSpace.__init__`` (``nekopower.host.space.manager``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from nekopower.host.paths import (
    DEFAULT_PROJECT,
    DEFAULT_STRAY_TOPIC,
    STRAY_LAYER_SENTINEL,
    safe_segment,
    stray_scope,
)

from .models import (
    logger,
    VERIFIED,
    INFERRED,
    ENTRY_ACTIVE,
    ENTRY_PENDING,
    ENTRY_EXPIRED,
    EVIDENCE_KIND_CALL_AUDIT,
    _OUTDATED,
    _SUPERSEDED_BY,
    _RULE_CONFLICT,
    _RULES_HANDLE,
    redact,
    Entry,
    _Document,
    _Known,
    _LineNotAdded,
    _NotMade,
    Layer,
    _LineToPut,
)
from .markdown import (
    _one_line,
    _plain_lines,
    _parse_document,
    _render_document,
    _date,
    _normal,
    _text_mark,
    _digest,
    _days_of,
    _status_of,
    _seen_in,
    _listed,
    _seen_in,
    _points_at,
    _with_line_first,
    _lines_as_text,
    _said_already,
    _index_marks,
    _index_line,
    _said_mark,
    _added_to,
    _as_words,
    _link_title,
    _a_relative_time,
)
from .evidence import _gone_for_good, _keep_known

# Late-binding read point for symbols that tests rebind on
# ``nekopower.host.space`` via ``monkeypatch.setattr`` / ``patch``. Do NOT
# from-import those names here: a from-import snapshots the value at
# import time and the facade patch would silently miss this module.
from nekopower.host import space as _space_facade


class TidyMixin:
    """Layer inspection, duplicate merging, index relining, and outdated-entry tidying methods."""

    # -- tidying with a model --------------------------------------------

    @staticmethod
    def _layer_entry_loc(project: str | None, entry_id: str) -> tuple[str | None, str]:
        """Resolve ``(project, entry_id)`` into ``(storage_scope, file_stem)``.

        Inside the consolidated virtual stray layer (``STRAY_LAYER_SENTINEL``),
        ``_general`` entries keep bare ``<stem>`` ids while named topic entries
        carry ``<topic>:<stem>`` so all stray topics share one consolidation
        LLM call without losing topic isolation.
        """
        if project == STRAY_LAYER_SENTINEL:
            if ":" in entry_id:
                topic, stem = entry_id.split(":", 1)
            else:
                topic, stem = DEFAULT_STRAY_TOPIC, entry_id
            try:
                safe_segment(topic, "topic")
                safe_segment(stem, "entry id")
            except ValueError as exc:
                raise _NotMade(f"invalid stray entry id {entry_id}") from exc
            return stray_scope(topic), stem
        try:
            safe_segment(entry_id, "entry id")
        except ValueError as exc:
            raise _NotMade(f"invalid entry id {entry_id}") from exc
        return project, entry_id

    async def tidy_layers(self) -> list[str | None]:
        """Return the layers tidying looks over: global (None), one consolidated stray layer, then active projects."""

        def work() -> list[str | None]:
            layers: list[str | None] = [None]
            if self._active_stray_topics():
                layers.append(STRAY_LAYER_SENTINEL)
            layers.extend(project.name for project in self._active_projects() if project.name != DEFAULT_PROJECT)
            return layers

        return await self._read(work)

    def _layer_rules_text(self, project: str | None) -> str:
        """Return authoritative user rules visible to ``project`` (global + project/topic AGENTS.md). Blocking.

        When the consolidated stray layer contains multiple active topics, only
        global rules are exposed so one topic's ``AGENTS.md`` can never be misapplied
        to entries in another topic within the same consolidation pass.
        """
        paths = self._paths()
        parts: list[str] = []
        global_rules = self._text_to_change(paths.rules(None)).strip()
        if global_rules:
            parts.append(f"Global rules (AGENTS.md):\n{global_rules}")
        if project == STRAY_LAYER_SENTINEL:
            active_topics = self._active_stray_topics()
            if len(active_topics) == 1:
                only_topic = active_topics[0]
                topic_rules = self._text_to_change(paths.rules(stray_scope(only_topic))).strip()
                if topic_rules:
                    parts.append(
                        f"Topic {only_topic} rules (AGENTS.md — applies ONLY to topic {only_topic}):\n{topic_rules}"
                    )
        elif project is not None:
            from nekopower.host.paths import parse_stray_topic

            stray_topic = parse_stray_topic(project)
            project_rules = self._text_to_change(paths.rules(project)).strip()
            if project_rules:
                if stray_topic is not None:
                    parts.append(
                        f"Topic {stray_topic} rules (AGENTS.md — applies ONLY to topic {stray_topic}):\n{project_rules}"
                    )
                else:
                    parts.append(f"Project {project} rules (AGENTS.md):\n{project_rules}")
        return "\n\n".join(parts)

    def _has_applicable_rules_for_scope(self, project: str | None, entry_scope: str | None) -> bool:
        """Return whether authoritative user rules exist that apply to ``entry_scope``. Blocking."""
        paths = self._paths()
        if self._text_to_change(paths.rules(None)).strip():
            return True
        if project == STRAY_LAYER_SENTINEL:
            active_topics = self._active_stray_topics()
            if len(active_topics) == 1:
                return bool(self._text_to_change(paths.rules(entry_scope)).strip())
            return False
        if project is not None:
            return bool(self._text_to_change(paths.rules(project)).strip())
        return False

    async def read_layer(self, project: str | None) -> Layer:
        """Return the entries of a layer as tidying reads them; see ``Layer``."""

        def work() -> Layer:
            from dataclasses import replace as _replace

            entries: list[Entry] = []
            made: set[str] = set()
            marks: dict[str, str] = {}
            said: dict[str, str] = {}
            merged_usage: dict[str, dict[str, Any]] = {}
            if project == STRAY_LAYER_SENTINEL:
                scope_specs: list[tuple[str | None, str | None]] = [
                    (stray_scope(topic), topic) for topic in self._active_stray_topics()
                ]
            else:
                scope_specs = [(project, None)]
            for scope, topic in scope_specs:
                directory = self._paths().memory_dir(scope)
                try:
                    files = sorted(item for item in directory.iterdir() if item.suffix == ".md" and item.is_file())
                except OSError:
                    files = []
                loaded: list[tuple[Path, str]] = []
                raw_by_id: dict[str, str] = {}
                for path in files:
                    text = self._read_text(path)
                    if text is None:
                        continue
                    loaded.append((path, text))
                    raw_by_id[path.stem] = text
                usage = self._usage_for_layer(scope, raw_by_id=raw_by_id)
                for path, text in loaded:
                    document = _parse_document(text)
                    try:
                        modified = path.stat().st_mtime
                    except OSError:
                        modified = self._clock()
                    entry = self._entry_of(document, path.stem, scope, modified, with_content=True)
                    if topic is not None:
                        layer_id = path.stem if topic == DEFAULT_STRAY_TOPIC else f"{topic}:{path.stem}"
                        entry = _replace(entry, id=layer_id, topic=topic)
                    else:
                        layer_id = path.stem
                    stats = usage.get(path.stem)
                    if stats:
                        stored_id = stats.get("identity")
                        if not stored_id or stored_id == self._entry_usage_tag(text):
                            entry = _replace(
                                entry,
                                reads=int(stats.get("reads") or 0),
                                last_read_at=float(stats.get("last_read_at") or 0.0),
                            )
                            merged_usage[layer_id] = stats
                    entries.append(entry)
                    marks[layer_id] = _text_mark(text)
                    said[layer_id] = _said_mark(document)
                    if _listed(document, "texts"):
                        made.add(layer_id)
            rules_text = self._layer_rules_text(project)
            rules_mark = _text_mark(rules_text) if rules_text else ""
            return Layer(project, tuple(entries), frozenset(made), marks, said, rules_text, rules_mark, merged_usage)

        return await self._read(work)

    async def tidy_entries(
        self,
        project: str | None,
        operation: dict[str, Any],
        marks: dict[str, str],
        *,
        rules_mark: str = "",
    ) -> tuple[str, dict[str, str | None]]:
        """Make one change a model asked for when it looked over a layer, if it holds. Returns what became of it.

        ``operation`` names entries by their ids, and is one of:

        * ``{"op": "merge", "from": a, "into": b}``: the texts of ``a`` go
          into ``b``, each as the section it was, and ``a`` goes. A pending
          one goes into one in effect whichever way round they are named,
          and is seen by everyone who saw either. Two pending ones become
          one, which takes effect when as many commissions as
          ``SPACE_SEEN_TO_TAKE_EFFECT`` have seen it by then: a guess that
          another commission filed in other words is found a second time.
        * ``{"op": "outdated", "entry": a, "by": b, "why": ...}``: ``a`` is
          expired, for good: it does not come back when the files it rests
          on are there, only when it is filed again. ``b`` is an entry in
          effect, written no earlier than ``a``.
        * ``{"op": "retitle", "entry": a, "apart_from": b, "title": ...}``:
          ``a`` is called otherwise, by its title with words of its own
          added, which no other entry of the layer is called.
        * ``{"op": "date", "entry": a, "old": ..., "new": ...}``: words
          that say a relative time and stand in ``a`` once are replaced
          by a date.

        Every change is checked first, under the lock on the space's
        writes: the entries it names are there, still say all they said
        when the model was shown them (``marks``, ``Layer.marks``), are the
        host's own (the user's are never changed), and have not expired.
        Nothing is removed for good: an entry that goes into another has
        its texts there, and one that is out of date stays a file. Nothing
        is remembered as removed by the user either. Returns ``made`` and
        the new marks of the entries it changed (None for one that went),
        or why it was not made and nothing.
        """

        def work(allowed: bool) -> tuple[str, dict[str, str | None]]:
            outcome, written = make(allowed)
            # A guess a merge left unsettled, changed again by tidying as
            # the merge wrote it, is settled by what this change wrote. One
            # the user saved meanwhile stays tied to what the merge wrote.
            for entry_id, mark in written.items():
                key = (project, entry_id)
                if mark is not None and key in self._unsettled and self._unsettled[key] == marks.get(entry_id):
                    self._unsettled[key] = mark
            return outcome, written

        def make(allowed: bool) -> tuple[str, dict[str, str | None]]:
            kind = operation.get("op")
            try:
                if kind == "merge":
                    return self._tidy_merge(project, str(operation["from"]), str(operation["into"]), marks, allowed)
                if kind == "outdated":
                    return self._tidy_outdated(
                        project,
                        str(operation["entry"]),
                        str(operation["by"]),
                        operation.get("why"),
                        marks,
                        by_rules=bool(operation.get("by_rules")),
                        rules_mark=rules_mark,
                    )
                if kind == "flag_rule_conflict":
                    return self._tidy_flag_rule_conflict(
                        project,
                        str(operation["entry"]),
                        operation.get("why"),
                        marks,
                        rules_mark=rules_mark,
                    )
                if kind == "drop_section":
                    return self._tidy_drop_section(
                        project,
                        str(operation["entry"]),
                        operation.get("section_date"),
                        operation.get("by_date"),
                        marks,
                    )
                if kind == "retitle":
                    return self._tidy_retitle(
                        project, str(operation["entry"]), str(operation["apart_from"]), operation.get("title"), marks
                    )
                if kind == "date":
                    return self._tidy_date(project, str(operation["entry"]), operation.get("old"), operation.get("new"), marks)
            except (KeyError, ValueError) as exc:
                return f"not a change that can be made ({type(exc).__name__})", {}
            except _NotMade as exc:
                return str(exc), {}
            return "not a change that can be made", {}

        return await self._write_judged(work)

    def _tidy_read(
        self, project: str | None, entry_id: str, marks: dict[str, str]
    ) -> tuple[tuple[int, int] | None, _Document, Entry]:
        """Read an entry a change names: what the file was, what it says, and what it is. Raises ``_NotMade``.

        When it is not there, says something else than when the model
        was shown it, or is one the user wrote.
        """
        scope, stem = self._layer_entry_loc(project, entry_id)
        path = self._paths().memory_dir(scope) / f"{stem}.md"
        before = self._signature(path)
        text = self._read_text(path)
        if text is None:
            raise _NotMade(f"{entry_id} is not there")
        if marks.get(entry_id) != _text_mark(text):
            raise _NotMade(f"{entry_id} changed since it was looked over")
        document = _parse_document(text)
        if not _listed(document, "texts"):
            raise _NotMade(f"{entry_id} was written by the user")
        try:
            modified = path.stat().st_mtime
        except OSError:
            modified = self._clock()
        return before, document, self._entry_of(document, path.stem, scope, modified, with_content=True)

    def _edit_as_shown(self, path: Path, mark: str, change: Callable[[_Document], None]) -> str:
        """Change an entry by a function of it, only while all its file says is ``mark``. Returns the mark of what it says then.

        For tidying, which changes an entry only as the model was shown it.
        Raises ``_NotMade``, with nothing written, when it says anything
        else as it is read to be written (the user saved it meanwhile, or
        another commission filed into it). What is returned is the mark of
        what was written, not of the file read again afterwards: the next
        change of the same round goes by it, and the user may have saved the
        file by then.
        """
        written: list[str] = []

        def edit(text: str) -> str:
            written.clear()
            if _text_mark(text) != mark:
                return text
            document = _parse_document(text)
            change(document)
            result = _render_document(document)
            written.append(_text_mark(result))
            return result

        self._edit_text(path, edit)
        if not written:
            raise _NotMade(f"{path.stem} changed since it was looked over")
        return written[0]

    def _tidy_merge(
        self, project: str | None, source_id: str, target_id: str, marks: dict[str, str], allowed: bool
    ) -> tuple[str, dict[str, str | None]]:
        """Put the texts of one entry into another and have the first go; see ``tidy_entries``."""
        if source_id == target_id:
            raise _NotMade("an entry is not merged into itself")
        paths = self._paths()
        source_scope, _source_stem = self._layer_entry_loc(project, source_id)
        target_scope, _target_stem = self._layer_entry_loc(project, target_id)
        if project == STRAY_LAYER_SENTINEL and source_scope != target_scope:
            raise _NotMade("entries in different stray topics are not merged")
        layer_scope = source_scope
        source_read = self._tidy_read(project, source_id, marks)
        target_read = self._tidy_read(project, target_id, marks)
        if project == STRAY_LAYER_SENTINEL and source_read[2].topic != target_read[2].topic:
            raise _NotMade("entries in different stray topics are not merged")
        if ENTRY_EXPIRED in (source_read[2].status, target_read[2].status):
            raise _NotMade("an entry that expired is not merged")
        if source_read[2].tainted or target_read[2].tainted:
            raise _NotMade("a tainted pending entry is not merged")
        source_key, target_key = source_id, target_id
        if source_read[2].status == ENTRY_ACTIVE and target_read[2].status == ENTRY_PENDING:
            # A guess goes into what is in effect, whichever way round they were named.
            source_read, target_read = target_read, source_read
            source_key, target_key = target_key, source_key
        elif source_read[2].status == target_read[2].status and source_read[2].created < target_read[2].created:
            # Two of a state: the later goes into the older, which keeps the
            # day it was made on (the one its first text is read by), however
            # they were named. The other way round that day would move back,
            # and "yesterday" in its text would mean another day.
            source_read, target_read = target_read, source_read
            source_key, target_key = target_key, source_key
        before, said, source = source_read
        _target_before, holds, target = target_read
        if source.status == ENTRY_PENDING and target.status == ENTRY_ACTIVE:
            return "made", self._tidy_count_in(
                layer_scope, source, target, marks, pending_key=source_key, into_key=target_key
            )
        parts = self._whole_texts(said)
        if not parts:
            raise _NotMade(f"what {source.id} says cannot be moved whole")
        days = _days_of(said)
        if not self._fits_into(holds, said, source.updated):
            raise _NotMade(f"{target.id} would say too much with what {source.id} says")
        # Both in effect, or both pending.
        from config.nekopower_settings import SPACE_SEEN_TO_TAKE_EFFECT

        pending = target.status == ENTRY_PENDING
        rested, untold = _space_facade._recorded(source.evidence, source.evidence_outside, allowed)
        either_permanent = not pending and (
            (source.status == ENTRY_ACTIVE and source.evidence_kind != EVIDENCE_KIND_CALL_AUDIT)
            or (target.status == ENTRY_ACTIVE and target.evidence_kind != EVIDENCE_KIND_CALL_AUDIT)
        )
        target_seen_by = target.seen_by or target.sources
        source_seen_by = source.seen_by or source.sources
        new_witnesses = [obs for obs in dict.fromkeys(source_seen_by) if obs and obs not in target_seen_by]
        combined_seen = max(target.seen + len(new_witnesses), source.seen)
        promote_permanent = either_permanent or (not pending and combined_seen >= SPACE_SEEN_TO_TAKE_EFFECT)
        if promote_permanent:
            best_call_ev = ""
            best_call_at = ""
            best_call_ts: float | None = None
        else:
            best_call_ev = source.call_evidence
            best_call_at = source.call_verified_at
            best_call_ts = source.call_verified_ts
            if target.call_evidence and (
                not best_call_ev
                or (target.call_verified_ts or 0.0, target.call_verified_at or "")
                > (best_call_ts or 0.0, best_call_at or "")
            ):
                best_call_ev = target.call_evidence
                best_call_at = target.call_verified_at
                best_call_ts = target.call_verified_ts
        carried = _Known(
            confidence=source.confidence,
            evidence=tuple(rested),
            untold=tuple(untold),
            outside=source.evidence_outside,
            # Who saw it, as an entry counts them: one that names nobody
            # was seen by the commissions it came from, unless it waits.
            seen_before=source.seen_by if pending else (source.seen_by or source.sources),
            sources_before=source.sources,
            noted=source.noted,
            call_evidence=best_call_ev,
            call_verified_at=best_call_at,
            call_verified_ts=best_call_ts,
            call_vouched=bool(best_call_ev),
            clear_call_audit=promote_permanent,
        )
        into: Entry = target
        # Each text is written only into the entry as it was shown, or as
        # the text before left it; see ``_file_entry``.
        as_marked = [marks[target_key]]
        for part in parts:
            try:
                into, _how = self._file_entry(
                    layer_scope,
                    title=target.title,
                    content=part,
                    kind=target.type,
                    into=into,
                    known=carried,
                    pending=pending,
                    # The days of the two, not today: a guess waits from when
                    # it was last filed, and an entry in effect is no newer for
                    # being merged (``outdated`` goes by which one is newer).
                    dated=(source.created, source.updated),
                    allowed=allowed,
                    added_on=days.get(part),
                    as_marked=as_marked,
                )
            except _LineNotAdded as exc:
                into = exc.entry
                logger.warning("an entry tidying merged into could not be given its line in the index")
                self._line_to_put(project, target_key).missing = True
        # Its texts are in the other entry: it goes, unless the user saved it
        # since it was read. Its line first: should the file stay (held by
        # another program), it is an entry whose texts are in the other one,
        # which a later round merges again; a line that points at nothing
        # would stay for good.
        source_path = paths.memory_dir(layer_scope) / f"{source.id}.md"
        target_path = paths.memory_dir(layer_scope) / f"{target.id}.md"

        def as_merged() -> str | None:
            # The entry it went into, while it says what the merge wrote.
            # Saved meanwhile, perhaps without what was put into it, it is
            # None: this one stays, and a later round merges the two again
            # (a text there already is not added twice).
            text = self._read_text(target_path)
            return text if text is not None and _text_mark(text) == as_marked[0] else None

        merged = as_merged()
        if merged is None:
            raise _NotMade(f"{target.id} was saved as {source.id} was merged into it; {source.id} stays")
        if self._signature(source_path) == before:
            index, line_of = paths.index(layer_scope), f"{paths.MEMORY_DIR}/{source.id}.md"
            line = None
            if source.status == ENTRY_ACTIVE:
                # As the user may have worded it, to be put back as it was.
                line = self._index_remove(index, line_of, told=True)
            if as_merged() is None:
                # Saved as the line was taken out: looked at again right
                # before what holds the texts goes, and it stays with its line.
                if line is not None:
                    self._index_add(index, line, line_of)
                raise _NotMade(f"{target.id} was saved as {source.id} was merged into it; {source.id} stays")
            if not self._discard_as_read(source_path, before) and line is not None:
                # Saved by the user as its line was taken out: it stays, as
                # what they saved, with the line it had.
                self._index_add(index, line, line_of)
        else:
            logger.warning("an entry tidying merged into another was saved meanwhile; it stays as it is")
        if pending:
            # What it is by what the merge wrote, not by a reading back
            # that may have failed and left it as it was before.
            into = self._entry_of(_parse_document(merged), target.id, layer_scope, self._clock(), with_content=False)
            # Kept until it is settled: should it not be told now whether it
            # takes effect (an entry beside it cannot be read, or a file
            # cannot be written), a later round tries again, as long as it
            # says what the merge wrote (``settle_tidied``).
            self._unsettled[(project, target_key)] = as_marked[0]
            if self._tidy_confirm(layer_scope, into, allowed, as_marked, layer_key=(project, target_key)):
                del self._unsettled[(project, target_key)]
        return "made", {source_key: None, target_key: as_marked[0]}

    async def settle_tidied(self, project: str | None) -> int:
        """Finish in a layer what tidying could not: lines of its index, and merged guesses. Returns how many took effect.

        By every round of tidying, with no model. A line of the index that
        could not be written when tidying changed an entry is written now,
        where the index still says what it said then (one the user changed
        since is theirs). When tidying merged two guesses into one and could
        not tell then whether it takes effect (an entry beside it could not
        be read), it is tried again: as ``_tidy_confirm``, and only while
        the entry says just what the merge wrote. One the user saved since
        is not what was merged, and waits like any other guess.
        """

        def work(allowed: bool) -> int:
            for (layer, entry_id), put in list(self._relines.items()):
                if layer != project:
                    continue
                try:
                    scope, stem = self._layer_entry_loc(layer, entry_id)
                    done = self._put_line_right(scope, stem, put)
                except (OSError, _NotMade):
                    logger.warning("a line of the index tidying changed could not be written just now", exc_info=True)
                    continue
                if done:
                    del self._relines[(layer, entry_id)]
            took = 0
            for (layer, entry_id), mark in list(self._unsettled.items()):
                if layer != project:
                    continue
                try:
                    scope, stem = self._layer_entry_loc(layer, entry_id)
                except _NotMade:
                    del self._unsettled[(layer, entry_id)]
                    continue
                path = self._paths().memory_dir(scope) / f"{stem}.md"
                text = self._read_text(path)
                if text is None:
                    if _gone_for_good(path):
                        del self._unsettled[(layer, entry_id)]
                    # Else not to be read just now: tried again by a later round.
                    continue
                # What it is and what it says, from one reading. Saved by the
                # user since the merge, it is not what was merged, and
                # ``_confirm`` leaves it waiting (``as_marked``).
                entry = self._entry_of(_parse_document(text), stem, scope, self._clock(), with_content=False)
                as_marked = [mark]
                try:
                    if layer == STRAY_LAYER_SENTINEL:
                        settled = self._tidy_confirm(scope, entry, allowed, as_marked, layer_key=(layer, entry_id))
                    else:
                        settled = self._tidy_confirm(scope, entry, allowed, as_marked)
                except OSError:
                    # This one's trouble is not the next one's: tried again later.
                    logger.warning("a merged guess could not be settled just now", exc_info=True)
                    continue
                if settled:
                    del self._unsettled[(layer, entry_id)]
                    took += as_marked[0] != mark
            return took

        return await self._write_judged(work)

    def _line_to_put(self, project: str | None, entry_id: str) -> _LineToPut:
        """Return what is left to write into the line of an entry, to be added to; see ``settle_tidied``."""
        return self._relines.setdefault((project, entry_id), _LineToPut())

    def _put_line_right(self, project: str | None, entry_id: str, put: _LineToPut) -> bool:
        """Write into the line of an entry what tidying could not; see ``settle_tidied``. Returns whether nothing is left.

        By what the entry is called and says now, while it is in effect:
        tidying or the user may have changed it since. What the user wrote
        into the line stays (``_line_put_right``); a missing line is added.
        Should the entry say anything else once the line is written (saved
        meanwhile), what was written is the host's, and is put right again
        by a later round. Raises OSError when it cannot be yet.
        """
        paths = self._paths()
        path = paths.memory_dir(project) / f"{entry_id}.md"
        text = self._read_text(path)
        if text is None:
            if _gone_for_good(path):
                return True
            raise OSError(f"{entry_id} cannot be read just now")
        document = _parse_document(text)
        if _status_of(document) != ENTRY_ACTIVE:
            return True
        title, described = document.get("name") or entry_id, document.get("description")
        target = f"{paths.MEMORY_DIR}/{entry_id}.md"
        marks = _index_marks(target)

        # Of each text a try made: whether it put the description into the
        # line, and whether it added it.
        tried: dict[str, tuple[bool, bool]] = {}

        def change(index_text: str) -> str:
            lines = index_text.split("\n") if index_text else []
            for number, item in enumerate(lines):
                if _points_at(item, marks):
                    # It has a line, whoever added it: one the user takes
                    # out from here on is not added again.
                    put.missing = False
                    lines[number], hosts = _space_facade._line_put_right(item, target, title, described, put)
                    result = "\n".join(lines)
                    # Only a description it put: a title taken back leaves
                    # the user's description theirs.
                    tried[result] = (hosts, False)
                    return result
            if put.missing:
                result = _lines_as_text(_with_line_first(lines, _index_line(title, target, described)))
                tried[result] = (True, True)
                return result
            return index_text

        def wrote(index_text: str) -> None:
            # Told as it is written, whatever becomes of the tries after it:
            # what the host put into the line is the host's from here on.
            put_description, added = tried[index_text]
            if put_description:
                put.described.add(described)
            if added:
                put.missing = False

        self._edit_text(paths.index(project), change, wrote=wrote)
        # Saved meanwhile, the entry says something else: what it says now
        # is put into the line by a later round.
        return self._read_text(path) == text

    def _tidy_confirm(
        self,
        project: str | None,
        entry: Entry,
        allowed: bool,
        as_marked: list[str],
        *,
        layer_key: tuple[str | None, str] | None = None,
    ) -> bool:
        """Have a pending entry take effect where it is when enough commissions have seen it by now, or it was verified.

        Only while it says all the merge wrote into it (``as_marked``, as
        for ``_confirm``): saved by the user since, it is not what was
        merged, and waits on. Returns False when whether it takes effect
        cannot be told just now (an entry beside it cannot be read).
        """
        from config.nekopower_settings import SPACE_SEEN_TO_TAKE_EFFECT

        if entry.status != ENTRY_PENDING:
            return True
        if entry.seen < SPACE_SEEN_TO_TAKE_EFFECT and entry.confidence != VERIFIED:
            return True
        directory = self._paths().memory_dir(project)
        try:
            files = sorted(item for item in directory.iterdir() if item.suffix == ".md" and item.is_file())
        except OSError:
            return False
        for path in files:
            if path.stem == entry.id:
                continue
            text = self._read_text(path)
            if text is None:
                # It may be of the same title: that cannot be told just now.
                logger.info("a guess merged by tidying waits on: an entry beside it cannot be read")
                return False
            other = _parse_document(text)
            if _status_of(other) != ENTRY_PENDING and _normal(other.get("name") or path.stem) == _normal(entry.title):
                # One title is one entry, and a third entry, which the change
                # did not name, is not changed by it: the guess goes on
                # waiting, and takes effect when a note of its title is
                # filed (``_judged``). One that expired as well: filed
                # again, it comes back, and two entries of one title would
                # be in effect.
                logger.info("a guess merged by tidying waits on: another entry has its title")
                return True
        _entry, unlisted = self._confirm(project, entry, _Known(confidence=INFERRED), allowed, as_marked=as_marked)
        if unlisted is not None:
            logger.warning("an entry that took effect by tidying could not be given its line in the index")
            key_project, key_id = layer_key if layer_key is not None else (project, entry.id)
            self._line_to_put(key_project, key_id).missing = True
        return True

    def _tidy_count_in(
        self,
        project: str | None,
        pending: Entry,
        into: Entry,
        marks: dict[str, str],
        *,
        pending_key: str | None = None,
        into_key: str | None = None,
    ) -> dict[str, str | None]:
        """Have an entry in effect count the commissions that saw a guess saying the same, and the guess expire for it.

        The guess is found a second time: what it says, by the entry. Its
        text is not put into the entry, where it would be in effect with
        nobody having checked it: a guess may be what a page the task agent
        read told it, and that same text was before the model that judged
        the two the same. The guess stays a file, out of date because the
        entry says it (``outdated``, ``superseded_by``), and comes back
        only when it is filed again. Raises ``_NotMade`` when either
        changed since the model was shown them. Returns the marks of what
        both say then.
        """
        from config.nekopower_settings import SPACE_CONSOLIDATE_REASON_MAX_TOKENS, SPACE_SEEN_TO_TAKE_EFFECT

        directory = self._paths().memory_dir(project)
        today = _date(self._clock())
        p_key = pending_key or pending.id
        i_key = into_key or into.id

        def count(document: _Document) -> None:
            # Nobody new to count is no failure: the guess was its own commission's.
            # When the counted independent sightings reach the permanent-activation
            # threshold, clear any single-witness call_audit TTL markers so the
            # corroborated entry does not expire on its original call date.
            seen_by = _listed(document, "seen_by") or _listed(document, "sources")
            base_seen = _seen_in(document) if document.get("seen") else max(len(seen_by), 1)
            new_witnesses = [obs for obs in dict.fromkeys(pending.seen_by) if obs and obs not in seen_by]
            meets_threshold = (base_seen + len(new_witnesses)) >= SPACE_SEEN_TO_TAKE_EFFECT
            _keep_known(
                document,
                _Known(confidence="", seen_before=pending.seen_by, clear_call_audit=meets_threshold),
            )

        def expire(document: _Document) -> None:
            document.set("status", ENTRY_EXPIRED)
            document.set("expired", today)
            document.drop("notice")
            document.set(_OUTDATED, _space_facade._cut(_one_line(f"the same as {into.title}"), SPACE_CONSOLIDATE_REASON_MAX_TOKENS))
            document.set(_SUPERSEDED_BY, into.id)

        # The entry first: a commission is counted once however often it is
        # counted, so one that is counted and whose guess could not be
        # written then is done again by a later round; a guess that expired
        # first, and whose sighting could not be counted then, would be in
        # no round again.
        entry_mark = self._edit_as_shown(directory / f"{into.id}.md", marks[i_key], count)
        guess_mark = self._edit_as_shown(directory / f"{pending.id}.md", marks[p_key], expire)
        return {p_key: guess_mark, i_key: entry_mark}

    @staticmethod
    def _fits_into(holds: _Document, said: _Document, updated: str) -> bool:
        """Whether an entry that says ``holds`` stays within ``SPACE_CONSOLIDATE_MERGED_MAX_TOKENS`` once the texts of ``said`` go into it.

        Each text that is new to it with the section it gets, as
        ``_file_entry`` writes it. False when the texts of ``said``
        cannot be moved whole.
        """
        from config.nekopower_settings import SPACE_CONSOLIDATE_MERGED_MAX_TOKENS
        from utils.tokenize import count_tokens

        parts = _space_facade.TaskAgentSpace._whole_texts(said)
        if not parts:
            return False
        days = _days_of(said)
        added = [part for part in parts if not _said_already(holds, part)]
        size = count_tokens(holds.body.strip()) + sum(
            count_tokens(f"\n\n## {days.get(part) or updated}\n\n{part}") for part in added
        )
        return size <= SPACE_CONSOLIDATE_MERGED_MAX_TOKENS

    def _tidy_outdated(
        self,
        project: str | None,
        entry_id: str,
        by_id: str,
        why: Any,
        marks: dict[str, str],
        *,
        by_rules: bool = False,
        rules_mark: str = "",
    ) -> tuple[str, dict[str, str | None]]:
        """Have an entry expire because a newer one or authoritative user rules say otherwise; see ``tidy_entries``."""
        from config.nekopower_settings import SPACE_CONSOLIDATE_REASON_MAX_TOKENS

        is_rules = by_rules or (by_id == _RULES_HANDLE and bool(rules_mark) and by_id not in marks)
        if not is_rules and entry_id == by_id:
            raise _NotMade("an entry does not make itself out of date")
        paths = self._paths()
        entry_scope, _entry_stem = self._layer_entry_loc(project, entry_id)
        _before, _said, entry = self._tidy_read(project, entry_id, marks)
        if entry.status == ENTRY_EXPIRED:
            raise _NotMade(f"{entry.id} has expired already")
        today = _date(self._clock())

        if is_rules:
            expected_rules = rules_mark
            current_rules = self._layer_rules_text(project)
            if not expected_rules or not current_rules or _text_mark(current_rules) != expected_rules:
                raise _NotMade("user rules are missing or changed since the layer was looked over")
            if not self._has_applicable_rules_for_scope(project, entry_scope):
                raise _NotMade("no authoritative user rules apply to this topic")
            reason = _space_facade._cut(_one_line(redact(str(why or ""))), SPACE_CONSOLIDATE_REASON_MAX_TOKENS) or "contradicts user rules (AGENTS.md)"

            def change_by_rules(document: _Document) -> None:
                latest_rules = self._layer_rules_text(project)
                if not latest_rules or _text_mark(latest_rules) != expected_rules:
                    raise _NotMade("user rules changed since the layer was looked over")
                if not self._has_applicable_rules_for_scope(project, entry_scope):
                    raise _NotMade("no authoritative user rules apply to this topic")
                document.set("status", ENTRY_EXPIRED)
                document.set("expired", today)
                document.drop("notice")
                document.drop(_RULE_CONFLICT)
                document.set(_OUTDATED, reason)
                document.set(_SUPERSEDED_BY, _RULES_HANDLE)

            written = self._edit_as_shown(paths.memory_dir(entry_scope) / f"{entry.id}.md", marks[entry_id], change_by_rules)
            if entry.status == ENTRY_ACTIVE:
                self._index_remove(paths.index(entry_scope), f"{paths.MEMORY_DIR}/{entry.id}.md")
            return "made", {entry_id: written}

        by_scope, _by_stem = self._layer_entry_loc(project, by_id)
        if project == STRAY_LAYER_SENTINEL and entry_scope != by_scope:
            raise _NotMade("entries in different stray topics do not supersede each other")
        _by_before, _by_said, by = self._tidy_read(project, by_id, marks)
        if by.status != ENTRY_ACTIVE:
            raise _NotMade(f"{by.id}, which says otherwise, is not in effect")
        if by.updated < entry.updated:
            raise _NotMade(f"{by.id}, which says otherwise, is older than {entry.id}")
        reason = _space_facade._cut(_one_line(redact(str(why or ""))), SPACE_CONSOLIDATE_REASON_MAX_TOKENS) or by.title

        by_path = paths.memory_dir(by_scope) / f"{by.id}.md"

        def change(document: _Document) -> None:
            # What says otherwise, looked at again as this is written: saved
            # since the model was shown it, it may say something else now.
            said = self._read_text(by_path)
            if said is None or _text_mark(said) != marks[by_id]:
                raise _NotMade(f"{by.id}, which says otherwise, changed since it was looked over")
            document.set("status", ENTRY_EXPIRED)
            document.set("expired", today)
            document.drop("notice")
            document.drop(_RULE_CONFLICT)
            document.set(_OUTDATED, reason)
            document.set(_SUPERSEDED_BY, by.id)

        written = self._edit_as_shown(paths.memory_dir(entry_scope) / f"{entry.id}.md", marks[entry_id], change)
        # The file first, as for one whose files are gone: one that says it
        # expired and still has its line loses it at the next look.
        if entry.status == ENTRY_ACTIVE:
            self._index_remove(paths.index(entry_scope), f"{paths.MEMORY_DIR}/{entry.id}.md")
        return "made", {entry_id: written}

    def _tidy_flag_rule_conflict(
        self, project: str | None, entry_id: str, why: Any, marks: dict[str, str], *, rules_mark: str = ""
    ) -> tuple[str, dict[str, str | None]]:
        """Flag an entry for user verification against AGENTS.md without editing rules or expiring the entry."""
        from config.nekopower_settings import SPACE_CONSOLIDATE_REASON_MAX_TOKENS

        expected_rules = rules_mark
        current_rules = self._layer_rules_text(project)
        if not expected_rules or not current_rules or _text_mark(current_rules) != expected_rules:
            raise _NotMade("user rules are missing or changed since the layer was looked over")
        entry_scope, _entry_stem = self._layer_entry_loc(project, entry_id)
        if not self._has_applicable_rules_for_scope(project, entry_scope):
            raise _NotMade("no authoritative user rules apply to this topic")
        _before, _said, entry = self._tidy_read(project, entry_id, marks)
        if entry.status == ENTRY_EXPIRED:
            raise _NotMade(f"{entry.id} has expired")
        reason = (
            _space_facade._cut(_one_line(redact(str(why or ""))), SPACE_CONSOLIDATE_REASON_MAX_TOKENS)
            or "contradicts AGENTS.md — verify which is current"
        )

        def change(document: _Document) -> None:
            latest_rules = self._layer_rules_text(project)
            if not latest_rules or _text_mark(latest_rules) != expected_rules:
                raise _NotMade("user rules changed since the layer was looked over")
            if not self._has_applicable_rules_for_scope(project, entry_scope):
                raise _NotMade("no authoritative user rules apply to this topic")
            document.set(_RULE_CONFLICT, reason)

        written = self._edit_as_shown(self._paths().memory_dir(entry_scope) / f"{entry.id}.md", marks[entry_id], change)
        return "made", {entry_id: written}

    def _tidy_drop_section(
        self, project: str | None, entry_id: str, section_date: Any, by_date: Any, marks: dict[str, str]
    ) -> tuple[str, dict[str, str | None]]:
        """Drop an earlier dated section superseded by a later section inside the same host-made entry.

        The model only names existing section dates; it cannot emit any new text,
        preserving the structured prompt-injection boundary.
        """
        from config.nekopower_settings import SPACE_ENTRY_DESCRIPTION_MAX_TOKENS

        drop_day = str(section_date or "").strip()
        keep_day = str(by_date or "").strip()
        try:
            datetime.strptime(drop_day, "%Y-%m-%d")
            datetime.strptime(keep_day, "%Y-%m-%d")
        except ValueError:
            raise _NotMade("section_date and by_date must both be YYYY-MM-DD dates") from None
        if drop_day >= keep_day:
            raise _NotMade("section_date must be earlier than by_date")
        _before, document, entry = self._tidy_read(project, entry_id, marks)
        if entry.status == ENTRY_EXPIRED:
            raise _NotMade(f"{entry.id} has expired")
        kept_marks = _listed(document, "texts")
        dated = _space_facade._dated_texts_of(document.body, kept_marks)
        if dated is None or len(dated) < 2:
            raise _NotMade(f"{entry.id} has no separable dated sections to drop")
        effective_days = [day or entry.created for day, _text in dated]
        if keep_day not in effective_days:
            raise _NotMade(f"{entry.id} has no section dated {keep_day}")
        if drop_day not in effective_days:
            raise _NotMade(f"{entry.id} has no section dated {drop_day}")
        if effective_days.count(drop_day) > 1:
            raise _NotMade(f"{entry.id} has more than one section dated {drop_day}")
        remaining = [
            (day, text, mark)
            for (day, text), mark, eff in zip(dated, kept_marks, effective_days, strict=True)
            if eff != drop_day
        ]
        if not remaining or len(remaining) == len(dated):
            raise _NotMade(f"dropping {drop_day} would leave {entry.id} empty or unchanged")

        parts: list[str] = []
        for idx, (day, text, _mark) in enumerate(remaining):
            if idx == 0:
                parts.append(text.strip())
            else:
                heading_day = day or entry.created
                parts.append(f"## {heading_day}\n\n{text.strip()}")
        new_body = "\n\n".join(parts)
        new_marks = [mark for _day, _text, mark in remaining]

        new_created = entry.created
        if effective_days[0] == drop_day:
            new_created = remaining[0][0] or entry.created

        described = document.get("description")
        redescribed = described
        old_first_auto = _space_facade._cut(_one_line(dated[0][1]), SPACE_ENTRY_DESCRIPTION_MAX_TOKENS)
        if effective_days[0] == drop_day and described == old_first_auto:
            redescribed = _space_facade._cut(_one_line(remaining[0][1]), SPACE_ENTRY_DESCRIPTION_MAX_TOKENS)

        def change(replaced: _Document) -> None:
            replaced.body = new_body
            replaced.set("texts", ", ".join(new_marks))
            if new_created != entry.created:
                replaced.set("created", new_created)
            if redescribed != described:
                replaced.set("description", redescribed)

        entry_scope, _entry_stem = self._layer_entry_loc(project, entry_id)
        paths = self._paths()
        written = self._edit_as_shown(paths.memory_dir(entry_scope) / f"{entry.id}.md", marks[entry_id], change)
        if redescribed != described and entry.status == ENTRY_ACTIVE:
            target = f"{paths.MEMORY_DIR}/{entry.id}.md"
            was, now_line = _index_line(entry.title, target, described), _index_line(entry.title, target, redescribed)
            try:
                self._index_reline(paths.index(entry_scope), was, now_line)
            except OSError:
                logger.warning("the line of an entry whose section was dropped could not be changed", exc_info=True)
                self._line_to_put(project, entry_id).described.add(described)
        return "made", {entry_id: written}

    def _tidy_retitle(
        self,
        project: str | None,
        entry_id: str,
        apart_id: str,
        title: Any,
        marks: dict[str, str],
    ) -> tuple[str, dict[str, str | None]]:
        """Give an entry a title that tells it from another; see ``tidy_entries``.

        Its title with a run of its own words added (``_added_to``); what
        else its line in the index says stays.
        """
        from config.nekopower_settings import SPACE_ENTRY_TITLE_MAX_TOKENS

        if entry_id == apart_id:
            raise _NotMade("an entry is not told apart from itself")
        paths = self._paths()
        entry_scope, _entry_stem = self._layer_entry_loc(project, entry_id)
        directory = paths.memory_dir(entry_scope)
        _before, _said, entry = self._tidy_read(project, entry_id, marks)
        if entry.status == ENTRY_EXPIRED:
            raise _NotMade(f"{entry.id} has expired")
        # The one it is told apart from, as the model was shown it too.
        if self._tidy_read(project, apart_id, marks)[2].status == ENTRY_EXPIRED:
            # Out of date, by an earlier change of this round, say: there is
            # nothing in effect it could be taken for.
            raise _NotMade(f"{apart_id}, which it is to be told apart from, has expired")
        name = _space_facade._cut(_one_line(redact(str(title or ""))), SPACE_ENTRY_TITLE_MAX_TOKENS)
        # The model was shown pending notes, which anyone's page may have
        # written, and a title goes into an index that task agents are
        # handed: it adds to the title words the entry has, and changes
        # nothing it said.
        if not _added_to(name, entry.title, f"{entry.description} {entry.content}"):
            raise _NotMade(f"the new title is not the title of {entry.id} with words of its own added")
        # One title is one entry; and a note of a title the user removed is
        # not kept, which this one would be called by now.
        if any(_normal(other.title) == _normal(name) for other in self._entries(directory, entry_scope) if other.id != entry.id):
            raise _NotMade("another entry is called that")
        if _normal(name) in self._removed_of(paths.notes_file(entry_scope))[0]:
            raise _NotMade("the user removed an entry of that title")

        def change(document: _Document) -> None:
            document.set("name", name)

        index, target = paths.index(entry_scope), f"{paths.MEMORY_DIR}/{entry.id}.md"
        # The line first: should it not be written, nothing is. Should the
        # entry then not be (saved meanwhile, held by another program), the
        # line is put back as it was, so the two never part. One the user
        # took out is not put in.
        swapped = self._index_retitle(index, target, name, entry.description) if entry.status == ENTRY_ACTIVE else None
        try:
            written = self._edit_as_shown(directory / f"{entry.id}.md", marks[entry_id], change)
        except (_NotMade, OSError):
            if swapped is not None:
                was, now = swapped
                try:
                    self._index_reline(index, now, was)
                except OSError:
                    logger.warning("the line of an entry that kept its title could not be put back", exc_info=True)
                    self._line_to_put(project, entry_id).titled[_link_title(now) or name] = (
                        _link_title(was) or entry.title,
                        entry.title,
                    )
            raise
        return "made", {entry_id: written}

    def _tidy_date(
        self, project: str | None, entry_id: str, old: Any, new: Any, marks: dict[str, str]
    ) -> tuple[str, dict[str, str | None]]:
        """Replace words that say a time relative to when they were written by a date; see ``tidy_entries``.

        The words are ones of ``SPACE_CONSOLIDATE_RELATIVE_TIME_WORDS`` as a
        whole, and the date is nothing but a date: the model was shown
        pending notes, which anyone's page may have written, and a change
        of a date changes when, and nothing else.
        """
        from config.nekopower_settings import SPACE_ENTRY_DESCRIPTION_MAX_TOKENS

        said, put = _plain_lines(str(old or "")).strip(), str(new or "").strip()
        if not _a_relative_time(said):
            raise _NotMade("the words to replace are none that say a relative time")
        try:
            # The whole of it: a day of the calendar, and nothing else.
            datetime.strptime(put, "%Y-%m-%d")
        except ValueError:
            raise _NotMade(f"{put} is not a day of the calendar alone") from None
        _before, document, entry = self._tidy_read(project, entry_id, marks)
        if entry.status == ENTRY_EXPIRED:
            raise _NotMade(f"{entry.id} has expired")
        # As words of their own: "today" in "todayTotal" is part of a name.
        alone = _as_words(said)
        if len(alone.findall(document.body)) != 1:
            raise _NotMade(f"the words do not stand in {entry.id} once")
        body = alone.sub(lambda _found: put, document.body, count=1)
        kept = _listed(document, "texts")
        texts = _space_facade._texts_of(document.body, kept)
        marked: list[str] | None = None
        # The text the words stand in, before and after.
        made_from: tuple[str, str] | None = None
        if texts is not None:
            at = [number for number, text in enumerate(texts) if alone.search(text)]
            if len(at) != 1:
                raise _NotMade(f"the words do not stand in one text of {entry.id}")
            changed = [*texts]
            changed[at[0]] = alone.sub(lambda _found: put, texts[at[0]], count=1)
            marked = [*kept]
            marked[at[0]] = _digest(changed[at[0]])
            if _space_facade._texts_of(body, marked) != changed:
                marked = None
            else:
                made_from = texts[at[0]], changed[at[0]]
        if marked is None:
            # Its texts cannot be told apart (rewritten in an editor): as
            # when the user gives it a new text (``edit_entry``).
            standing = _space_facade._standing_marks(body, kept)
            marked = [item for item in kept if standing is None or item in standing]
            if _digest(body) not in marked:
                marked.append(_digest(body))

        # A description the host made from that very text says the same
        # "yesterday": it is made again from the text as it is now, and so
        # is the line of the index, where it still is what the host wrote.
        # One the user wrote or reworded is theirs, and may mean another day.
        described = document.get("description")
        redescribed = described
        if made_from is not None and described == _space_facade._cut(_one_line(made_from[0]), SPACE_ENTRY_DESCRIPTION_MAX_TOKENS):
            redescribed = _space_facade._cut(_one_line(made_from[1]), SPACE_ENTRY_DESCRIPTION_MAX_TOKENS)

        def change(replaced: _Document) -> None:
            replaced.body = body
            replaced.set("texts", ", ".join(marked))
            if redescribed != described:
                replaced.set("description", redescribed)

        entry_scope, _entry_stem = self._layer_entry_loc(project, entry_id)
        paths = self._paths()
        written = self._edit_as_shown(paths.memory_dir(entry_scope) / f"{entry.id}.md", marks[entry_id], change)
        if redescribed != described and entry.status == ENTRY_ACTIVE:
            target = f"{paths.MEMORY_DIR}/{entry.id}.md"
            was, now = _index_line(entry.title, target, described), _index_line(entry.title, target, redescribed)
            try:
                self._index_reline(paths.index(entry_scope), was, now)
            except OSError:
                logger.warning("the line of an entry whose date was put could not be changed", exc_info=True)
                self._line_to_put(project, entry_id).described.add(described)
        return "made", {entry_id: written}

    async def expire_unused_entries(self) -> dict[str, int]:
        """Expire long-unused zero-read non-verified host entries in actively read layers (zero LLM calls).

        Only host-made active entries whose confidence is not ``verified``,
        whose validated read count is ``0``, and whose last update is older
        than ``SPACE_UNUSED_ENTRY_EXPIRE_SECONDS`` are expired — and only in
        layers that have accumulated at least ``SPACE_UNUSED_MIN_LAYER_READS``
        total reads across their notes (so idle layers or fresh installs never
        expire entries simply because the user took a break). Files remain on
        disk and are not added to the user-removed blacklist, so filing them
        again revives them cleanly.
        """
        from config.nekopower_settings import (
            SPACE_CONSOLIDATE_REASON_MAX_TOKENS,
            SPACE_PROJECT_IDLE_SECONDS,
            SPACE_UNUSED_ENTRY_EXPIRE_SECONDS,
            SPACE_UNUSED_MIN_LAYER_READS,
        )
        from nekopower.host.paths import DEFAULT_PROJECT, stray_scope

        if SPACE_UNUSED_ENTRY_EXPIRE_SECONDS <= 0:
            return {"expired": 0}
        now = self._clock()
        today = _date(now)
        cutoff = _date(now - SPACE_UNUSED_ENTRY_EXPIRE_SECONDS)
        days = max(1, int(round(SPACE_UNUSED_ENTRY_EXPIRE_SECONDS / 86400.0)))

        def scan() -> list[tuple[str | None, str, str]]:
            paths = self._paths()
            scopes: list[str | None] = [
                None,
                *(stray_scope(topic) for topic in self._active_stray_topics()),
                *(
                    project.name
                    for project in self._active_projects()
                    if not (
                        project.name != DEFAULT_PROJECT
                        and project.last_commission_at > 0
                        and now - project.last_commission_at >= SPACE_PROJECT_IDLE_SECONDS
                    )
                ),
            ]
            candidates: list[tuple[str | None, str, str]] = []
            for scope in scopes:
                directory = paths.memory_dir(scope)
                try:
                    files = sorted(item for item in directory.iterdir() if item.suffix == ".md" and item.is_file())
                except (OSError, ValueError):
                    continue
                if not files:
                    continue
                loaded: list[tuple[Path, str]] = []
                raw_by_id: dict[str, str] = {}
                for path in files:
                    text = self._read_text(path)
                    if text is None:
                        continue
                    loaded.append((path, text))
                    raw_by_id[path.stem] = text
                usage = self._usage_for_layer(scope, raw_by_id=raw_by_id)
                window_start = now - SPACE_UNUSED_ENTRY_EXPIRE_SECONDS
                layer_reads = sum(
                    max(0, int(stats.get("reads") or 0))
                    for stats in usage.values()
                    if float(stats.get("last_read_at") or 0.0) >= window_start
                )
                if layer_reads < SPACE_UNUSED_MIN_LAYER_READS:
                    continue
                for path, text in loaded:
                    document = _parse_document(text)
                    if not _listed(document, "texts"):
                        continue
                    if _status_of(document) != ENTRY_ACTIVE:
                        continue
                    if document.get("confidence").strip().lower() == VERIFIED:
                        continue
                    if _seen_in(document) > 1:
                        continue
                    entry_stats = usage.get(path.stem)
                    if entry_stats and (
                        int(entry_stats.get("reads") or 0) > 0
                        or int(entry_stats.get("prefetches") or 0) > 0
                    ):
                        continue
                    updated = (document.get("updated") or document.get("created") or "").strip()
                    if not updated:
                        continue
                    try:
                        datetime.strptime(updated, "%Y-%m-%d")
                    except ValueError:
                        continue
                    if updated < cutoff:
                        candidates.append((scope, path.stem, _text_mark(text)))
            return candidates

        stale = await self._read(scan)
        if not stale:
            return {"expired": 0}
        reason = _space_facade._cut(
            _one_line(f"unused for {days} days (never read)"),
            SPACE_CONSOLIDATE_REASON_MAX_TOKENS,
        )

        def apply_all() -> int:
            paths = self._paths()
            tombstones = frozenset(self._usage_tombstone)
            usage_data = self._usage_in(paths.usage_file())
            window_start = now - SPACE_UNUSED_ENTRY_EXPIRE_SECONDS
            scope_active: dict[str | None, bool] = {}

            def is_scope_active(target_scope: str | None) -> bool:
                cached = scope_active.get(target_scope)
                if cached is not None:
                    return cached
                scope_key = self._usage_key(target_scope)
                scope_bucket = usage_data.get(scope_key, {})
                if not scope_bucket:
                    scope_active[target_scope] = False
                    return False
                mem_dir = paths.memory_dir(target_scope)
                live_reads = 0
                for eid, stats in scope_bucket.items():
                    if (scope_key, eid) in tombstones or (target_scope, eid) in tombstones:
                        continue
                    reads_val = max(0, int(stats.get("reads") or 0))
                    if reads_val <= 0 or float(stats.get("last_read_at") or 0.0) < window_start:
                        continue
                    raw_text = self._read_text(mem_dir / f"{eid}.md")
                    if raw_text is None:
                        continue
                    expected_id = stats.get("identity")
                    if expected_id and self._entry_usage_tag(raw_text) != expected_id:
                        continue
                    live_reads += reads_val
                    if live_reads >= SPACE_UNUSED_MIN_LAYER_READS:
                        scope_active[target_scope] = True
                        return True
                scope_active[target_scope] = False
                return False

            expired_count = 0
            removed_by_scope: dict[str | None, list[str]] = {}
            for scope, entry_id, expected_mark in stale:
                if not is_scope_active(scope):
                    continue
                path = paths.memory_dir(scope) / f"{entry_id}.md"
                current_text = self._read_text(path)
                if current_text is None:
                    continue
                scope_key = self._usage_key(scope)
                live_stats: dict[str, Any] | None = None
                if (scope_key, entry_id) not in tombstones and (scope, entry_id) not in tombstones:
                    candidate_stats = usage_data.get(scope_key, {}).get(entry_id)
                    if candidate_stats:
                        expected_id = candidate_stats.get("identity")
                        if not expected_id or self._entry_usage_tag(current_text) == expected_id:
                            live_stats = candidate_stats
                if live_stats and (
                    int(live_stats.get("reads") or 0) > 0
                    or int(live_stats.get("prefetches") or 0) > 0
                ):
                    continue

                def mark_expired(document: _Document) -> None:
                    if not _listed(document, "texts") or _status_of(document) != ENTRY_ACTIVE:
                        raise _NotMade("entry no longer active")
                    if document.get("confidence").strip().lower() == VERIFIED:
                        raise _NotMade("entry became verified")
                    if _seen_in(document) > 1:
                        raise _NotMade("entry corroborated again")
                    document.set("status", ENTRY_EXPIRED)
                    document.set("expired", today)
                    document.drop("notice")
                    document.drop(_RULE_CONFLICT)
                    document.set(_OUTDATED, reason)
                    document.set(_SUPERSEDED_BY, "unused")

                try:
                    self._edit_as_shown(path, expected_mark, mark_expired)
                except (_NotMade, OSError):
                    continue
                removed_by_scope.setdefault(scope, []).append(f"{paths.MEMORY_DIR}/{entry_id}.md")
                expired_count += 1
            for scope, targets in removed_by_scope.items():
                try:
                    self._index_remove_many(paths.index(scope), targets)
                except OSError:
                    logger.warning(
                        "removing index lines for %d unused expired entries failed",
                        len(targets),
                        exc_info=True,
                    )
            return expired_count

        expired_count = await self._write(apply_all)
        return {"expired": expired_count}
