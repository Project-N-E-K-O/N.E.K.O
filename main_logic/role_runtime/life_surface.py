"""Quiet studio updates for the current controller. Never start a chat turn."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from config.ws_events import WsEventType
from main_logic import hobby_preview
from main_logic.hobby_ledger import known_title

from . import expression, install_life, issues, life_planning, life_settings
from .action_confirm import Controller
from .life_agenda import NamingEdit, cover_title_pair
from .runtime import get_runtime

_log = logging.getLogger(__name__)
_READS = ("show_book", "show_work", "show_reserved", "show_named", "show_archive")
_SEND_TIMEOUT = 10
_SAVE_WAIT = 0.25
_EDITS = ("reserve", "reschedule", "postpone", "cancel", "choose", "restore")
_FEEDBACK = ("encourage", "redirect", "clear")
_EXPLICIT = (*_READS, *_EDITS, "enable", "disable", "work", "leisure",
             "choose_cover", "choose_journal", "compare", "review", "feedback", "archive")


@dataclass(frozen=True, slots=True)
class _ArchiveCursor:
    """Only one entry per page. Neither a ledger ID nor a row offset comes from the client."""

    key: str
    work_id: str
    offset: int
    more: bool


@dataclass(frozen=True, slots=True)
class _AlbumCursor:
    """Keep just the two verified references behind the current page's buttons."""

    key: str
    reader: str | None
    work_id: str
    related_id: str | None
    position: int
    total: int


@dataclass(frozen=True, slots=True, repr=False)
class _MemoryRead:
    """A pending reply. The reader still owns its displayed page until the send succeeds."""

    result: str
    article: dict | None = None
    anchor: _AlbumCursor | None = None
    cursor: _AlbumCursor | None = None


def _request_tag(tag):
    if (isinstance(tag, str) and 1 <= len(tag) <= 64 and tag.isascii()
            and all(char.isalnum() or char in "_-" for char in tag)):
        return tag
    return None


def _archive_request(message):
    if message.get("op") in ("archive", "show_archive"):
        return _request_tag(message.get("archive_request"))


def _article(identity, story_id, source):
    """One verified print and its own cover. Never substitute the latest cover."""
    from main_logic import hobby_memories

    if source is None:
        pair = hobby_memories.read_pair(identity, story_id, source, strict=True)
    else:
        pair = hobby_memories.read_pair(identity, story_id, source)
    if not pair:
        return None
    return _print_article(*pair)


def _print_article(work, cover):
    article = dict(title=work.title, created=work.created.isoformat())
    if work.kind == "journal":
        article["text"] = work.content
        if cover:
            image, = install_life.blocks(cover.kind, cover.title, cover.content)
            article.update(source_title=cover.title, original_title=work.source.original_title, source_image=image["url"])
    else:
        image, = install_life.blocks(work.kind, work.title, work.content)
        article["image"] = image["url"]
        if work.complete and work.series:
            from main_logic import hobby_series_art

            ending = hobby_series_art.ending(work.series)
            if ending:
                article["text"] = ending
    return article


def _album_page(identity, direction, work_id, reader):
    from main_logic import hobby_folio

    page = hobby_folio.read_page(identity, direction=direction, work_id=work_id)
    if not page:
        return None, None
    if isinstance(page, hobby_folio.UnreadablePage):
        cursor = _AlbumCursor(uuid4().hex, reader, page.work_id, None, page.position, page.total)
        return cursor, dict(kind="unavailable", key=cursor.key, position=page.position, total=page.total)
    cursor = _AlbumCursor(uuid4().hex, reader, page.work.id, page.related_id, page.position, page.total)
    article = _print_article(page.work, page.cover)
    article.update(key=cursor.key, kind=page.work.kind, position=page.position, total=page.total)
    if page.related_id:
        article["related_title"] = page.related_title
    return cursor, article


def _archived_blocks(identity, work_id, language):
    from main_logic import hobby_archive
    from utils.locale_text import get_locale_text

    work = hobby_archive.read(identity, work_id)
    if not work or work.id != work_id or work.complete:
        return None
    label = get_locale_text(
        language, "lifeSurface.archivedLabel", "Earlier draft (unfinished) · View only · Stage {stage} · {date}",
    ).format(stage=work.stage, date=work.created.isoformat())
    return [{"type": "text", "plain_text": True, "text": label},
            *install_life.blocks(work.kind, work.title, work.content)]


