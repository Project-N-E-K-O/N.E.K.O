"""Quiet studio updates for the current controller. Never start a chat turn."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from uuid import uuid4

from config.ws_events import WsEventType
from main_logic import hobby_preview
from main_logic.hobby_ledger import known_title

from . import expression, install_life, life_planning, life_settings
from .action_confirm import Controller
from .life_agenda import NamingEdit, cover_title_pair
from .runtime import get_runtime

_log = logging.getLogger(__name__)
_READS = ("show_book", "show_work", "show_reserved")
_EDITS = ("reserve", "reschedule", "postpone", "cancel", "choose", "restore")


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
        self.worker = None

    def observe(self):
        work = self.studio.work
        if not work or not work.complete:
            self.draft = work and work.id
            self.pending = None
        elif self.draft == work.id:
            self.draft = None
            self.pending = work.id

    def revoke(self):
        self.page = None
        if self.worker:
            self.worker.cancel()

    def changed(self):
        if self.studio.writing:
            return
        self.observe()
        if self.page and self.page.current() and self.worker is None:
            self.worker = asyncio.create_task(self._push(), name="neko-studio-view")

    async def _push(self):
        page = self.page
        try:
            async with page.lock:
                self.worker = None
                await page.publish()
        except Exception:
            # No retries or user-facing status from a background observation.
            _log.warning("Studio snapshot unavailable")
        finally:
            if self.worker is asyncio.current_task():
                self.worker = None


class _Page:
    def __init__(self, surface, controller):
        self.surface = surface
        self.studio = surface.studio
        self.owner = self.studio.owner
        self.controller = controller
        self.generation = self.owner.reload_generation
        self.lock = asyncio.Lock()
        self.revision = self.version = self.last = None
        self.plan_requested = False
        self.discovery = self.card = None

    def current(self):
        return (self.surface.page is self and self.owner.current()
                and self.owner.reload_generation == self.generation
                and self.controller.current(self.owner.manager))

    def _version(self):
        studio = self.studio
        work = studio.work
        agenda = studio.settled_agenda()
        return (studio.today(), studio.desk.mode, studio.working,
                (work.id, work.selection, work.stage, work.title) if work else None,
                agenda and agenda.revision, life_settings.fields(self.owner))

    def _fresh(self, revision):
        return (self.current() and revision is not None and revision == self.revision
                and not self.studio.writing and self.version == self._version())

    async def publish(self, op=None, result=None, request_id=None):
        if not self.current():
            return
        studio, surface = self.studio, self.surface
        if studio.writing:
            if not op:
                return
            await studio.settle()
            if not self.current():
                return
            if studio.writing:
                result = "unavailable"
        version = self._version()
        if version != self.version:
            self.revision, self.version = uuid4().hex, version
            self.card = self.discovery = None
        settings = version[-1]
        enabled = settings["creation_enabled"] is True and not studio.disabled and not studio.writing
        work = studio.work if enabled else None
        agenda = studio.settled_agenda() if enabled else None
        can_compare = bool(agenda and agenda.journal and agenda.cover and agenda.naming_cover == agenda.cover)
        if not can_compare:
            self.plan_requested = False
        plan = None
        if self.plan_requested:
            plan = life_planning.plan(self.owner, request=op == "review" and result == "ok")
        if op in ("compare", "review") and result == "ok" and not plan:
            result = "unavailable"
        view = None
        if work and known_title(work.kind, work.title):
            view = dict(kind=work.kind, stage=work.stage, complete=work.complete, title=work.title)
        discover = False
        if surface.pending and studio.desk.mode == "leisure":
            # Spend the single opportunity even when muted. A send is not a display receipt.
            discover = bool(view and work.complete and surface.pending == work.id and not studio.working
                            and studio.desk.read()["initiative"] != "quiet")
            surface.pending = None
        frame = WsEventType.LIFE_SURFACE.frame(
            lanlan_name=self.owner.manager.lanlan_name, revision=self.revision,
            mode=studio.desk.mode, working=bool(studio.working and work and not work.complete),
            work=view, discover=False, can_compare=can_compare, plan=plan,
            **settings, **_naming(agenda, studio.today()),
        )
        if not op and not discover and frame == self.last:
            return
        self.last = frame
        payload = {**frame, "discover": discover}
        if op:
            payload.update(op=op, result=result)
        if request_id:
            payload["request_id"] = request_id
        await self.controller.socket.send_json(payload)
        if discover and self.current():
            self.discovery = self.revision
            surface.sent = work.id

    async def _show(self, op):
        """Read verified originals off-loop and recheck the same page before rendering."""
        turn = expression.Turn(self.owner, "", "text", self.owner.input_revision)
        revision = self.revision
        studio = self.studio
        if op == "show_reserved":
            agenda = studio.settled_agenda()
            if not agenda or not agenda.naming_cover:
                return None
            cover = await asyncio.to_thread(hobby_preview.read_reserved_cover, studio.identity, agenda.naming_cover.id)
            parts, sample = install_life.blocks(cover.kind, cover.title, cover.content), None
        else:
            if op == "show_work" and not studio.work:
                return None
            parts, sample = await asyncio.to_thread(studio.card, op)
        if not parts or not turn.current() or not self._fresh(revision):
            return None
        request = "hobby:life:" + uuid4().hex
        sent = await self.owner.manager.render_chat_blocks(
            parts, request_id=request, source="system", source_name="N.E.K.O.",
        )
        if not sent or not turn.current() or not self._fresh(revision):
            return None
        self.card = request, turn, sample, op
        return request

    def _receipt(self, op, message):
        if not self._fresh(message.get("revision")):
            return
        if op == "displayed" and self.discovery == self.revision:
            self.discovery = None
            self.surface.displayed = self.surface.sent
        elif op == "opened" and self.card and self.card[0] == message.get("request_id"):
            request, turn, sample, source = self.card
            self.card = None
            if turn.current():
                self.surface.opened = request
                self.studio.opened(turn, sample, controller=self.controller)
                if source == "show_work":
                    self.surface.pending = None

    async def act(self, op, message):
        studio = self.studio
        revision = message.get("revision")
        if op in ("opened", "displayed"):
            self._receipt(op, message)
            return
        request_id = None
        if op == "sync":
            await life_settings.load(self.owner)
            if self.current() and not studio.writing and studio.work is None:
                await studio.refresh()
            if self.current() and not studio.writing:
                self.surface.observe()
            ok = True
        elif not self._fresh(revision):
            await self.publish(op, "stale")
            return
        elif op in ("enable", "disable"):
            ok = await life_settings.change(
                self.owner, op == "enable", current=lambda: self.current() and self.revision == revision,
            )
        elif op in ("work", "leisure"):
            ok = studio.desk.select(op)
        elif life_settings.fields(self.owner)["creation_enabled"] is not True or studio.disabled:
            ok = False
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
        await self.publish(op, "ok" if ok else "unavailable", request_id)


def visible(studio) -> bool:
    """A live controlling page has requested a studio projection."""
    view = studio.owner.component("life_surface")
    return bool(view and view.studio is studio and view.page and view.page.current())


def changed(studio):
    """Called after a studio transition/commit or completion of a requested judgment."""
    surface = studio.owner.component("life_surface")
    if surface is not None and surface.studio is studio:
        surface.changed()


async def handle(manager, websocket, message):
    """A single controller subscription, with per-page serialization outside the voice receive loop."""
    controller = Controller(manager)
    if controller.socket is not websocket or not controller.current(manager):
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
        surface.page = page = _Page(surface, controller)
    async with page.lock:
        if not page.current():
            return
        try:
            await page.act(op, message)
        except Exception:
            _log.warning("Local studio action unavailable")
            try:
                await page.publish(op, "unavailable")
            except Exception:
                pass
