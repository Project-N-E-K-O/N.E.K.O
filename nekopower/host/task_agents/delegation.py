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

"""Leader hand-over, child task agents, session/file holds, and working-directory resolution.

Method-only mixin: every instance attribute is initialized in
``TaskAgentManager.__init__`` (``nekopower.host.task_agents.manager``).
"""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from nekopower.host import task_agents as _task_agents_facade
from nekopower.host.ledger import Commission, Session
from nekopower.host.paths import DEFAULT_PROJECT
from nekopower.host.permissions import OPEN_SESSION, PermissionDecision
from nekopower.runtime_drivers import TranscriptReason, legacy_transcript_reason
from .lifecycle import ActiveSetFence
from .types import (
    logger,
    LEAD_NAME,
    _NO_PLACE_REASON,
    _SHUT_DOWN_REASON,
    _STILL_WORKING,
    _Session,
    _Found,
    _WorkdirHold,
    _has_transcript,
    _has_files,
)


class DelegationMixin:
    """Leader hand-over, child task agent, and session-hold methods."""

    # -- child task agents ----------------------------------------------------

    async def _team(self, session_id: str) -> tuple[Commission | None, list[Commission]]:
        """Return the lead of the caller's team and the task agents the lead started."""
        commission = await self._ledger.get(session_id)
        if commission is None:
            return None, []
        lead = commission
        if commission.parent_id is not None:
            lead = await self._ledger.get(commission.parent_id) or commission
        members = await self._ledger.select(parent_id=lead.id, oldest_first=True)
        return lead, members

    async def _member(self, session_id: str, name: str) -> Commission | None:
        lead, members = await self._team(session_id)
        if lead is None:
            return None
        if name == LEAD_NAME:
            return lead
        return next((member for member in members if member.name == name), None)

    async def _may_open(
        self, commission_id: str, detail: dict[str, Any], *, ahead: bool = False
    ) -> PermissionDecision:
        """Return whether another task agent that changes files may be opened for a commission (``OPEN_SESSION``).

        ``ahead`` of the call that opens it (``_rule_on_host_tool``), what
        is decided is kept for that call, which is answered by it where it
        asks about the same and does not ask again; kept as long as what
        the gateway rules on ahead of a call is, and for one call.
        """
        from config.nekopower_settings import GATEWAY_CLEARED_CALL_SECONDS

        ruled = self._open_rulings.pop(commission_id, None)
        if not ahead and ruled is not None and ruled[0] == detail and asyncio.get_running_loop().time() < ruled[2]:
            return ruled[1]
        decision = await self._permissions.check(commission_id, OPEN_SESSION, detail=detail)
        if ahead and commission_id in self._sessions:
            until = asyncio.get_running_loop().time() + GATEWAY_CLEARED_CALL_SECONDS
            self._open_rulings[commission_id] = (detail, decision, until)
        return decision

    def on_its_way_to(self, session_id: str) -> bool:
        """Whether a commission is being handed over to a session and is not that session's on record yet.

        Made for it a moment ago (``_hand_over``), handed over by a
        session that is still at it, or handed on with that session
        let go of already (``_handed_over``). Such a
        member is neither merged nor dismissed: the commission would
        be written into its session all the same.
        """
        return (
            session_id in self._made_for_hand_over
            or session_id in self._handing_to.values()
            or any(live.handing_over is not None and live.handing_over[0] == session_id for live in self._sessions.values())
        )

    async def merge(self, session_id: str, into_session_id: str, *, by: str, told: bool = False) -> dict[str, Any]:
        """Merge one member of a project into another (``Ledger.merge_agents``), and have what waited for it wait for the other.

        ``by`` says who merges them (``ledger.PRESET_CHANGERS``), always
        given. The commissions that were queued for the one that goes
        and never started are the other's on record and here alike, and
        none of them starts between the two: nothing starts in the
        session of the one that goes while this is under way. One that
        is being opened this moment is at work (``at_work``), whatever
        the record says of it yet. The one that stays is told of it with
        the next commission that starts in its session
        (``_took_over_said``), unless ``told`` says it knows.

        Returns ``{"session_id", "merged", "name", "commissions"}``: the
        session of the one that stays, the session the other worked in
        and what it was called, and the commissions that passed on.
        Raises ``LookupError`` for a session that is not on record and
        ``ValueError`` with a code of ``Ledger.merge_agents``. Whoever
        calls this holds what members of a project are made under
        (``Families.placing``).
        """
        if self._held_by.get(session_id) is not None or session_id in self._merging:
            raise ValueError("at_work")
        if self.on_its_way_to(session_id):
            # A commission is on its way to it (handed over, and not there yet): the one that
            # hands it over would write it into this session all the same.
            raise ValueError("at_work")
        if any(asking.main == session_id for asking in self._asking_beside.values()):
            # The user is being asked whether another member is to do what waits for it: that
            # commission is at no session on record meanwhile, and goes back to this one when
            # they say no. Not merged until that is answered.
            raise ValueError("at_work")

        async def carried_out() -> tuple[Any, Any, list[str]]:
            now, was, passed = await self._ledger.merge_agents(session_id, into_session_id, by=by, told=told)
            if now is None or was is None:
                raise LookupError(session_id if await self._ledger.get_session(session_id) is None else into_session_id)
            # With nothing awaited since the record was written: what waited for the one waits for
            # the other, behind what waits for that one already (the queue is one for all sessions,
            # and what is first in it for a session starts first there).
            taken = {commission_id for commission_id in passed if commission_id in self._session_of}
            waits = [commission_id for commission_id in self._queue if self._session_of.get(commission_id) == now.id]
            if taken and waits:
                order = list(self._queue)
                last = order.index(waits[-1])
                ahead = [commission_id for commission_id in order[:last] if commission_id in taken]
                if ahead:
                    kept_order = [commission_id for commission_id in order if commission_id not in ahead]
                    at = kept_order.index(waits[-1]) + 1
                    self._queue.clear()
                    self._queue.extend([*kept_order[:at], *ahead, *kept_order[at:]])
            for commission_id in taken:
                self._session_of[commission_id] = now.id
            # Who changes files in the project is looked at again: the one that went does no more.
            self._unnote_writer(was.id)
            await self._note_writer(now.id)
            return now, was, list(passed)

        def let_go(done: "asyncio.Future[Any]") -> None:
            self._merging.discard(session_id)
            self._merges.discard(done)
            if not done.cancelled():
                # (Looked at, so that one nobody waits for any more is not reported as never retrieved.)
                done.exception()
            if self._queue and len(self._sessions) < self.limit and not self._closed:
                self._spawn(self._start_next())

        # The record and what waits here are written as one: whoever asked for it may stop
        # waiting (its request is cancelled), and the record may be written all the same. It is
        # gone through to the end then, and nothing starts in the session of the one that goes
        # until it is.
        self._merging.add(session_id)
        work = asyncio.ensure_future(carried_out())
        # (What the host waits for before it closes the ledger, as it shuts down.)
        self._merges.add(work)
        work.add_done_callback(let_go)
        now, was, passed = await asyncio.shield(work)
        return {"session_id": now.id, "merged": was.id, "name": was.name, "commissions": list(passed)}

    # -- who works on a project, as a task agent proposes it ----------------

    async def _cb_staff(self, session_id: str, payload: dict[str, Any], *, ahead: bool = False) -> dict[str, Any]:
        """Carry out a tool of the group ``staff`` (``more_tools``): a change to who works on a project that a task agent proposes.

        ``payload`` is ``{"tool", "arguments"}``. ``hand`` hands the
        commission the caller is at over to a member of its project
        (``_cb_hand_over``, which a leader reaches by its own tool).
        ``open`` opens a new member for a piece of work of its own
        (``_staff_open``), which the user allows as any new member.
        The others change who works there: ``merge``, ``retire``,
        ``duty``, ``leader`` and, for a session of no project,
        ``project``. Each of those is put to the user first, every
        time (``STAFFING``: nothing allows it for good), and is carried
        out as things stand once they answered: whom it is about may
        have been dismissed, merged or given work meanwhile, which the
        ledger looks at as it writes.

        Not for a task agent another one started, nor for a copy: the
        host withholds the tool from both. ``ahead`` of the call
        (``_rule_on_host_tool``) the user is asked what the call would
        ask, and nothing is changed.
        """
        from config.prompts import prompts_nekopower_brain as texts

        tool = str(payload.get("tool") or "")
        arguments = payload.get("arguments")
        arguments = dict(arguments) if isinstance(arguments, dict) else {}
        if tool == "hand":
            return await self._cb_hand_over(session_id, arguments, ahead=ahead)
        commission_id = self._at_work_in(session_id)
        live = self._sessions.get(commission_id)
        commission = await self._ledger.get(commission_id)
        caller = await self._ledger.get_session(session_id)
        if (
            live is None
            or commission is None
            or caller is None
            or commission.parent_id is not None
            or commission.source == "ask"
            or commission.session_id != caller.id
            or caller.kind not in ("project", "line", "single")
        ):
            raise RuntimeError(texts.STAFF_NOT_FOR_THIS)
        carry_out = {
            "open": self._staff_open,
            "merge": self._staff_merge,
            "retire": self._staff_retire,
            "duty": self._staff_duty,
            "leader": self._staff_leader,
            "project": self._staff_project,
        }.get(tool)
        if carry_out is None:
            raise RuntimeError(f"no tool {tool!r} in the group staff")
        return await carry_out(commission, caller, arguments, ahead)

    # -- the plugins a project writes in the plugin workbench ---------------

    async def _cb_plugins(self, session_id: str, payload: dict[str, Any], *, ahead: bool = False) -> dict[str, Any]:
        """Carry out a tool of the group ``plugins`` (``more_tools``) for a task agent of a project (``PluginDesk``).

        ``payload`` is ``{"tool", "arguments"}``. Only for a commission
        filed under a project (not ``_daily``) and not for a copy that
        answers a question: the plugins it may touch are the ones the
        workbench binds to that project. ``ahead`` of the call
        (``_rule_on_host_tool``, dsh) only what the call would ask the
        user is asked.
        """
        tool = str(payload.get("tool") or "")
        arguments = payload.get("arguments")
        arguments = dict(arguments) if isinstance(arguments, dict) else {}
        commission_id = self._at_work_in(session_id)
        commission = await self._ledger.get(commission_id)
        caller = await self._ledger.get_session(session_id)
        if (
            commission is None
            or commission.source == "ask"
            or commission.parent_id is not None
            or self._sessions.get(commission_id) is None
            or caller is None
            or commission.session_id != caller.id
        ):
            # (Withheld from a copy and from a task agent another one started: ``_CHILD_DISABLED_TOOLS``.)
            raise RuntimeError("the plugin tools are not for this session")
        # Nor for a preset without them (one that reads only; one that writes no file makes none):
        # refused here as well, whatever the session was opened with.
        withheld = (await self._template_of(caller)).withheld()
        if "plugins" in withheld or tool in withheld:
            raise RuntimeError(f"{tool or 'the plugin tools'} is not for this session's preset")
        project = commission.project
        if not project or project == DEFAULT_PROJECT:
            raise RuntimeError(
                'the plugin tools are for a task agent of a project: make one first with the staff tool project '
                'and plugin "new" (or the id of a workbench plugin to take)'
            )
        found = await self._space.get_project(project) if self._space is not None else None
        message = await self.plugin_desk.carry_out(
            commission,
            tool,
            arguments,
            project=project,
            workdir=getattr(found, "workdir", None) or None,
            ahead=ahead,
            own_workdir=commission.workdir or caller.workdir or None,
        )
        return {"message": message}

    async def _staff_open(
        self, commission: Commission, caller: Session, arguments: dict[str, Any], ahead: bool
    ) -> dict[str, Any]:
        """Open a new member of the caller's project for a piece of work of its own, the caller going on with its commission.

        What the lasting layer has for "start another session on this,
        and tell me when it is done". The caller keeps its commission
        (``hand`` gives it away; a task agent started with ``subagent``
        is gone when it hands back, where this one stays and takes
        later work in its area). Put together from what is there:

        * the member is made as one a commission is handed to is
          (``_hand_over``): of the preset named, a worker when none is;
          the user's to allow (``OPEN_SESSION``, asked first as shipped);
          no more than a project may have; where it changes files, with
          a place of its own to do so beside the others where one can be
          made (``seat_of_new_member``), and else one at a time. One
          at a time with a caller that changes files in the project's
          directory itself (by its seat, or having had to do without a
          worktree), it starts once the caller's turn is over: a
          commission whose run ended to wait holds no place there. The
          caller is told so;
        * its work is the brief, written to it as a note
          (``_cb_session_send``): a commission of its own is filed for
          it, which it reports on as on any, and the note is framed as
          no word of the user's and counted as every note is;
        * the caller is woken once when that work is over
          (``notify_when_done``), with what came of it.

        What would refuse the note is looked at before the user is
        asked, as far as it can be told then. ``ahead`` of the call
        (``_rule_on_host_tool``) the user is asked and nothing is made.
        """
        from config import nekopower_settings as settings
        from config.prompts import prompts_nekopower_brain as texts
        from nekopower.host.templates import TemplateError, model_name
        from utils.tokenize import acount_tokens

        project = self._in_project(caller)
        leads = caller.kind == "project"
        brief = str(arguments.get("brief") or "").strip()
        if not brief:
            raise RuntimeError(texts.STAFF_OPEN_NO_BRIEF)
        tokens = await acount_tokens(brief)
        if tokens > settings.SESSION_MESSAGE_MAX_TOKENS:
            raise RuntimeError(texts.STAFF_OPEN_TOO_LONG.format(tokens=tokens, limit=settings.SESSION_MESSAGE_MAX_TOKENS))
        if int(commission.chain_depth or 0) + 1 > settings.SESSION_MESSAGE_MAX_DEPTH:
            raise RuntimeError(texts.STAFF_OPEN_TOO_DEEP)
        duty = " ".join(str(arguments.get("description") or "").split()) or commission.title
        preset = await self._preset_wanted(commission, arguments.get("preset")) or "worker"
        try:
            template = await asyncio.to_thread(self.templates.resolve, preset, project)
            if leads:
                # A member a leader makes is the leader's, as one it hands a commission to.
                template = template.under(await self._template_of(caller))
        except TemplateError as exc:
            raise RuntimeError(f"the preset {preset!r} cannot be used: {exc}") from exc

        async def room() -> None:
            members = await self._ledger.members(caller.lanlan_name, project)
            taking = [member for member in members if await self._ledger.session_alive(member)]
            if len(taking) >= settings.PROJECT_MEMBERS_MAX:
                raise RuntimeError(
                    texts.HAND_OVER_TOO_MANY_MEMBERS.format(
                        most=settings.PROJECT_MEMBERS_MAX, names=", ".join(member.name for member in taking)
                    )
                )

        await room()
        seat = await self.seat_of_new_member(project) if template.changes_files else ""
        # Whether it is to change files where the caller does, and so after the caller's turn.
        # A caller that works in a worktree of its own is in nobody's way. One that changes
        # files in the project's directory is (its seat, or it had to do without a worktree for
        # this commission: told as where it is noted as one that writes there,
        # ``_works_in_tree``): with a worktree of its own the new member works beside it;
        # without one (it is to be the directory's own, or none would be made) it works there
        # as well, one at a time. That is no reason not to open it: the caller ends its turn to
        # wait, its commission rests and holds no place, and the member starts. It is told.
        after_the_caller = (
            template.changes_files
            and not leads
            and await self._changes_files_at_work(caller, commission.id)
            and not await self._works_in_tree(caller)
            and not (seat == "tree" and await self.tree_possible(project, await self._project_workdir(caller)))
        )
        detail = {"tool": "open", "title": f"{duty} <- {commission.title}", "preset": preset, "by": caller.name}
        decision = await self._may_open(commission.id, detail, ahead=ahead)
        if not decision.allow:
            raise RuntimeError(texts.STAFF_OPEN_NOT_ALLOWED.format(reason=decision.reason or "declined"))
        if ahead:
            return {}
        # The user may have taken a while: looked at once more.
        live = self._sessions.get(commission.id)
        stands = await self._ledger.get(commission.id)
        if live is None or live.closing or live.handing_over is not None or stands is None or stands.status != "working":
            raise RuntimeError(texts.STAFF_NOT_AT_WORK)
        workdir = caller.workdir if leads else await self._project_workdir(caller)
        async with self.families.placing:
            # Counted once more as it is made, as where a commission is handed to a new member.
            await room()
            target = await self._ledger.create_session(
                name=await self._ledger.member_name(caller.lanlan_name, project, f"{project}/{model_name(preset)}"),
                lanlan_name=caller.lanlan_name,
                kind="line",
                project=project,
                workdir=workdir,
                parent_id=caller.id if leads else None,
                preset=preset,
                duty=duty,
                seat=seat,
                adhoc=1,
            )

        async def _cleanup_unbriefed_shell() -> bool:
            try:
                async with self.families.placing:
                    if self.on_its_way_to(target.id):
                        return False
                    return await self._ledger.discard_unbriefed_session(target.id)
            except Exception:  # noqa: BLE001 - best-effort cleanup; caller still sees the real briefing failure
                logger.warning("discarding unbriefed member session %s failed", target.id, exc_info=True)
                return False

        async def _note_member_opened() -> None:
            try:
                await self._ledger.append_event(
                    commission.id,
                    "member_opened",
                    {
                        "session": target.id,
                        "name": target.name,
                        "preset": preset,
                        "changes_files": bool(template.changes_files),
                    },
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the note is for the record; the member is there all the same
                logger.warning("noting that a member was opened for commission %s failed", commission.id, exc_info=True)

        try:
            await self.settle_model(target)
        except BaseException:
            if not await _cleanup_unbriefed_shell():
                await _note_member_opened()
            raise
        send = self._session_action("message_session", self._cb_session_send)
        try:
            await send(caller.id, {"to": target.id, "message": brief, "notify_when_done": True})
        except asyncio.CancelledError:
            if not await _cleanup_unbriefed_shell():
                await _note_member_opened()
            raise
        except Exception as exc:  # noqa: BLE001 - remove unbriefed empty shell so it never holds a slot
            # As a call that failed: nothing was set going that the caller could wait for, and a
            # turn that ends with nothing said after it came to nothing (``_only_waiting_remains``
            # of the runtime looks past calls that failed).
            removed = await _cleanup_unbriefed_shell()
            if not removed:
                await _note_member_opened()
            template_text = texts.STAFF_OPEN_BRIEF_FAILED if removed else texts.STAFF_OPENED_NOT_BRIEFED
            raise RuntimeError(template_text.format(name=target.name, reason=exc)) from exc
        await _note_member_opened()
        said = texts.STAFF_OPENED.format(name=target.name, hours=round(settings.SESSION_NOTICE_WAIT_SECONDS / 3600))
        return {"message": said + (texts.STAFF_OPENED_AFTER_YOUR_TURN if after_the_caller else "")}

    async def _changes_files_at_work(self, caller: Session, commission_id: str) -> bool:
        """Whether a session can change files in the run it is at: by the tools that run was opened with, whatever its preset says by now."""
        live = self._sessions.get(commission_id)
        opened = live.changes_files if live is not None and live.session_id == caller.id else None
        if opened is not None:
            return bool(opened)
        return bool((await self._template_of(caller)).changes_files)

    def _in_project(self, caller: Session) -> str:
        """Return the project a session leads or is a member of; raises for one of none."""
        from config.prompts import prompts_nekopower_brain as texts
        from nekopower.host.paths import DEFAULT_PROJECT

        if caller.kind not in ("project", "line") or not caller.project or caller.project == DEFAULT_PROJECT:
            raise RuntimeError(texts.STAFF_NOT_IN_A_PROJECT)
        return str(caller.project)

    async def _staff_member(self, caller: Session, named: Any, *, tool: str, own: bool = False) -> Session:
        """Return the member of the caller's project a task agent names, by its id or its name; raises for none.

        Not the caller itself unless ``own``; never the project's
        leader, which is no member. Of those of a name, the one that
        still takes work.
        """
        from config.prompts import prompts_nekopower_brain as texts

        project = self._in_project(caller)
        wanted = " ".join(str(named or "").split())
        members = await self._ledger.members(caller.lanlan_name, project)
        found = [member for member in members if member.id == wanted] or [
            member for member in members if member.name == wanted
        ]
        if not found:
            lead = await self._ledger.lead_session(caller.lanlan_name, project)
            if lead is not None and wanted in (lead.id, lead.name):
                raise RuntimeError(texts.STAFF_NOT_THE_LEAD)
            names = ", ".join(member.name for member in members if member.id != caller.id) or "none"
            raise RuntimeError(texts.STAFF_NO_MEMBER.format(name=wanted, names=names))
        target = found[0]
        for member in found:
            if await self._ledger.session_alive(member):
                target = member
                break
        if target.id == caller.id and not own:
            raise RuntimeError(texts.STAFF_NOT_YOURSELF.format(tool=tool))
        return target

    async def _may_staff(
        self, commission: Commission, detail: dict[str, Any], *, ahead: bool = False
    ) -> PermissionDecision:
        """Put a change to who works on a project to the user, for a task agent that proposes it; returns what they said.

        Asked each time (``STAFFING``); what they said is on record
        with the commission (``staffing``), allowed or declined. Not
        asked, and refused, where they declined the same of the same
        member lately (``STAFFING_DECLINED_COOLDOWN_SECONDS``), where
        the same was proposed for this commission already, or where as
        many were proposed for the project today as may be
        (``STAFFING_PER_PROJECT_DAILY``). ``ahead`` of the call
        (``_rule_on_host_tool``), what is decided is kept for that
        call, which is answered by it where it asks about the same.
        """
        from config import nekopower_settings as settings
        from config.prompts import prompts_nekopower_brain as texts
        from nekopower.host.permissions import DENIED_BY_USER, STAFFING

        ruled = self._staff_rulings.pop(commission.id, None)
        if not ahead and ruled is not None and ruled[0] == detail and asyncio.get_running_loop().time() < ruled[2]:
            return ruled[1]
        # Asked ahead of this very call and allowed, and the call came too late for that to
        # hold: the user is asked anew, and it is not refused as one that was proposed already
        # (what was allowed then was never carried out).
        late = not ahead and ruled is not None and ruled[0] == detail and ruled[1].allow
        action, project = str(detail.get("action") or ""), detail.get("project")
        member = str(detail.get("member_id") or "")
        now = self._ledger._clock()
        place = (commission.lanlan_name, str(project or ""))
        proposing = (commission.id, action)
        # What is on record and what the user is being asked about this moment are looked at as
        # one, and so are put on record and let go of (below): between the two, one that is
        # answered and not on record yet would be counted as neither by another that proposes.
        async with self._staff_counting:
            if await self._ledger.staffing_declined(
                commission.lanlan_name, project, action,
                since=now - settings.STAFFING_DECLINED_COOLDOWN_SECONDS, member=member,
            ):
                raise RuntimeError(texts.STAFF_DECLINED_LATELY)
            if not late and await self._ledger.staffing_asked(
                commission.lanlan_name, project, since=0.0, commission_id=commission.id, action=action
            ):
                raise RuntimeError(texts.STAFF_ONCE.format(tool=action))
            asked = await self._ledger.staffing_asked(commission.lanlan_name, project, since=now - 86400.0)
            if proposing in self._staff_proposing:
                # The same is being put to the user for this commission this moment (two calls
                # at once): not on record yet, and proposed once all the same.
                raise RuntimeError(texts.STAFF_ONCE.format(tool=action))
            # Those the user is being asked about this moment count as well: they are on record
            # only once answered, and two members that propose at once are not both let through.
            if asked + self._staff_asking.get(place, 0) >= settings.STAFFING_PER_PROJECT_DAILY:
                raise RuntimeError(texts.STAFF_TOO_MANY.format(most=settings.STAFFING_PER_PROJECT_DAILY))
            self._staff_asking[place] = self._staff_asking.get(place, 0) + 1
            self._staff_proposing.add(proposing)
        counted = True

        def let_go() -> None:
            nonlocal counted
            if not counted:
                return
            counted = False
            self._staff_proposing.discard(proposing)
            left = self._staff_asking.get(place, 0) - 1
            if left > 0:
                self._staff_asking[place] = left
            else:
                self._staff_asking.pop(place, None)

        try:
            decision = await self._permissions.ask_each_time(commission.id, STAFFING, detail=detail)
            if decision.allow or decision.reason == DENIED_BY_USER:
                async with self._staff_counting:
                    await self._ledger.append_event(
                        commission.id,
                        "staffing",
                        {
                            "action": action, "project": project, "member": member, "by": "session",
                            "outcome": "allowed" if decision.allow else "declined",
                            # Whom it is about and, of a merge, into whom: by name, for a page to say.
                            "name": str(detail.get("member") or ""), "into": str(detail.get("into") or ""),
                        },
                    )
                    # On record by now, and counted as that from here on.
                    let_go()
        finally:
            # (Not answered by the user, or not put on record: nothing of it counts any more.)
            let_go()
        if ahead and commission.id in self._sessions:
            from config.nekopower_settings import GATEWAY_CLEARED_CALL_SECONDS

            until = asyncio.get_running_loop().time() + GATEWAY_CLEARED_CALL_SECONDS
            self._staff_rulings[commission.id] = (detail, decision, until)
        return decision

    async def _staff_allowed(self, commission: Commission, detail: dict[str, Any], ahead: bool) -> bool:
        """Ask the user about a change a task agent proposes; raises when it is not allowed, False when asked ahead of the call.

        True when it is to be carried out now. The user may have taken
        a while: the commission is looked at once more, and what is
        changed is looked at by whoever changes it.
        """
        from config.prompts import prompts_nekopower_brain as texts

        live = self._sessions.get(commission.id)
        decision = await self._may_staff(commission, detail, ahead=ahead)
        if ahead:
            return False
        if not decision.allow:
            raise RuntimeError(texts.STAFF_DECLINED.format(reason=decision.reason or "declined"))
        stands = await self._ledger.get(commission.id)
        now = self._sessions.get(commission.id)
        if now is None or now is not live or now.closing or stands is None or stands.status != "working":
            raise RuntimeError(texts.STAFF_NOT_AT_WORK)
        return True

    @staticmethod
    def _staff_refusal(code: Any, name: str) -> RuntimeError:
        from config.prompts import prompts_nekopower_brain as texts

        said = texts.STAFF_REFUSALS.get(str(code))
        return RuntimeError(texts.STAFF_NOT_DONE.format(reason=said.format(name=name) if said else str(code)))

    @staticmethod
    def _staff_reason(arguments: dict[str, Any], key: str = "reason") -> str:
        from config.nekopower_settings import HAND_OVER_BRIEF_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        return truncate_to_tokens(" ".join(str(arguments.get(key) or "").split()), HAND_OVER_BRIEF_MAX_TOKENS // 8)

    async def _staff_merge(
        self, commission: Commission, caller: Session, arguments: dict[str, Any], ahead: bool
    ) -> dict[str, Any]:
        """Merge one member of the caller's project into another, once the user allowed it (``merge``)."""
        from config.prompts import prompts_nekopower_brain as texts

        gone = await self._staff_member(caller, arguments.get("member"), tool="merge")
        if arguments.get("into"):
            stays = await self._staff_member(caller, arguments.get("into"), tool="merge", own=True)
        elif caller.kind == "line":
            stays = caller
        else:
            raise RuntimeError(texts.STAFF_NEEDS_INTO)
        if stays.id == gone.id:
            raise self._staff_refusal("not_mergeable", gone.name)
        detail = {
            "tool": "staff", "action": "merge", "title": self._staff_reason(arguments), "by": caller.name,
            "member": gone.name, "into": stays.name, "project": caller.project, "member_id": gone.id, "into_id": stays.id,
        }
        if not await self._staff_allowed(commission, detail, ahead):
            return {}
        try:
            async with self.families.placing:
                merged = await self.merge(gone.id, stays.id, by="session", told=stays.id == caller.id)
        except (ValueError, LookupError) as exc:
            raise self._staff_refusal(exc, gone.name) from None
        said = texts.STAFF_MERGED.format(name=gone.name, into=stays.name, count=len(merged["commissions"]))
        card = "; ".join(part for part in (gone.title, gone.duty, gone.summary) if part)
        if stays.id == caller.id and card:
            said += " " + texts.STAFF_MERGED_CARD.format(card=card, session=gone.id)
        return {"message": said}

    async def _staff_retire(
        self, commission: Commission, caller: Session, arguments: dict[str, Any], ahead: bool
    ) -> dict[str, Any]:
        """Have a member of the caller's project take no more work, once the user allowed it (``retire``)."""
        from config.prompts import prompts_nekopower_brain as texts

        member = await self._staff_member(caller, arguments.get("member"), tool="retire")
        if member.id in await self._ledger.under_way_in([member.id]) or self._held_by.get(member.id) is not None:
            # It has work: said now, and the user is not asked about what cannot be done.
            raise self._staff_refusal("at_work", member.name)
        detail = {
            "tool": "staff", "action": "retire", "title": self._staff_reason(arguments), "by": caller.name,
            "member": member.name, "project": caller.project, "member_id": member.id,
        }
        if not await self._staff_allowed(commission, detail, ahead):
            return {}
        try:
            async with self.families.placing:
                if self.on_its_way_to(member.id):
                    # Handed a commission while the user was asked: it is at work as good as.
                    raise ValueError("at_work")
                session, agent, _changed = await self._ledger.dismiss_agent(member.id, by="session")
        except ValueError as exc:
            raise self._staff_refusal(exc, member.name) from None
        if session is None or agent is None:
            raise self._staff_refusal("not_dismissable", member.name)
        # (It changes files in the project no longer: what waited for it to be done may start.)
        self._unnote_writer(member.id)
        return {"message": texts.STAFF_RETIRED.format(name=member.name)}

    async def _staff_duty(
        self, commission: Commission, caller: Session, arguments: dict[str, Any], ahead: bool
    ) -> dict[str, Any]:
        """Give a member of the caller's project, or the caller, another preset, once the user allowed it (``duty``)."""
        from config.prompts import prompts_nekopower_brain as texts
        from nekopower.host.ledger import PRESET_OF_KIND
        from nekopower.host.templates import SHADOW, model_name

        if arguments.get("member"):
            target = await self._staff_member(caller, arguments.get("member"), tool="duty", own=True)
        elif caller.kind in ("line", "single"):
            target = caller
        else:
            raise RuntimeError(texts.STAFF_NOT_THE_LEAD)
        wanted = " ".join(str(arguments.get("preset") or "").split())
        listed = await asyncio.to_thread(self.templates.listing, target.project)
        usable = [
            item.name
            for item in listed
            if item.valid and item.name not in (PRESET_OF_KIND["project"], PRESET_OF_KIND["dialogue"], SHADOW)
        ]
        preset = next((name for name in usable if wanted in (name, model_name(name))), None)
        if preset is None:
            raise RuntimeError(texts.STAFF_BAD_PRESET.format(name=wanted, names=", ".join(usable)))
        if preset == target.preset:
            return {} if ahead else {"message": texts.STAFF_DUTY_SAME.format(name=target.name, preset=preset)}
        detail = {
            "tool": "staff", "action": "duty", "title": self._staff_reason(arguments), "by": caller.name,
            "member": target.name, "preset": preset, "project": target.project, "member_id": target.id,
        }
        if not await self._staff_allowed(commission, detail, ahead):
            return {}
        try:
            await self.change_duty(target.id, preset, by="session", commission_id=commission.id, asked=True)
        except (ValueError, LookupError) as exc:
            raise self._staff_refusal(exc, target.name) from None
        return {"message": texts.STAFF_DUTY_CHANGED.format(name=target.name, preset=preset)}

    async def _staff_leader(
        self, commission: Commission, caller: Session, arguments: dict[str, Any], ahead: bool
    ) -> dict[str, Any]:
        """Give the caller's project a leader, once the user allowed it (``leader``)."""
        from config.prompts import prompts_nekopower_brain as texts
        from nekopower.host.families import LEADER_ASKED

        project = self._in_project(caller)
        there = await self._ledger.lead_session(caller.lanlan_name, project)
        if there is not None:
            raise RuntimeError(texts.STAFF_LEADER_THERE.format(name=there.name))
        if not await self.families.may_ask_for_leader(caller.lanlan_name, project):
            # Declined lately for this project, by a rule's question or a member's: or its leader was dismissed.
            raise RuntimeError(texts.STAFF_DECLINED_LATELY)
        detail = {
            "tool": "staff", "action": "leader", "title": project, "project": project, "reason": LEADER_ASKED,
            "by": caller.name, "why": self._staff_reason(arguments),
        }
        if not await self._staff_allowed(commission, detail, ahead):
            return {}
        try:
            # The user may have made a leader and dismissed it while they were asked, or do so
            # this moment: no other is made beside that one, whatever they said to this since
            # (as ``Families.place`` has it). Looked at as it is made, under what one is
            # dismissed under.
            leader, made = await self.families.derive_leader(caller.lanlan_name, project, beside_dismissed=False)
        except LookupError:
            raise RuntimeError(texts.STAFF_PROJECT_NOT_MADE) from None
        except ValueError:
            raise RuntimeError(texts.STAFF_DECLINED_LATELY) from None
        if made:
            await self.settle_model(leader)
            await self._ledger.append_event(
                commission.id,
                "leader_derived",
                {"project": project, "reason": LEADER_ASKED, "session_id": leader.id, "asked": True},
            )
        return {"message": texts.STAFF_LEADER_MADE.format(name=leader.name)}

    async def _staff_project(
        self, commission: Commission, caller: Session, arguments: dict[str, Any], ahead: bool
    ) -> dict[str, Any]:
        """Make a project of what a session of no project works on, once the user allowed it (``project``)."""
        from config.prompts import prompts_nekopower_brain as texts
        from nekopower.host.paths import DEFAULT_PROJECT, safe_segment

        if caller.kind != "single" or (caller.project and caller.project != DEFAULT_PROJECT):
            raise RuntimeError(texts.STAFF_ONLY_LOOSE.format(project=caller.project or ""))
        name = " ".join(str(arguments.get("name") or "").split())
        try:
            if not name or name.startswith(("_", ".")):
                raise ValueError(name)
            safe_segment(name, "project")
        except ValueError:
            raise RuntimeError(texts.STAFF_BAD_NAME.format(name=name)) from None
        description = self._staff_reason(arguments, "description")
        # For a plugin of the workbench: a folder under plugin_dev for new ones, or the folder of
        # one that is there, which becomes the project's (``nekopower.host.plugin_dev``).
        plugin = str(arguments.get("plugin") or "").strip()
        adopted: dict[str, Any] | None = None
        workdir: Callable[[str], Any] | None = None
        if plugin == "new":
            from nekopower.host.plugin_dev import plugin_dev_root

            def workdir(made: str) -> Any:
                return plugin_dev_root() / safe_segment(made, "project")
        elif plugin:
            from nekopower.host.plugin_dev import WorkbenchError

            try:
                adopted = await self.plugin_desk._find(plugin)
            except WorkbenchError as exc:
                raise RuntimeError(f"the plugin workbench did not answer: {exc}") from None
            if adopted is None:
                raise RuntimeError(f"the workbench has no plugin {plugin!r}; plugin is `new` or the id of one it has")
            if adopted.get("familiar_project"):
                raise RuntimeError(f"the plugin {plugin!r} belongs to another project already")
            from pathlib import Path

            folder = Path(str(adopted.get("source_dir") or ""))
            if not folder.is_absolute():
                raise RuntimeError(f"the workbench does not say where the plugin {plugin!r} is")

            def workdir(made: str) -> Any:
                del made
                return folder
        detail = {
            "tool": "staff", "action": "project", "title": description, "by": caller.name, "member": name,
            "project": None, "member_id": name,
        }
        if plugin:
            # What the user is asked names the plugin and the folder that becomes the project's.
            detail["title"] = (
                f"{description} (plugin_dev)" if plugin == "new"
                else f"{description} (plugin {plugin}; folder {adopted.get('source_dir') if adopted else ''})"
            )
        if not await self._staff_allowed(commission, detail, ahead):
            return {}
        if adopted is not None:
            # Looked at again once the user answered: another project may have taken it meanwhile.
            from nekopower.host.plugin_dev import WorkbenchError

            try:
                again = await self.plugin_desk._find(plugin)
            except WorkbenchError as exc:
                raise RuntimeError(f"the plugin workbench did not answer: {exc}") from None
            if again is None or again.get("familiar_project"):
                raise RuntimeError(f"the plugin {plugin!r} is not there any more, or another project took it meanwhile")
        # The name and what it is for, as whoever makes a project of loose task agents reads them
        # (``Families._family_name``): what was suggested last for one of its sessions.
        await self._ledger.append_event(commission.id, "project_suggested", {"name": name, "description": description})
        async with self.families.placing:
            formed = await self.families._form_family((caller.id,), workdir=workdir)
        if formed is None:
            raise RuntimeError(texts.STAFF_PROJECT_NOT_MADE)
        made, members = formed
        await self._ledger.append_event(commission.id, "family_formed", {"project": made.name, "members": members, "by": "session"})
        # It is one of a project's members from here on, at work: looked at as one that may change files there.
        await self._note_writer(caller.id)
        message = texts.STAFF_PROJECT_MADE.format(project=made.name)
        if workdir is not None:
            # You stay in your own folder (nothing you are at is moved); the plugin is written by a
            # member, who starts in the project's folder and has the plugin tools as well.
            message = texts.STAFF_PROJECT_MADE_FOR_PLUGINS.format(project=made.name, folder=made.workdir)
        if adopted is not None:
            from nekopower.host.plugin_dev import WorkbenchError

            try:
                await self.plugin_desk.workbench.set_familiar_project(
                    str(adopted.get("project_id")), made.name, str(made.workdir or "")
                )
            except WorkbenchError as exc:
                message += f" The plugin {plugin} could not be bound to it ({exc}): plugin_adopt binds it."
            else:
                message += f" The plugin {plugin} is the project's; its folder is the project's folder."
        return {"message": message}

    async def _ask_for_leader(
        self, commission_id: str, wanted: Any, still_wanted: Callable[[], bool] | None = None,
        again: dict[str, Any] | None = None,
    ) -> None:
        """Ask the user whether a project gets a leader, a rule of the host being met for a commission; then place it.

        No rule gives a project a leader by itself (the owner,
        2026-11-29): the user is asked each time (``STAFFING``, with
        nothing to allow it for good), before the commission starts
        anywhere. It waits for the answer as one that is asked whether
        another member is to do it does (``_ask_beside``): on record as
        waiting for the user, at no session, and taken back when it is
        stopped or the host shuts down. Answered, it is handed over
        again (``submit``) and placed with what the user said
        (``Families.place``): a leader is made and it is the leader's,
        or it goes to a member as in a project that is to have none.
        ``again`` is what it was handed over with besides
        (``submit``), which it is handed over with again.
        What they said is on record with it (``staffing``): declined,
        nobody is asked about a leader for that project again for a
        while (``Families.may_ask_for_leader``). Where nobody can be
        asked, it is placed as declined, and nothing is on record of a
        refusal.
        """
        from nekopower.host.permissions import DENIED_BY_USER, STAFFING

        asking = self._asking_beside[commission_id]
        derive = False
        try:
            decision = await self._permissions.ask_each_time(
                commission_id,
                STAFFING,
                detail={
                    "tool": "staff", "action": "leader", "title": wanted.project, "project": wanted.project,
                    "reason": wanted.reason, "by": "host",
                },
            )
            if not asking.withdrawn:
                derive = bool(decision.allow)
                if decision.allow or decision.reason == DENIED_BY_USER:
                    await self._ledger.append_event(
                        commission_id,
                        "staffing",
                        {
                            "action": "leader", "project": wanted.project, "reason": wanted.reason, "by": "host",
                            "outcome": "allowed" if decision.allow else "declined",
                        },
                    )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - placed as in a project that gets none
            logger.warning("asking whether the project of commission %s gets a leader failed", commission_id, exc_info=True)
            derive = False
        finally:
            self._asking_beside.pop(commission_id, None)
            self._leader_asks.pop(commission_id, None)
        if asking.withdrawn == "moot" and not self._closed:
            # The user made the project's leader themselves meanwhile (``leader_asks_moot``):
            # placed as things stand, with nothing they said to this on record.
            derive = False
        elif asking.withdrawn or self._closed:
            self._candidates.pop(commission_id, None)
            self._excerpts.pop(commission_id, None)
            if asking.withdrawn != "stopped":
                # The host shuts down: it ends with those that were queued, which it was not among.
                await self._ledger.transition(commission_id, "failed", reason=_SHUT_DOWN_REASON, only_from=("queued", "waiting_user"))
            return
        commission = await self._ledger.get(commission_id)
        if commission is None or commission.status != "queued":
            # Over meanwhile, some other way.
            self._candidates.pop(commission_id, None)
            self._excerpts.pop(commission_id, None)
            return
        if still_wanted is not None and not still_wanted():
            # Not wanted any more by the time they answered (NekoPower was switched off
            # meanwhile): no leader is made for it and it is given to nobody. Whoever handed it
            # over was told it was taken, so what became of it is said here.
            self._candidates.pop(commission_id, None)
            self._excerpts.pop(commission_id, None)
            await self._fail(commission_id, "it was not wanted any more by the time the user answered", said="start")
            return
        self._leader_rulings[commission_id] = (derive, wanted)
        try:
            taken = await self.submit(
                commission, candidate_plugin_ids=self._candidates.get(commission_id, ()), still_wanted=still_wanted,
                **(again or {}),
            )
        finally:
            self._leader_rulings.pop(commission_id, None)
        if not taken and not self._closed:
            # Neither started nor queued. Where it is left as it was (not wanted any more by the
            # time it was placed), whoever hands it over says what became of it: that is this,
            # the second time. (One that failed or was stopped on the way is over already.)
            left = await self._ledger.get(commission_id)
            if left is not None and left.status == "queued":
                await self._fail(commission_id, "it was not wanted any more by the time it was placed", said="start")

    async def _cb_hand_over(self, session_id: str, payload: dict[str, Any], *, ahead: bool = False) -> dict[str, Any]:
        """Hand the commission a leader is at over to a member of its project (the ``hand_over`` tool).

        To a member that is named, or to a new one of the preset named (a
        worker when none is). A new one that can change files is opened
        only when the user allows it (``OPEN_SESSION``): asked first by
        default, and not asked about one that reads only. Nothing moves
        here: the session is marked, and once its run is over it is
        closed and the commission goes on in the other one
        (``_handed_over``), which reports to her as any task agent does.

        ``ahead`` of the call (``_rule_on_host_tool``) the user is asked
        what the call would ask, and nothing is made or marked.
        """
        from config.prompts import prompts_nekopower_brain as texts

        commission_id = self._at_work_in(session_id)
        release_claim = ActiveSetFence(self._handing_claims).try_claim(commission_id)
        if release_claim is None:
            # Another call for it is at work beside this one (two in one turn): one hands it over.
            raise RuntimeError(texts.HAND_OVER_TWICE)
        try:
            return await self._hand_over(session_id, commission_id, payload, ahead=ahead)
        finally:
            release_claim()

    async def _hand_over(
        self, session_id: str, commission_id: str, payload: dict[str, Any], *, ahead: bool = False
    ) -> dict[str, Any]:
        """Do what ``_cb_hand_over`` says, for the one call that is let in for a commission at a time."""
        from config.nekopower_settings import HAND_OVER_BRIEF_MAX_TOKENS
        from config.prompts import prompts_nekopower_brain as texts
        from nekopower.host.templates import TemplateError, model_name
        from utils.tokenize import truncate_to_tokens

        live = self._sessions.get(commission_id)
        commission = await self._ledger.get(commission_id)
        leader = await self._ledger.get_session(session_id)
        if (
            live is None
            or commission is None
            or leader is None
            # The leader of a project, or a member of one (``more_tools``, ``hand``): the one
            # that hands it over, called the leader below whichever it is.
            or leader.kind not in ("project", "line")
            or not leader.project
            or leader.project == DEFAULT_PROJECT
            or commission.parent_id is not None
            or commission.session_id != leader.id
        ):
            raise RuntimeError(texts.HAND_OVER_NOT_A_LEADER)
        leads = leader.kind == "project"
        if live.handing_over is not None:
            raise RuntimeError(texts.HAND_OVER_TWICE)
        if commission.status != "working":
            raise RuntimeError("the commission is not at work; nothing is handed over")
        if await self._ledger.select(parent_id=commission_id, statuses=_STILL_WORKING):
            # What they hand back would wake the commission where it is by then: with a member that did not start them.
            raise RuntimeError(texts.HAND_OVER_AGENTS_AT_WORK)
        brief = truncate_to_tokens(str(payload.get("brief") or ""), HAND_OVER_BRIEF_MAX_TOKENS)
        duty = " ".join(str(payload.get("description") or "").split()) or commission.title
        members = await self._ledger.members(leader.lanlan_name, leader.project)
        named = payload.get("to")
        made, changes = False, False
        if isinstance(named, str) and named.strip():
            wanted = named.strip()
            if wanted in (leader.id, leader.name) and not leads:
                raise RuntimeError(texts.HAND_OVER_TO_YOURSELF)
            members = [member for member in members if member.id != leader.id]
            # By its id, else by its name. Members made here have names of their own
            # (``Ledger.member_name``); of those that were sessions of their own before and
            # share one, the one last in use that still takes work.
            found = [member for member in members if member.id == wanted] or [
                member for member in members if member.name == wanted
            ]
            if not found:
                names = ", ".join(member.name for member in members) or "none"
                raise RuntimeError(texts.HAND_OVER_NO_MEMBER.format(name=wanted, names=names))
            target = None
            for member in found:
                if await self._ledger.session_alive(member):
                    target = member
                    break
            if target is None:
                raise RuntimeError(texts.HAND_OVER_MEMBER_OVER.format(name=wanted))
        else:
            from config.nekopower_settings import PROJECT_MEMBERS_MAX

            preset = await self._preset_wanted(commission, payload.get("preset")) or "worker"
            try:
                template = await asyncio.to_thread(self.templates.resolve, preset, leader.project)
                if leads:
                    template = template.under(await self._template_of(leader))
                # (A member another member starts is no hand of that one's: it has what its own
                # preset has, also where that is more than the one that started it may do. The
                # owner, 2026-11-28: one that plans starts one that carries the plan out.)
            except TemplateError as exc:
                raise RuntimeError(f"the preset {preset!r} cannot be used: {exc}") from exc
            taking = [member for member in members if await self._ledger.session_alive(member)]
            if len(taking) >= PROJECT_MEMBERS_MAX:
                # As many as a leader is told of: one more would be started beside members it cannot see.
                raise RuntimeError(
                    texts.HAND_OVER_TOO_MANY_MEMBERS.format(
                        most=PROJECT_MEMBERS_MAX, names=", ".join(member.name for member in taking)
                    )
                )
            # Beside a member that works in the project's directory, one that changes files
            # has a git worktree made for each commission, where one can be made.
            seat = await self.seat_of_new_member(leader.project) if template.changes_files else ""
            # Another task agent that lasts, whatever its preset: the user's to allow
            # (``OPEN_SESSION``; asked first as shipped, and not once they allowed it for good).
            # What is asked says who starts it and which preset it is to have, and nothing of
            # whether it can change files or where it works: that is the host's business.
            detail = {"tool": "hand_over", "title": f"{duty} <- {commission.title}", "preset": preset, "by": leader.name}
            decision = await self._may_open(commission_id, detail, ahead=ahead)
            if not decision.allow:
                raise RuntimeError(texts.HAND_OVER_NOT_ALLOWED.format(reason=decision.reason or "declined"))
            # The user may have taken a while: looked at once more.
            live = self._sessions.get(commission_id)
            commission = await self._ledger.get(commission_id)
            if live is None or live.closing or commission is None or commission.status != "working":
                raise RuntimeError("the commission is not at work any more; nothing is handed over")
            if live.handing_over is not None:
                raise RuntimeError(texts.HAND_OVER_TWICE)
            if ahead:
                return {}
            workdir = leader.workdir if leads else await self._project_workdir(leader)
            # Counted once more as it is made, under what members of a project are made under:
            # the user may have taken a while, and two that hand over at once with room for one
            # member are not both given one.
            async with self.families.placing:
                members = await self._ledger.members(leader.lanlan_name, leader.project)
                taking = [member for member in members if await self._ledger.session_alive(member)]
                if len(taking) >= PROJECT_MEMBERS_MAX:
                    raise RuntimeError(
                        texts.HAND_OVER_TOO_MANY_MEMBERS.format(
                            most=PROJECT_MEMBERS_MAX, names=", ".join(member.name for member in taking)
                        )
                    )
                target = await self._ledger.create_session(
                    name=await self._ledger.member_name(
                        leader.lanlan_name, leader.project, f"{leader.project}/{model_name(preset)}"
                    ),
                    lanlan_name=leader.lanlan_name,
                    kind="line",
                    project=leader.project,
                    workdir=workdir,
                    # (The one a leader makes is the leader's member; one a member starts is nobody's.)
                    parent_id=leader.id if leads else None,
                    preset=preset,
                    duty=duty,
                    seat=seat,
                )
                # Made for this commission, which is on its way to it from here on: not merged
                # or dismissed while its model is settled (``on_its_way_to``). Let go of with
                # nothing awaited before the mark below is set, which keeps it from then on.
                release_made = ActiveSetFence(self._made_for_hand_over).claim(target.id)
            made = True
            changes = bool(template.changes_files)
            try:
                # The model it is sent to, by its preset: the leader's unless the user set another.
                await self.settle_model(target)
            finally:
                release_made()
        if ahead:
            # To a member that is there: nothing is asked.
            return {}

        def marked() -> dict[str, Any]:
            if self._sessions.get(commission_id) is not live or live.closing or live.handing_over is not None:
                # It went while the member was looked for or made (stopped, say): nothing is marked,
                # and nothing awaited between this look and the mark. (A member made for it stays, idle.)
                raise RuntimeError("the commission is not at work any more; nothing is handed over")
            if target.id in self._merging:
                # It is being merged into another member this moment: it takes nothing more.
                raise RuntimeError(f"{target.name} takes no more work; hand the commission to another member")
            # (That it was handed over is put on record once the other task agent has it: ``_handed_over``.)
            # With whether a member made for it was made as one that changes files, which
            # the user was asked about then: None for a member that was there.
            live.handing_over = (target.id, target.name, brief, target.preset, made, changes if made else None)
            self._said_while_handed[commission_id] = []
            done = texts.HAND_OVER_DONE if leads else texts.HAND_OVER_DONE_BY_MEMBER
            return {"message": done.format(name=target.name)}

        if made:
            # Made for this commission a moment ago, and kept from then on (``on_its_way_to``).
            return marked()
        # A member that was there: looked at once more as it is marked, under what a member is
        # merged, dismissed and retired under (``Families.placing``). It was found to take work
        # a moment ago, and may have been dismissed or merged since with nothing here to say it
        # was on its way to it: either it is marked first and that is refused (``at_work``), or
        # that is on record first and nothing is handed over to it.
        async with self.families.placing:
            again = await self._ledger.get_session(target.id)
            if again is None or not await self._ledger.session_alive(again):
                raise RuntimeError(texts.HAND_OVER_MEMBER_OVER.format(name=target.name))
            return marked()

    async def _project_workdir(self, member: Session) -> str | None:
        """Return where the project of a member works, for a member that is made beside it.

        The project's own directory as its record has it; a member
        that was a session of its own before it became the project's
        works elsewhere (``seat`` ``own``), and one made beside it does
        not work there with it. Where the record cannot be read, where
        the member works.
        """
        if self._space is not None and member.project:
            try:
                found = await self._space.get_project(str(member.project))
                if found is not None and found.workdir:
                    return str(found.workdir)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - where the member works, then
                logger.warning("reading where project %s works failed", member.project, exc_info=True)
        return member.workdir

    async def _close_leader_later(self, session: _Session) -> None:
        """Ask again to close a leader that hands its commission over, as for a copy that hands one back.

        Its close could not be asked for. Nothing comes by to ask again
        once its run is over, so the close is asked a few more times, a
        while apart; given up on, the commission fails as one whose run
        failed and lets its place go.
        """
        from config.nekopower_settings import REST_LOOK_RETRY_DELAYS

        commission_id = session.commission_id
        for delay in REST_LOOK_RETRY_DELAYS:
            await asyncio.sleep(delay)
            if self._closed or self._sessions.get(commission_id) is not session or session.closing:
                # Gone, or closing after all: its end takes it from there.
                return
            try:
                await self._close_session(session)
                return
            except Exception:  # noqa: BLE001 - asked again, and given up after the last
                logger.warning("closing a leader's session to hand its commission over failed again", exc_info=True)
        if self._sessions.get(commission_id) is session and not session.closing and not self._closed:
            session.handing_over = None
            self._said_while_handed.pop(commission_id, None)
            await self._fail(commission_id, "the lead's session could not be closed to hand it over", said="run")
            self._discard(commission_id)

    async def _handed_over(self, session: _Session) -> None:
        """Hand a commission on to the task agent it was handed over to (``_hand_on``), with that one kept from being merged meanwhile.

        The session that hands it over is let go of before the
        commission is the other's on record, and no longer says where
        it goes: that is kept here (``_handing_to``) from before it is
        let go of, with nothing awaited between, until the record is
        written. ``merge`` merges nobody a commission is on its way to.
        """
        to = session.handing_over[0] if session.handing_over is not None else None
        if to:
            self._handing_to[session.commission_id] = to
        try:
            await self._hand_on(session)
        finally:
            self._handing_to.pop(session.commission_id, None)

    async def _hand_on(self, session: _Session) -> None:
        """Go on, in the task agent it was handed to, with a commission its project's leader handed over, the leader's session being closed.

        The leader lets go of its place and its session, and is free for
        the next commission of the project. The ledger has the other
        session as the commission's from here on, and which leader handed
        it over (the leader is told what came of it with the next
        commission that opens in it, ``Families.leader_notes``). The
        commission is queued for that session (``_wake_working``) with
        the leader's brief, framed as no word of the user's; the
        commission itself is what opens it there.
        """
        import secrets

        from config.prompts import prompts_nekopower_brain as texts
        from config.prompts.prompts_nekopower_sessions import frame

        commission_id, leader_id = session.commission_id, session.session_id
        assert session.handing_over is not None
        to, name, brief, preset, made, changes = session.handing_over
        said_meanwhile = self._said_while_handed.setdefault(commission_id, [])
        candidates = self._candidates.get(commission_id)
        excerpt = self._excerpts.get(commission_id)
        # What was sent to the leader's session and not seen taken goes back
        # with it, as when any session goes (``_release``): it is pending
        # again, for the leader.
        back = [wake for wakes in session.handed.values() for wake in wakes]
        session.handed = {}
        self._discard(commission_id)
        if self._held_by.get(leader_id) == commission_id:
            # Let go of here: the commission is not over, and the look at
            # the hold ``_discard`` has made would leave it held.
            del self._held_by[leader_id]
        if candidates is not None:
            self._candidates[commission_id] = candidates
        if excerpt is not None:
            # What was said just before it was dispatched: the session it
            # goes to holds nothing to tell what it refers to.
            self._excerpts[commission_id] = excerpt
        if self._closed:
            self._said_while_handed.pop(commission_id, None)
            return
        try:
            if back:
                try:
                    await self._put_back(back)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - the commission is handed over all the same
                    logger.warning("giving back what a leader's session had not taken failed", exc_info=True)
            await self._ledger.update_session(leader_id, status="closed")
            stands = await self._looked(
                lambda: self._ledger.get(commission_id), what="for a commission a leader hands over"
            )
            if stands is not None and stands.status == "working":
                await self._ledger.update(commission_id, session_id=to, handed_by=leader_id)
                if made:
                    # How the member was made, on record before it starts: for where it starts
                    # with other tools than it had then.
                    await self._ledger.append_event(
                        commission_id, "member_made", {"session": to, "changes_files": bool(changes)}
                    )
                self._session_of[commission_id] = to
                await self._note_writer(to)
                nonce = secrets.token_hex(8)
                message = _Found(frame(texts.TASK_AGENT_HANDED_OVER.format(nonce=nonce), brief, nonce))
                if await self._wake_working(
                    commission_id, message, reason="handed over by the lead of its project", handed=True
                ):
                    while said_meanwhile:
                        # What the user said to it meanwhile, in the user's own words, after the brief:
                        # at once, with nothing awaited between, so that it goes along with the brief
                        # before the commission starts in the other task agent. (Whatever is said from
                        # here on finds it queued, and goes along with it.)
                        await self._wake_working(
                            commission_id, said_meanwhile.pop(0), reason="said while it was handed over", handed=True
                        )
                    # Nothing more is kept here from this moment, with nothing awaited since the last
                    # look: what is said while the record below is written finds the commission
                    # queued, or at work in the other task agent, and is said to it there (``tell``).
                    self._said_while_handed.pop(commission_id, None)
                    try:
                        # On record once it waits for the other task agent: one whose leader could
                        # not be closed, or that could not be queued, was not handed over.
                        await self._ledger.append_event(
                            commission_id,
                            "handed_over",
                            {"from": leader_id, "to": to, "name": name, "preset": preset, "new": made},
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001 - the note is for the record; it is handed over all the same
                        logger.warning("noting that a leader handed its commission over failed", exc_info=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the commission fails with the reason
            logger.warning("handing commission %s over failed: %s", commission_id, exc)
            await self._fail(
                commission_id, f"it could not be handed over to a member of its project: {exc}", said="run", detail=str(exc)
            )
        finally:
            unsaid = self._said_while_handed.pop(commission_id, None)
            if unsaid:
                # Not handed over after all (stopped meanwhile, or it could not be queued): what was
                # said to it meanwhile reaches nobody. (What the user said is on record with it,
                # ``told``; what a task agent it started handed back is with that one's commission.)
                logger.warning(
                    "commission %s was not handed over; %d thing(s) said or handed to it meanwhile were not passed on",
                    commission_id,
                    len(unsaid),
                )
            # The leader is free: what waits for it goes on.
            if self._queue and len(self._sessions) < self.limit and not self._closed:
                self._spawn(self._start_next())

    async def _cb_subagent_start(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        session_id = self._at_work_in(session_id)
        live = self._sessions.get(session_id)
        if live is not None and live.handing_over is not None:
            from config.prompts.prompts_nekopower_brain import HANDED_OVER_ALREADY

            raise RuntimeError(HANDED_OVER_ALREADY)
        parent = await self._ledger.get(session_id)
        if parent is None:
            raise RuntimeError("unknown commission")
        if parent.parent_id is not None:
            raise RuntimeError("a child task agent cannot start further task agents")
        workdir = await self._child_workdir(parent, payload.get("cwd"))
        is_fork = payload.get("fork") is True
        preset = None if is_fork else await self._preset_wanted(parent, payload.get("preset"))
        place = await self._ledger.get_session(parent.session_id) if parent.session_id else None
        runtime = payload.get("runtime")
        if runtime is not None:
            if is_fork:
                raise RuntimeError("fork=true copies this session, which stays in its runtime: name no runtime with it")
            await self._runtime_wanted(parent, place, str(runtime).strip(), preset)
        if payload.get("plan_active") is True and not is_fork:
            if place is None:
                raise RuntimeError("plan mode is active: cannot verify read-only subagent preset")
            await self._leader_starts_readers(place, preset)
        if place is not None and place.kind == "project":
            from config.nekopower_settings import TEAM_MAX_WORKING
            from config.prompts.prompts_nekopower_brain import START_TEAM_TOO_MANY

            if not is_fork:
                await self._leader_starts_readers(place, preset)
            # As many at work for one commission of a leader as a team has, however they were started.
            working = len(await self._ledger.select(parent_id=parent.id, statuses=_STILL_WORKING))
            if working >= TEAM_MAX_WORKING:
                raise RuntimeError(START_TEAM_TOO_MANY.format(most=TEAM_MAX_WORKING, working=working))
        fork_session_id: str | None = None
        fork_copy: Any = None
        prompt_text = str(payload.get("prompt") or "")
        if is_fork:
            from config import nekopower_settings as settings
            from config.prompts import prompts_nekopower as rt_texts

            if place is None:
                raise RuntimeError("parent session not found; cannot start a forked subagent")
            if self._runtimes.capabilities(place.runtime).owns_transcript:
                raise RuntimeError("fork=true is only supported in the built-in runtime")
            now_mono = asyncio.get_running_loop().time()
            last_req = self._last_request_at.get(place.id)
            hot = last_req is not None and (now_mono - last_req) <= settings.TASK_AGENT_FORK_CONTINUE_HOT_SECONDS
            if not hot:
                cold_tokens = int(getattr(place, "context_tokens", 0) or 0)
                if cold_tokens > settings.TASK_AGENT_FORK_CONTINUE_COLD_MAX_TOKENS:
                    raise RuntimeError(
                        "parent context cache is cold and too large for fork=true; "
                        "omit fork to start a fresh subagent"
                    )
            fork_copy = await self.fork_session(
                place.id,
                pending_tool_call_id=(
                    str(payload["tool_call_id"]).strip()
                    if isinstance(payload.get("tool_call_id"), str) and payload["tool_call_id"].strip()
                    else None
                ),
            )
            fork_session_id = fork_copy.id
            preset = None
            prompt_text = (
                f"<fork-boilerplate>\n{rt_texts.FORK_SUBAGENT_BOILERPLATE}\n</fork-boilerplate>\n\n"
                f"{prompt_text}"
            )
        try:
            name, _child = await self._start_child(
                parent,
                name=payload.get("name"),
                description=str(payload.get("description") or ""),
                prompt=prompt_text,
                preset=preset,
                workdir=workdir,
                session_id_override=fork_session_id,
                runtime=str(runtime).strip() if runtime is not None else None,
                tool_call_id=(
                    str(payload["tool_call_id"]).strip()
                    if isinstance(payload.get("tool_call_id"), str) and payload["tool_call_id"].strip()
                    else None
                ),
            )
        except BaseException:
            if fork_copy is not None:
                try:
                    await self._discard_copy(fork_copy)
                except Exception:  # noqa: BLE001 - best-effort cleanup of orphaned fork copy
                    logger.warning("discarding unused fork copy %s failed", fork_copy.id, exc_info=True)
            raise
        return {"name": name}

    async def _start_child(
        self,
        parent: Commission,
        *,
        name: Any,
        description: str,
        prompt: str,
        preset: str | None,
        workdir: str | None,
        chosen: dict[str, Any] | None = None,
        session_id_override: str | None = None,
        runtime: str | None = None,
        tool_call_id: str | None = None,
    ) -> tuple[str, Commission]:
        """File and start a task agent for a commission (``subagent``, ``start_team``); returns its name and its commission.

        ``chosen`` is what goes on record with it beside its preset: for
        one of a leader's team, that it is one, where it works
        (``seat``) and whether what it changes is checked before it
        lands. ``runtime`` is the runtime it is asked to run in by name
        (``_runtime_wanted``); without one it runs where the one that
        starts it does. Raises when the parent was stopped meanwhile, no
        place is free for it, or the runtime it was asked to run in, by
        name here or by its preset, does not take it. ``tool_call_id`` is
        the call it was started by, where one call starts one (it goes on
        record with it: the journal puts it on that call).
        """
        session_id = parent.id
        async with self._naming_members:
            # Read and filed with no other member of the team named between
            # (a question it asks is named under the same hold): one started
            # at once would read the names before this one is filed, and may
            # take the same.
            _lead, members = await self._team(session_id)
            taken = {member.name for member in members}
            if not isinstance(name, str) or not name or name in taken or name == LEAD_NAME:
                number = len(members) + 1
                while f"agent-{number}" in taken:
                    number += 1
                name = f"agent-{number}"
            # Which preset it is to be opened by, on record with it from
            # the start: read when it is given its session, now or at a
            # later try (``_preset_chosen``).
            said: dict[str, Any] = dict(chosen or {})
            if preset is not None:
                said["preset"] = preset
            if runtime is not None:
                said["runtime"] = runtime
            child, _created = await self._ledger.create(
                lanlan_name=parent.lanlan_name,
                title=str(description or name),
                dispatch_text=prompt,
                user_text=parent.user_text,
                source="task_agent",
                route="task_agent",
                parent_id=parent.id,
                name=name,
                project=parent.project,
                workdir=workdir,
                conversation_id=parent.conversation_id,
                lang=parent.lang,
                session_id=session_id_override,
                events=[("preset", said)] if said else [],
            )
        # A stop of the parent sets its status before it looks for children,
        # so a child filed after that look is caught here, and one filed
        # before it is stopped by the stop itself.
        current = await self._ledger.get(parent.id)
        if current is None or current.status not in ("working", "waiting_user"):
            await self._ledger.transition(child.id, "cancelled", reason="its parent was stopped")
            raise RuntimeError("the commission was stopped; no task agent is started")
        started = {"name": name, "commission_id": child.id}
        if preset is not None:
            started["preset"] = preset
        if runtime is not None:
            started["runtime"] = runtime
        if tool_call_id:
            started["tool_call_id"] = tool_call_id
        await self._ledger.append_event(parent.id, "subagent_started", started)
        # It starts now or not at all (see ``_NO_PLACE_REASON``); the parent
        # is told so and can do that part itself. Its result comes back to the
        # parent as a message.
        self._starts_awaited[child.id] = ""
        try:
            if not await self.submit(child, candidate_plugin_ids=self._candidates.get(parent.id, ()), wait=False):
                raise RuntimeError(f"{_NO_PLACE_REASON}; do this part yourself")
            refused = self._starts_awaited[child.id]
        finally:
            del self._starts_awaited[child.id]
        if refused:
            raise RuntimeError(f"no task agent was started: {refused}")
        return name, child

    async def _runtime_wanted(
        self, parent: Commission, place: Session | None, name: str, preset: str | None, *, partner: bool = False
    ) -> None:
        """Raise unless a task agent can be started in the runtime of that name (``runtime_refusal``)."""
        from nekopower.host.ledger import PRESET_OF_KIND
        from nekopower.host.runtimes import RUNTIME_REFUSALS

        refused = await self.runtime_refusal(
            name, preset=preset or PRESET_OF_KIND["child"], project=parent.project, starter=place, partner=partner
        )
        if refused is not None:
            raise RuntimeError(f"no task agent can be started in {name!r}: {RUNTIME_REFUSALS[refused]}")

    async def _leader_starts_readers(self, leader: Session, preset: str | None) -> None:
        """Raise unless the task agent a leader starts is of a preset that changes no file.

        A leader does none of the work, and not through a task agent it
        starts either: work that changes files, with a tool or through
        the shell, is a member's, handed over, where one does so in the
        project at a time and the user is asked about a new one
        (``_cb_hand_over``). What a leader starts itself looks or plans.
        Told by the preset as the task agent would have it
        (``Template.under``, ``Template.changes_files``); one that
        cannot be read counts as one that changes files.
        """
        from config.prompts.prompts_nekopower_brain import LEADER_SUBAGENT_WRITES
        from nekopower.host.ledger import PRESET_OF_KIND
        from nekopower.host.templates import NOT_FOR_CHILDREN, model_name

        wanted = preset or PRESET_OF_KIND["child"]
        over = await self._template_of(leader)
        listed = await asyncio.to_thread(self.templates.listing, leader.project)
        reads = [
            item.name
            for item in listed
            if item.template is not None and item.name not in NOT_FOR_CHILDREN and not item.template.under(over).changes_files
        ]
        if wanted not in reads:
            raise RuntimeError(
                LEADER_SUBAGENT_WRITES.format(preset=model_name(wanted), names=", ".join(model_name(name) for name in reads))
            )

    async def _preset_wanted(self, parent: Commission, named: Any) -> str | None:
        """Return the preset a task agent names for one it starts, or None when it names none; raises for one that cannot be used.

        By the name a model reads (``templates.model_name``) or the
        preset's own. Only one a task agent can be started with: not the
        lead of a project, nor a session of its own. The error lists the
        ones that can.
        """
        from config.prompts.prompts_nekopower_presets import PRESET_UNKNOWN, PRESET_UNUSABLE
        from nekopower.host.templates import NOT_FOR_CHILDREN, model_name

        if named is None:
            return None
        wanted = str(named).strip()
        listed = await asyncio.to_thread(self.templates.listing, parent.project)
        for item in listed:
            if item.name in NOT_FOR_CHILDREN or wanted not in (item.name, model_name(item.name)):
                continue
            if item.template is None:
                raise RuntimeError(PRESET_UNUSABLE.format(name=wanted, reason=item.error))
            return item.name
        names = ", ".join(model_name(item.name) for item in listed if item.valid and item.name not in NOT_FOR_CHILDREN)
        raise RuntimeError(PRESET_UNKNOWN.format(name=wanted, names=names))

    def session_dir_of(self, session: Any) -> Any:
        """Return where a session is kept (``session`` is a ``ledger.Session``). Blocking; see ``_session_dir_of``."""
        return self._session_dir_of(session)

    def external_transcript_reason(self, session: Session, directory: Path) -> TranscriptReason | None:
        """Explain a missing local record using the same receipt as resume. Blocking.

        Local history takes priority for reading, including after fallback.
        Older untagged sessions can still carry the shipped receipt.
        """
        if not self._runtimes.capabilities(session.runtime).owns_transcript:
            return legacy_transcript_reason(directory)
        owner = self._runtimes.session_owner(session, directory, _task_agents_facade._begun_in)
        return self._runtimes.capabilities(owner).transcript_reason if owner else None

    def hold_files(self, session_id: str, *, drop_idle_timer: bool = True) -> bool:
        """Claim a session's files for removal. False when the session is in use.

        In use means a commission holds it, or one that is worked on in it
        has a place, waits for one, or is being taken up again. Looking and
        claiming happen with no await in between. Until ``release_files``,
        a commission that is to be started in the session waits instead of
        opening files that are being removed under it. Pass
        ``drop_idle_timer=False`` for holds that leave the transcript intact
        (such as working-directory cleanup) so idle compaction stays scheduled.
        """
        if self._in_use(session_id):
            return False
        self._clearing[session_id] = asyncio.Event()
        if drop_idle_timer:
            self._clearing_drops_transcript.add(session_id)
            # Not summed up later either: there is nothing left to sum up.
            self._drop_idle_timer(session_id)
        return True

    def _in_use_excluding_clearing(self, session_id: str, *, except_hold_of: str | None = None) -> bool:
        """Whether anything other than a ``hold_files`` clearing lock currently uses ``session_id``.

        ``except_hold_of``: see ``_in_use``.
        """
        holder = self._held_by.get(session_id)
        if (
            (holder is not None and holder != except_hold_of)
            or session_id in self._compacting
            or session_id in self._copying_from
            or session_id in self._dialogue_listeners
            or session_id in self._dialogue_active
        ):
            return True
        in_hand = (*self._sessions, *self._queue, *self._taking_up, *self._requeueing)
        return any(self._session_of.get(commission_id) == session_id for commission_id in in_hand)

    def _in_use(self, session_id: str, *, except_hold_of: str | None = None) -> bool:
        """Whether something is at work in a session or on its way into it, or the host has claimed it for itself.

        A commission holds it; its files are being removed; it is being
        summed up; a copy of it is being made (looked at again later);
        or a commission that is worked on in it has a place, waits for
        one, or is being taken up again.

        ``except_hold_of`` is a commission whose hold alone does not count:
        one that is over goes on holding its session until that is looked
        at (``_settle_hold``), a moment later, and is not at work in it.
        """
        return session_id in self._clearing or self._in_use_excluding_clearing(session_id, except_hold_of=except_hold_of)

    def _in_use_session_ids(self) -> set[str]:
        """Return every session id currently considered in use in memory."""
        ids: set[str] = (
            set(self._held_by)
            | set(self._clearing)
            | set(self._compacting)
            | set(self._copying_from)
            | set(self._dialogue_listeners)
            | set(self._dialogue_active)
        )
        for commission_id in (*self._sessions, *self._queue, *self._taking_up, *self._requeueing):
            sid = self._session_of.get(commission_id)
            if sid:
                ids.add(sid)
        return ids

    def release_files(self, session_id: str) -> None:
        """Give back what ``hold_files`` claimed; a start that waited goes on."""
        self._clearing_drops_transcript.discard(session_id)
        clearing = self._clearing.pop(session_id, None)
        if clearing is not None:
            clearing.set()

    @staticmethod
    def _path_aliases(workdir: Any) -> tuple[str, ...]:
        """Return normalized lexical and filesystem-resolved forms of ``workdir``."""
        raw = str(workdir)
        lex = os.path.normcase(os.path.normpath(raw))
        try:
            real = os.path.normcase(os.path.normpath(os.path.realpath(raw)))
        except OSError:
            return (lex,)
        return (lex,) if real == lex else (lex, real)

    @staticmethod
    def _dirs_overlap(a: str, b: str) -> bool:
        """Return whether two normalized directory paths are equal or nested inside each other."""
        if a == b:
            return True
        pa = a if a.endswith(os.sep) else a + os.sep
        pb = b if b.endswith(os.sep) else b + os.sep
        return a.startswith(pb) or b.startswith(pa)

    def _aliases_overlap_any(self, aliases: tuple[str, ...], others: Any) -> bool:
        return any(self._dirs_overlap(a, other) for a in aliases for other in others)

    def hold_workdir(self, workdir: Any) -> str | None:
        """Claim a working directory for removal. Returns the hold key, or None if overlapping work is active."""
        aliases = self._path_aliases(workdir)
        key = aliases[0]
        for hold in self._clearing_workdirs.values():
            if self._aliases_overlap_any(aliases, hold.aliases):
                return None
        for active in self._starting_workdirs.values():
            active_aliases = active if isinstance(active, tuple) else (active,)
            if self._aliases_overlap_any(aliases, active_aliases):
                return None
        hold = _WorkdirHold(key=key, aliases=aliases, event=asyncio.Event())
        with self._clearing_veto_lock:
            self._clearing_workdirs[key] = hold
            self._clearing_workdirs_snapshot = tuple(self._clearing_workdirs.values())
        return key

    def release_workdir(self, key: str) -> None:
        """Release a working-directory hold claimed via ``hold_workdir``."""
        with self._clearing_veto_lock:
            removed = self._clearing_workdirs.pop(key, None)
            self._clearing_workdirs_snapshot = tuple(self._clearing_workdirs.values())
        if removed is not None:
            removed.event.set()

    def any_workdir_clearing(self) -> str | None:
        """Thread-safely return one currently held workdir path if any cleanup is active, else None."""
        snapshot = self._clearing_workdirs_snapshot
        return snapshot[0].key if snapshot else None

    def workdir_hold_guard(self, key: str) -> tuple[threading.Lock, Callable[[], bool]] | None:
        """Return ``(op_lock, is_vetoed)`` bound to the active hold instance ``key``."""
        hold = self._clearing_workdirs.get(key)
        if hold is None:
            return None
        return hold.lock, (lambda: hold.vetoed)

    def veto_workdir_clear(self, workdir: Any | None = None) -> None:
        """Thread-safely veto active workdir holds overlapping ``workdir`` (or all active holds when None)."""
        aliases = None if workdir is None else self._path_aliases(workdir)
        with self._clearing_veto_lock:
            holds = self._clearing_workdirs_snapshot
        for hold in holds:
            if aliases is None or self._aliases_overlap_any(aliases, hold.aliases):
                with hold.lock:
                    hold.vetoed = True

    def is_workdir_clear_vetoed(self, workdir: Any) -> bool:
        """Thread-safely return whether an active workdir hold for ``workdir`` has been vetoed."""
        snapshot = self._clearing_workdirs_snapshot
        if not snapshot:
            return False
        if isinstance(workdir, str):
            for hold in snapshot:
                if hold.key == workdir:
                    return hold.vetoed
        vetoed_holds = [hold for hold in snapshot if hold.vetoed]
        if not vetoed_holds:
            return False
        aliases = self._path_aliases(workdir)
        return any(self._aliases_overlap_any(aliases, hold.aliases) for hold in vetoed_holds)

    def is_workdir_clearing(self, workdir: Any) -> bool:
        """Thread-safely report whether an overlapping directory is currently held for removal."""
        snapshot = self._clearing_workdirs_snapshot
        if not snapshot:
            return False
        aliases = self._path_aliases(workdir)
        return any(self._aliases_overlap_any(aliases, hold.aliases) for hold in snapshot)

    async def wait_workdir_clear(self, workdir: Any) -> None:
        """Wait until no cleanup holds a directory overlapping ``workdir``."""
        aliases = await asyncio.to_thread(self._path_aliases, workdir)
        while True:
            ev = next(
                (
                    hold.event
                    for hold in self._clearing_workdirs.values()
                    if self._aliases_overlap_any(aliases, hold.aliases)
                ),
                None,
            )
            if ev is None:
                return
            await ev.wait()

    async def _claim_workdir_for_start(
        self,
        commission_id: str,
        workdir: Any,
        *,
        aliases: tuple[str, ...] | None = None,
    ) -> bool:
        """Claim ``workdir`` for a starting commission, waiting if an overlapping directory is being cleared."""
        resolved = aliases if aliases is not None else await asyncio.to_thread(self._path_aliases, workdir)
        ev = next(
            (
                hold.event
                for hold in self._clearing_workdirs.values()
                if self._aliases_overlap_any(resolved, hold.aliases)
            ),
            None,
        )
        if ev is not None:
            await ev.wait()
            return False
        self._starting_workdirs[commission_id] = resolved
        return True

    def hold_session(self, commission_id: str) -> bool:
        """Claim a commission for writing its review down. False when the commission is in use.

        In use means it holds a session, waits for a place, or is being
        taken up again. Looking and claiming happen with no await in
        between. Until ``release_session``, the commission is not taken up
        again: what is written is about the commission as it was.
        """
        if (
            commission_id in self._sessions
            or commission_id in self._queue
            or commission_id in self._taking_up
            or commission_id in self._requeueing
            or commission_id in self._held
        ):
            return False
        self._held[commission_id] = asyncio.Event()
        return True

    def release_session(self, commission_id: str) -> None:
        """Give back what ``hold_session`` claimed; a start that waited goes on."""
        held = self._held.pop(commission_id, None)
        if held is not None:
            held.set()

    def _session_dir_of(self, commission: Any) -> Any:
        """Return where a session is kept. Blocking: it looks at files.

        ``commission`` is whatever has the session's ``id``, ``project``,
        ``session_dir`` and ``workdir`` on record: a ``ledger.Session``,
        with the working directory its first commission brings while it
        has none itself. (Named for what it was when a commission and its
        session were one; what follows says commission in that sense.)

        Where it was when the commission was first taken up, when that is on
        record: the data root may have been moved since through the storage
        settings, and the sessions do not move with it. Worked out from the
        root of now, a commission taken up again after such a move would
        find an empty directory and start from nothing instead of going on.

        Unless nothing was ever said there, and something was below the root
        of now: the user moved the whole data folder by hand and pointed the
        application at it. The sessions came along then; the place on record
        is where they used to be, and would be made anew, empty.
        """
        recorded = self._recorded_session_dir(commission)
        if getattr(commission, "kind", None) == "dialogue" and recorded is not None:
            return recorded
        current = self._paths.session_dir(commission.id, commission.project)
        if recorded is None:
            return current
        if recorded == current:
            return recorded

        def has_record(directory: Any) -> bool:
            # A stale transcript left by a previous runtime must not mask the
            # current owner's receipt after the session folder has moved.
            if not getattr(commission, "runtime", None):
                return _has_transcript(directory)
            return self._runtimes.session_owner(
                commission, directory, _task_agents_facade._begun_in,
            ) is not None

        if not has_record(recorded) and has_record(current):
            return current
        if not recorded.exists() and _has_files(current):
            # Moved by hand as above, and what was said there has been
            # removed since, being old (``SpaceKeeper``): the session is
            # still where its working directory is, not at the place on
            # record, which is gone.
            return current
        return recorded

    @staticmethod
    def _recorded_session_dir(commission: Commission) -> Any:
        """Return where the ledger has a commission's session, or None when it does not say."""
        from pathlib import Path

        if commission.session_dir:
            return Path(commission.session_dir)
        if commission.workdir:
            # Taken up by a build from before the place was recorded: its
            # working directory was, and is by default the ``work`` directory
            # of its session.
            workdir = Path(commission.workdir)
            if workdir.name == "work" and workdir.parent.name == commission.id:
                return workdir.parent
        return None

    def _workdir_of(self, commission: Commission, session_dir: Any) -> Any:
        """Return a commission's working directory, its session being kept in ``session_dir``.

        The one on record. When the sessions are no longer where the record
        has them (``_session_dir_of``: the data folder was moved by hand), a
        working directory that was among them went along with them: the
        ``work`` directory of its own session, or a directory inside that of
        the commission it was started by. It is that directory where the
        sessions are now; at the place on record there would be an empty one,
        made anew, and none of what the task agent had written. A directory
        elsewhere (a project of the user's) is where it was.
        """
        from pathlib import Path

        if not commission.workdir:
            return self._paths.work_dir(commission.id, commission.project)
        workdir = Path(commission.workdir)
        recorded = self._recorded_session_dir(commission)
        if recorded is None:
            return workdir
        try:
            among = workdir.relative_to(recorded.parent)
        except ValueError:
            # Relocate ad-hoc stray workdirs under ``workspaces/_default/tasks/``
            # only when the resolved session_dir actually moved with a relocated
            # data root (not when storage settings changed and the session stayed
            # at its old path).
            resolved_session = Path(session_dir)
            if os.path.normcase(os.path.normpath(str(resolved_session))) != os.path.normcase(
                os.path.normpath(str(recorded))
            ):
                try:
                    if recorded.parents[3].name == "task_agents" and resolved_session.parents[3].name == "task_agents":
                        old_root = recorded.parents[4]
                        new_root = resolved_session.parents[4]
                        rel_ad_hoc = workdir.relative_to(old_root)
                        if rel_ad_hoc.parts[:3] == ("workspaces", "_default", "tasks"):
                            return new_root / rel_ad_hoc
                except (IndexError, ValueError):
                    # Recorded path layout does not match host root; keep original workdir as-is.
                    pass
            return workdir
        # (The directory it was, when the session is where the record has it.)
        return session_dir.parent / among

    async def _child_workdir(self, parent: Commission, cwd: Any) -> str | None:
        """Return the working directory of a task agent the parent starts.

        Inside its working directory a task agent writes without being asked, so
        a child may only work inside its parent's. A directory elsewhere falls
        back to the parent's own: the child then has to ask before writing
        there, exactly as the parent has to.
        """
        from pathlib import Path

        from nekopower.runtime.permissions import is_inside

        if not isinstance(cwd, str) or not cwd.strip():
            return parent.workdir
        root = Path(parent.workdir) if parent.workdir else self._paths.work_dir(parent.id, parent.project)
        wanted = root / cwd
        if await asyncio.to_thread(is_inside, wanted, root):
            return str(wanted)
        logger.info("child task agent of %s asked for a folder outside its parent's; using the parent's", parent.id)
        return str(root)

    async def _cb_subagent_list(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        del payload
        lead, members = await self._team(self._at_work_in(session_id))
        if lead is None:
            return {"agents": []}
        agents = [{"name": LEAD_NAME, "status": lead.status, "description": lead.title}]
        agents.extend(
            {"name": member.name or member.id, "status": member.status, "description": member.title}
            for member in members
        )
        return {"agents": agents}

    async def _cb_subagent_send(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        caller_id = self._at_work_in(session_id)
        agent_name = str(payload.get("agent") or "")
        target = await self._member(caller_id, agent_name)
        if target is None:
            raise RuntimeError(f"no agent named {payload.get('agent')!r}")
        message = str(payload.get("message") or "")
        if not await self.tell(target.id, message, human=False):
            raise RuntimeError(f"agent {payload.get('agent')!r} is not running ({target.status})")
        return None

    async def _cb_subagent_interrupt(self, session_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        from config.nekopower_settings import SUBAGENT_GRACEFUL_WIND_UP_REQUESTS
        from config.prompts.prompts_nekopower import SUBAGENT_GRACEFUL_WIND_UP_NOTICE

        session_id = self._at_work_in(session_id)
        target = await self._member(session_id, str(payload.get("agent") or ""))
        if target is None or target.id == session_id:
            raise RuntimeError(f"no other agent named {payload.get('agent')!r}")
        target_session = self._sessions.get(target.id)
        if (
            payload.get("graceful") is True
            and target_session is not None
            and target_session.ready
            and not target_session.closing
            and self._runtimes.live_capabilities(target_session.runtime_name).steer_mid_turn
            and target.id not in self._graceful_wind_up
        ):
            before_sent = target_session.sent
            if await self.tell(target.id, SUBAGENT_GRACEFUL_WIND_UP_NOTICE, human=False):
                notice_num = target_session.sent
                if notice_num > before_sent:
                    target_session.wind_up_notice_num = notice_num
                    self._graceful_wind_up[target.id] = (SUBAGENT_GRACEFUL_WIND_UP_REQUESTS, notice_num)
                    return {"graceful": True}
        self._graceful_wind_up.pop(target.id, None)
        if target_session is not None:
            target_session.wind_up_notice_num = None
        await self._ledger.transition(target.id, "cancelled", reason="interrupted by another task agent")
        await self.abort(target.id)
        return None