def _direction(studio, work, *, previous=None):
    """Keep the ledger revision private, including when undo restores an earlier view."""
    from .life_intention import describe

    info = studio.settled_motivation(allow_credit=True) if previous else studio.settled_motivation()
    if not info or info["work_id"] != (work.id if work else None):
        return None, None
    working = bool(studio.working and work and not work.complete)
    decision = info["decision"]
    state = None
    if decision == "rest" and studio.desk.mode == "work" and not working:
        state = "resting"
    elif work and not work.complete:
        state = {"switch": "switched", "shelve": "shelved"}.get(decision)
        if working and not state:
            state = "creating"
    hint = previous or describe(studio, state=info) or {}
    activity = dict(
        state=state, mood=info["mood"], next=hint.get("next", info["next"]), reason=hint.get("reason"),
        resumable=[kind for kind in ("cover", "journal") if kind in info["resumable"]
                   and not (working and work.kind == kind)],
    )
    feedback = None
    if work and info["revision"] is not None:
        feedback = (info["revision"], info["feedback"])
    return activity, feedback


def _edit(studio, op, message):
    """Resolve actions against the committed agenda. Never accept a title, date or ID from the page."""
    agenda = studio.settled_agenda()
    if not agenda:
        return None
    cover = agenda.naming_cover
    today = studio.today()
    tomorrow = today + timedelta(days=1)
    if op == "reserve" and not cover and agenda.cover:
        return NamingEdit(agenda.cover.id, agenda.revision, tomorrow)
    if op == "restore" and agenda.latest_named:
        return NamingEdit(agenda.latest_named.id, agenda.revision, None, restore=True)
    if not cover or not agenda.naming_day:
        return None
    if op == "reschedule" and tomorrow != agenda.naming_day:
        return NamingEdit(cover.id, agenda.revision, tomorrow)
    if op == "postpone" and tomorrow == agenda.naming_day:
        return NamingEdit(cover.id, agenda.revision, tomorrow + timedelta(days=1))
    if op == "cancel":
        return NamingEdit(cover.id, agenda.revision, None)
    choice = message.get("choice")
    if (op == "choose" and today >= agenda.naming_day and type(choice) is int
            and choice in (0, 1) and cover_title_pair(cover.title)):
        return NamingEdit(cover.id, agenda.revision, None, choice=choice)
    return None


def _naming(agenda, today):
    day = agenda and agenda.naming_day
    cover = agenda and agenda.naming_cover
    latest = agenda and agenda.latest_named
    return dict(
        reserved_for=day.isoformat() if day else None,
        reserved_title=cover.title if cover else None,
        can_reserve=bool(agenda and agenda.cover and not cover),
        can_reschedule=bool(cover and day and day != today + timedelta(days=1)),
        can_postpone=bool(cover and day == today + timedelta(days=1)),
        choices=cover_title_pair(cover.title) if cover and day and day <= today else None,
        latest_title=latest.title if latest else None,
        latest_alias=agenda and agenda.latest_alias,
    )


class _Surface:
    """One role, one current page. A historical completion on first load is never new."""

    def __init__(self, studio):
        self.studio = studio
        self.page = self.draft = self.pending = None
        self.sent = self.displayed = self.opened = None

    def observe(self):
        work = self.studio.work
        if not work or not work.complete:
            self.draft = work and work.id
            self.pending = None
        elif self.draft == work.id:
            self.draft = None
            self.pending = work.id

    def revoke(self):
        page, self.page = self.page, None
        if page and page.worker:
            page.worker.cancel()

    def depart(self, websocket):
        if self.page and self.page.controller.socket is websocket:
            self.revoke()

    def changed(self, *, review_changed=False):
        if not self.studio.writing:
            self.observe()
        elif not review_changed and not (self.page and self.page.opening_finished()):
            return
        if self.page and self.page.current():
            self.page.changed(review_changed=review_changed)


class _Page:
    def __init__(self, surface, controller, available):
        self.surface = surface
        self.studio = surface.studio
        self.owner = self.studio.owner
        self.controller = controller
        self.available = available
        self.generation = self.owner.reload_generation
        self.lock = asyncio.Lock()
        self.revision = self.version = self.last = None
        self.work_id = self.work_key = self.worker = None
        self.dirty = False
        self.withdrawn = False
        self.restore_pending = False
        self.opening = None
        self.stop_from = None
        self.plan_requested = False
        self.discovery = self.card = None
        self.archive: _ArchiveCursor | None = None
        # Compact and full chat windows can share this controller. Retain
        # a few independent handles, never the article text or its image.
        self.album: deque[_AlbumCursor] = deque(maxlen=4)

    def current(self):
        return (self.surface.page is self and self.owner.current()
                and self.owner.reload_generation == self.generation
                and self.controller.current(self.owner.manager) and self.available())

    def opening_finished(self):
        return self.opening is not None and self.studio.opening_status(self.opening) != "pending"

    def _stop_context(self):
        return self.owner.input_revision, self.studio.desk.revision, life_settings.edit_revision(self.owner)

    def changed(self, *, review_changed=False):
        if review_changed:
            # An ordinary visit can temporarily hide the agenda. Only the
            # review service's own notification can withdraw a busy view.
            self.withdrawn = not life_planning.has_active_review(self.owner)
        if self.restore_pending:
            # A slow reread must not hold up withdrawal of expired advice.
            self._restore_original()
        self.dirty = True
        if self.worker is None:
            self.worker = asyncio.create_task(self._push(), name="neko-studio-view")

    async def _push(self):
        # Coalesce changes during a slow send. A replacement never waits on this page's lock.
        try:
            while self.dirty and self.current():
                async with self.lock:
                    if self.dirty:
                        self.dirty = False
                        await self.publish()
        except Exception:
            _log.warning("Studio snapshot unavailable")
        finally:
            self.worker = None

    def _snapshot(self):
        studio = self.studio
        work = studio.work
        credit = studio.credit_only
        agenda = studio.settled_agenda(allow_credit=credit)
        settings = life_settings.fields(self.owner)
        pending = self.opening if studio.opening_status(self.opening) == "pending" else None
        draft = (work.id, work.selection, work.kind, work.title, work.source, work.series) if work else None
        subject = (studio.today() if agenda and agenda.naming_day else None, pending,
                   draft, agenda and agenda.revision, work.stage if work else None)
        mode = studio.desk.mode, studio.working
        # Leaving work can precede the last save. Keep the same confirmed
        # draft and hint, but project its activity in the new mode immediately.
        confirmed = bool(credit and agenda is not None and self.version and self.version[0] == subject
                         and self.version[-1] == settings and self.last and self.last["revision"] == self.revision
                         and self.last["work"] is not None and self._same_priority(agenda))
        if confirmed and self.version[1] == mode:
            return self.version, self.last["activity"], agenda, True
        enabled = settings["creation_enabled"] is True and not studio.disabled and (not studio.writing or confirmed)
        previous = self.last["activity"] if confirmed else None
        activity, feedback = _direction(studio, work, previous=previous) if enabled else (None, None)
        # Mood can fade overnight without changing any action. Still publish
        # it with the frame, but keep the draft, feedback and appointment fences.
        direction = activity and {key: value for key, value in activity.items() if key != "mood"}
        return (subject, mode, direction, feedback, settings), activity, agenda, confirmed

    def _same_priority(self, agenda):
        # Once a comparison is visible, its order belongs to the button's
        # revision. The first comparison and progress alone keep the revision.
        shown = self.last and self.last["plan"]
        return not shown or shown["next"] == life_planning.next_step(agenda, self.studio.today())

    def _fresh(self, revision):
        if not self.current() or not revision or revision != self.revision or self.studio.writing:
            return False
        version, _, agenda, _ = self._snapshot()
        return version == self.version and self._same_priority(agenda)

    def _draft_advanced(self, version, work):
        """Only an unfinished draft's progress is independent of the finished album."""
        if (not self.album or not self.last or self.last["revision"] != self.revision
                or not self.last["can_browse_album"] or not self.last["work"] or not work or work.complete):
            return False
        before, old_mode, _, old_feedback, old_settings = self.version
        after, mode, _, feedback, settings = version
        return (old_mode == mode == ("work", True) and old_settings == settings and old_feedback == feedback
                and before[:-1] == after[:-1] and before[-1] < after[-1])

    async def publish(self, op=None, result=None, request_id=None, *, work_request=None,
                      archive_request=None, archive=None,
                      memory_request=None, article=None,
                      requested_at=None) -> str | None:
        if not self.current():
            return
        studio, surface = self.studio, self.surface
        if op and result == "ok":
            opening = studio.active_opening if op == "work" else None
            stop_context = self._stop_context() if opening else None
            settled = await self._wait_for_save(op=op)
            if not self.current():
                return
            if op == "work" and studio.desk.mode != "work":
                result = "stale"
            elif opening and studio.active_opening == opening:
                # The mode changed. The writer is still opening a draft; keep stop controls usable.
                self.opening = opening
            elif ((not settled and not studio.confirmed_opening(opening))
                  or studio.opening_status(opening) == "failed"):
                result = "unavailable"
            if op == "sync" and not studio.writing:
                surface.observe()
        elif studio.writing and not op and not self.opening_finished():
            # Exhausted retries may leave a save queued past the review's deadline.
            shown = self.last and self.last.get("plan")
            if not self.withdrawn or not shown or shown["status"] not in ("pending", "ready"):
                return
        # A source reply cannot carry a discovery. Let the queued push
        # reconsider that completion after this read releases the page lock.
        if op != "show_source" or not surface.pending:
            self.dirty = False
        self.withdrawn = False
        version, activity, agenda, confirmed = self._snapshot()
        feedback, settings = version[-2:]
        enabled = settings["creation_enabled"] is True and not studio.disabled and (not studio.writing or confirmed)
        work = studio.work if enabled else None
        continues = False
        if version != self.version or not self._same_priority(agenda):
            continues = op in (None, "sync", "show_source") and self._draft_advanced(version, work)
            if self.opening is None:
                self.stop_from = None
            self.revision, self.version = uuid4().hex, version
            self.card = self.archive = None
            if not continues:
                self.album.clear()
        agenda = agenda if enabled else None
        can_compare = bool(agenda and agenda.journal and agenda.cover and agenda.naming_cover == agenda.cover)
        # Restore the local comparison after settlement. A withdrawal never
        # sends stale advice, schedules a review or repeats a discovery.
        if not can_compare and not studio.writing:
            self.plan_requested = False
        plan = None
        if self.plan_requested and can_compare:
            if confirmed:
                shown = self.last["plan"]
                if shown and shown["status"] in ("pending", "ready") and life_planning.has_active_review(self.owner):
                    plan = shown
            else:
                request = op == "review" and result == "ok" and requested_at is not None
                plan = life_planning.plan(self.owner, request=request, requested_at=requested_at)
        if op in ("compare", "review") and result == "ok" and not plan:
            result = "unavailable"
        view = None
        if self.work_id != (work and work.id):
            self.work_id = work and work.id
            self.work_key = uuid4().hex if work else None
            self.discovery = None
        if work and known_title(work.kind, work.title):
            view = dict(key=self.work_key, kind=work.kind, stage=work.stage, complete=work.complete, title=work.title)
            if work.source:
                view["source_title"] = work.source.title
            if feedback is not None:
                view["feedback"] = feedback[1]
        discover = False
        if op != "show_source" and surface.pending and studio.desk.mode == "leisure" and not studio.writing:
            # Spend the single opportunity even when muted. A send is not a display receipt.
            discover = bool(view and work.complete and surface.pending == work.id and not studio.working
                            and studio.desk.read()["initiative"] != "quiet")
            surface.pending = None
        frame = WsEventType.LIFE_SURFACE.frame(
            lanlan_name=self.owner.manager.lanlan_name, revision=self.revision,
            mode=studio.desk.mode, working=bool(studio.working and work and not work.complete),
            work=view, activity=activity, discover=False, can_compare=can_compare, plan=plan,
            can_browse_archive=enabled, can_read_memory=enabled, can_browse_album=enabled,
            **settings, **_naming(agenda, studio.today()),
        )
        status = studio.opening_status(self.opening)
        if status:
            frame["opening"] = status
        if op == "work" and status == "pending" and result == "ok":
            self.stop_from = (self.revision, self.opening, stop_context)
        if status != "pending":
            self.opening = None
        if not op and not discover and frame == self.last:
            return
        payload = {**frame, "discover": discover}
        if continues and op != "show_source":
            payload["album_continues"] = True
        if op:
            payload.update(op=op, result=result)
        if op == "work" and work_request is not None:
            payload["work_request"] = work_request
        if request_id:
            payload["request_id"] = request_id
        if archive_request:
            payload["archive_request"] = archive_request
        if op == "archive" and result == "ok":
            payload["archive"] = archive
        if memory_request:
            payload["memory_request"] = memory_request
            if result == "ok":
                payload["article"] = article
        async with asyncio.timeout(_SEND_TIMEOUT):
            if continues and op == "show_source":
                # Other readers on this socket ignore the directed, stale reply.
                await self.controller.socket.send_json({**frame, "album_continues": True})
                if not self.current():
                    return
            await self.controller.socket.send_json(payload)
        self.last = frame
        if discover and self.current():
            self.discovery = self.revision
            surface.sent = work.id
        return result

    def _archive_offset(self, message):
        direction = message.get("direction")
        if message["op"] == "archive" and direction is None and "archive_key" not in message:
            return 0
        cursor = self.archive
        if not cursor or cursor.key != message.get("archive_key"):
            return None
        if message["op"] == "show_archive":
            return cursor.offset
        if direction == "older" and cursor.more:
            return cursor.offset + 1
        if direction == "newer" and cursor.offset:
            return cursor.offset - 1
        return None

    async def _browse(self, offset):
        from main_logic import hobby_archive

        revision = self.revision
        entries, more = await asyncio.to_thread(hobby_archive.page, self.studio.identity, offset=offset, limit=1)
        if not self._fresh(revision):
            return "stale", None
        if not entries:
            self.archive = None
            return ("stale" if offset else "ok"), None
        work, = entries
        self.archive = _ArchiveCursor(uuid4().hex, work.id, offset, more)
        return "ok", dict(
            key=self.archive.key, position=offset + 1, has_prev=offset > 0, has_next=more,
            title=work.title, kind=work.kind, stage=work.stage,
            created=work.created.isoformat(), seconds=work.seconds,
        )

    def _album_request(self, message, reader):
        direction = message["album"]
        if "work_key" in message:
            return None
        key = message.get("article_key")
        # A named window owns one slot across reopens. Older clients only
        # identify a particular page by its handle, even on a shared socket.
        cursor = next((item for item in self.album
                       if item.reader == reader and (reader is not None or item.key == key)), None)
        if direction in ("first", "last") and "article_key" not in message:
            return direction, None, cursor
        if not cursor or cursor.key != key:
            return None
        if direction == "related" and cursor.related_id:
            return direction, cursor.related_id, cursor
        if ((direction == "prev" and cursor.position > 1)
                or (direction == "next" and cursor.position < cursor.total)):
            return direction, cursor.work_id, cursor
        return None

    async def _read_memory(self, message) -> _MemoryRead:
        """Only an explicit panel read can return originals. No chat card or feedback anchor."""
        from main_logic.hobby_memories import ReadUnavailable

        revision = message.get("revision")
        if not self.current() or not self.last or self.last["revision"] != revision or revision != self.revision:
            return _MemoryRead("stale")
        if self.studio.disabled or not self.last["can_read_memory"]:
            return _MemoryRead("unavailable")
        # Only the button actually shown may wake a stalled chat choice.
        # Recheck its revision after settlement before resolving the source.
        reader = _request_tag(message.get("album_reader"))
        if "album_reader" in message and (reader is None or "album" not in message):
            return _MemoryRead("stale")
        if "album" in message:
            request = self._album_request(message, reader)
            if not request:
                return _MemoryRead("stale")
        else:
            request = None
            shown = self.last["work"]
            key = shown["key"] if shown and shown.get("source_title") else None
            if "article_key" in message or message.get("work_key") != key:
                return _MemoryRead("stale")
        failure = await self._check_action("show_source", revision, None)
        if failure:
            return _MemoryRead(failure)
        anchor = cursor = None
        try:
            if request:
                direction, target, anchor = request
                cursor, article = await asyncio.to_thread(_album_page, self.studio.identity, direction, target, reader)
                result = "stale" if target and not article else "ok"
            else:
                work = self.studio.work
                source = work and work.source
                article = await asyncio.to_thread(_article, self.studio.identity, work.id if source else None, source)
                result = "unavailable" if source and not article else "ok"
        except ReadUnavailable:
            result, article = "unavailable", None
        if not self._fresh(revision):
            return _MemoryRead("stale")
        return _MemoryRead(result, article, anchor, cursor)

    def _retire_card(self):
        # Retire the feedback target and its pending receipt together.
        self.studio.end_reference()
        self.card = None

    async def _show(self, op):
        """Read verified originals off-loop and recheck the same page before rendering."""
        studio = self.studio
        # A cover may precede chat. Scope it before reading, since a whole
        # session can start and end before the page acknowledges the original.
        turn = expression.Turn(
            self.owner, "", "text", self.owner.input_revision,
            _allow_first_session=bool(op == "show_work" and studio.work and studio.work.complete
                                      and studio.work.kind == "cover"),
        )
        revision = self.revision
        if op == "show_archive":
            if not self.archive:
                return None
            parts = await asyncio.to_thread(
                _archived_blocks, studio.identity, self.archive.work_id, getattr(self.owner.manager, "user_language", None),
            )
            sample = None
        elif op in ("show_reserved", "show_named"):
            agenda = studio.settled_agenda()
            target = agenda and (agenda.naming_cover if op == "show_reserved" else agenda.latest_named)
            if not target:
                return None
            cover = await asyncio.to_thread(hobby_preview.read_reserved_cover, studio.identity, target.id)
            parts, sample = install_life.blocks(cover.kind, cover.title, cover.content), None
        else:
            if op == "show_work" and not studio.work:
                return None
            parts, sample = await asyncio.to_thread(studio.card, op)
        if not parts or not turn.current() or not self._fresh(revision):
            return None
        request = "hobby:life:" + uuid4().hex
        async with asyncio.timeout(_SEND_TIMEOUT):
            sent = await self.owner.manager.render_chat_blocks(
                parts, request_id=request, source="system", source_name="N.E.K.O.",
            )
        if not sent or not turn.current() or not self.current():
            return None
        # Delivery replaces the old subject even when the desk changed in
        # flight. Only a still-current draft can acquire a new receipt.
        self._retire_card()
        if not self._fresh(revision):
            return None
        self.card = request, turn, sample, op
        return request

    def _receipt(self, op, message):
        revision = message.get("revision")
        if op == "displayed" and self.discovery and revision in (self.discovery, self.revision):
            self.discovery = None
            self.surface.displayed = self.surface.sent
        elif op == "opened" and self.card and self.card[0] == message.get("request_id") and self._fresh(revision):
            request, turn, sample, source = self.card
            self.card = None
            if turn.current():
                self.surface.opened = request
                if source != "show_archive":
                    self.studio.opened(turn, sample, controller=self.controller)
                if source == "show_work":
                    self.surface.pending = None

    def _restore_original(self) -> bool:
        """Read once if a visit or pick drains without restoring the draft."""
        studio = self.studio
        self.restore_pending = False
        if (not self.current() or studio.disabled
                or life_settings.fields(self.owner)["creation_enabled"] is not True):
            return False
        if studio.writing:
            self.restore_pending = studio.selection_pending
            return False
        return studio.work is None and studio.request_refresh()

    async def _wait_for_save(self, *, op=None, before_stop=False):
        """Bound the page's wait, including any reread. The writer is shielded."""
        studio = self.studio
        restore = op in ("sync", "leisure")
        stopping = op in ("leisure", "disable")
        failure = studio.last_credit_failure
        withdrawn = stopping and self.opening is not None and studio.only_stop_cleanup(opening=self.opening)
        try:
            async with asyncio.timeout(_SAVE_WAIT):
                if studio.writing:
                    if op is None or op == "sync":
                        # A precondition or sync must not reset scheduled retries.
                        studio.resume_stalled_save()
                        await studio.wait_active_save()
                    else:
                        # The action already ran, including any visit withdrawal.
                        await studio.settle()
                if restore:
                    restore = False  # A slow reread is already shielded. Never queue it twice.
                    if self._restore_original():
                        await studio.wait_active_save()
            settled = not studio.writing
        except TimeoutError:
            if restore:
                self._restore_original()
            settled = False
        if (stopping or before_stop) and studio.last_credit_failure != failure:
            return False
        # Check both ends of the wait: the cancelled visit can drain into
        # a slow read, or a new write can arrive before this reply.
        return settled or (withdrawn and studio.only_stop_cleanup())

    async def _check_action(self, op, revision, prior):
        """Recheck the user's choice after saving time on the displayed draft."""
        studio = self.studio
        if not revision or revision != self.revision:
            return "stale"
        # Chat can advance while the same visit is pending. Conversely a new
        # visit can replace it before the writer publishes a new page revision.
        if (op in ("leisure", "disable") and self.opening is not None
                and studio.opening_status(self.opening) != "pending"):
            return "stale"
        if studio.writing:
            # Let the desk renew or cancel its own visit synchronously.
            # A settings write can yield, so withdraw before waiting on it.
            if op in ("work", "leisure", "disable") and studio.has_pending_opening:
                if op == "disable":
                    studio.withdraw_opening()
                    if studio.pending_seconds() and not await self._wait_for_save(before_stop=True):
                        return "unavailable"
                return None if self.current() else "stale"
            if studio.has_queued_visit:
                return "unavailable"
            # A typed choice can be stuck behind earned time. Give the
            # stalled writer one attempt, then recheck the displayed draft.
            if not await self._wait_for_save(before_stop=op in ("leisure", "disable")):
                return "unavailable"
        if not self._fresh(revision):
            return "stale"
        if (op == "review" and prior and prior["status"] in ("pending", "ready")
                and not life_planning.has_active_review(self.owner)):
            return "stale"
        return None

    async def act(self, op, message, *, chat_through, work_request=None, requested_at=None, prior=None):
        studio = self.studio
        revision = message.get("revision")
        if op in ("opened", "displayed"):
            self._receipt(op, message)
            return
        # A stop sent from the preparing view can cross its own completion
        # in transit. Only the very next request can use this page-local link.
        stop, self.stop_from = self.stop_from, None
        crossed = False
        if stop and op in ("leisure", "disable") and stop[0] == revision:
            _, opening, context = stop
            if (studio.can_stop_opening(opening) and context == self._stop_context()
                    and (self.opening == opening or self._fresh(self.revision))):
                revision = self.revision
                crossed = True
        if op == "show_source":
            tag = _request_tag(message.get("memory_request"))
            if tag:
                end_previous_cover = studio.defer_end_reference()
                read = await self._read_memory(message)
                sent_result = await self.publish(op, read.result, memory_request=tag, article=read.article)
                if sent_result == "ok" and read.article and self.current():
                    # Publishing may change the revision. The client discards
                    # such a reply even when the socket accepted it.
                    if read.cursor and self.revision == revision:
                        if read.anchor:
                            self.album.remove(read.anchor)
                        self.album.append(read.cursor)
                    if read.article.get("kind") == "unavailable":
                        return  # A page marker did not show the reader a different original.
                    # The page lock serializes its card receipts, but chat can
                    # open another cover during either the read or the send.
                    self.card = None
                    end_previous_cover(chat_through)
            return
        archive_request = _archive_request(message)
        if op in _EXPLICIT:
            failure = None if crossed else await self._check_action(op, revision, prior)
            if failure:
                await self.publish(op, failure, work_request=work_request, archive_request=archive_request)
                return
            if op in ("archive", "show_archive"):
                offset = self._archive_offset(message)
                if offset is None:
                    await self.publish(op, "stale", archive_request=archive_request)
                    return
            if op == "feedback":
                # Only a choice from this page's last published work is actionable.
                shown = self.last and self.last["work"]
                if not shown or self.last["revision"] != revision or message.get("work_key") != shown["key"]:
                    await self.publish(op, "stale")
                    return
                value = message.get("value")
                if "feedback" not in shown or value not in _FEEDBACK:
                    await self.publish(op, "unavailable")
                    return
                feedback = None if value == "clear" else value
                if feedback == shown["feedback"]:
                    await self.publish(op, "ok")
                    return
            # A failed read or refused direction leaves the previous original in place.
            if op not in _READS and op not in ("archive", "feedback"):
                self._retire_card()
        request_id = None
        if op == "sync":
            await life_settings.load(self.owner)
            ok = True
        elif op in ("enable", "disable"):
            def current():
                # The click already crossed the completion above. A chat turn or
                # credit save during the settings write does not replace its visit.
                # The writer checks again after applying its own disable.
                return (self.current() and self.revision == revision and (
                    not crossed or studio.disabled or studio.same_completed_opening(opening)
                ))

            ok = await life_settings.change(self.owner, op == "enable", current=current)
        elif op in ("work", "leisure"):
            ok = studio.desk.select(op)
        elif life_settings.fields(self.owner)["creation_enabled"] is not True or studio.disabled:
            ok = False
        elif op == "archive":
            result, entry = await self._browse(offset)
            if result == "ok":
                self._retire_card()
            await self.publish(op, result, archive_request=archive_request, archive=entry)
            return
        elif op == "feedback":
            input_revision = self.owner.input_revision
            ok = await studio.reconsider(feedback, authorized=self.current)
            if ok and self.current() and self.owner.input_revision == input_revision:
                self._retire_card()
            if not ok and studio.settled_draft() is not None and not self._fresh(revision):
                await self.publish(op, "stale")
                return
        elif op in _EDITS:
            edit = _edit(studio, op, message)
            ok = edit is not None and await studio.update_agenda(edit, authorized=self.current)
        elif op in ("choose_cover", "choose_journal"):
            ok = await studio.choose(op.removeprefix("choose_"), authorized=self.current)
        elif op in _READS:
            request_id = await self._show(op)
            ok = request_id is not None
        elif op in ("compare", "review"):
            self.plan_requested = True
            ok = True
        else:
            return
        await self.publish(op, "ok" if ok else "unavailable", request_id,
                           work_request=work_request, archive_request=archive_request, requested_at=requested_at)


def visible(studio) -> bool:
    """A live controlling page has requested a studio projection."""
    view = studio.owner.component("life_surface")
    return bool(view and view.studio is studio and view.page and view.page.current())


def changed(studio, *, review_changed=False):
    """Called after a studio transition/commit or completion of a requested judgment."""
    surface = studio.owner.component("life_surface")
    if surface is not None and surface.studio is studio:
        surface.changed(review_changed=review_changed)


async def handle(manager, websocket, message, *, available=lambda: True):
    """A single controller subscription, with per-page serialization outside the voice receive loop."""
    controller = Controller(manager)
    if controller.socket is not websocket or not controller.current(manager) or not available():
        return
    op = message.get("op")
    if not isinstance(op, str):
        return
    owner = get_runtime(manager)
    studio = owner and owner.component("life")
    if not studio:
        return
    surface = owner.component("life_surface")
    if surface is None:
        if op != "sync":
            return
        surface = owner.attach("life_surface", _Surface(studio))
    page = surface.page
    if not page or not page.current():
        if op != "sync":
            return
        surface.revoke()
        surface.page = page = _Page(surface, controller, available)
    # Capture what the button offered before waiting on the page or the
    # writer. A duplicate can read a pending/ready review, never repurchase it.
    work_request = _request_tag(message.get("work_request")) if op == "work" else None
    requested_at = prior = None
    if op == "review":
        prior = page.last and page.last["plan"]
        if not prior or prior["status"] == "available":
            requested_at = issues.monotonic()
    # Order the album against chat at receipt, before a slow page operation can delay it.
    chat_through = owner.input_revision
    async with page.lock:
        if not page.current():
            return
        try:
            await page.act(op, message, chat_through=chat_through, work_request=work_request,
                           requested_at=requested_at, prior=prior)
        except TimeoutError:
            pass  # Wait for the next explicit sync. Never resend a card or a discovery.
        except Exception:
            _log.warning("Local studio action unavailable")
            # The socket may already be gone. Attempt one failure notice, never replay the action.
            with suppress(Exception):
                tag = _request_tag(message.get("memory_request")) if op == "show_source" else None
                await page.publish(op, "unavailable", work_request=work_request,
                                   archive_request=_archive_request(message), memory_request=tag)
