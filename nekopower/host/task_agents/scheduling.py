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


"""Commission submission, session allocation, runtime launch specs, and queue release.

Method-only mixin: every instance attribute is initialized in
``TaskAgentManager.__init__`` (``nekopower.host.task_agents.manager``).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import os
from collections.abc import (
    Awaitable,
    Callable,
    Iterable,
    Sequence,
)
from contextlib import (
    AsyncExitStack,
    asynccontextmanager,
)
from pathlib import Path
from typing import Any

from nekopower.host import call_audit
from nekopower.host.ledger import (
    ACTIVE_STATUSES,
    ENDED_STATUSES,
    SESSION_KIND_OUTSIDE,
    Commission,
    Session,
)
from nekopower.host.paths import DEFAULT_PROJECT
from nekopower.host.permissions import (
    DENIED_BY_SETTINGS,
    SessionActionScope,
)
from nekopower.host.runtimes import (
    ACCOUNT_REFUSALS,
    HOST_MODEL_REFUSALS,
    RUNTIME_BUILTIN,
    RUNTIME_REFUSALS,
    Destination,
    RuntimeUnavailable,
    unfit_for,
)
from nekopower.host.tree_work import PullRequestUnderReview
from nekopower.runtime_drivers import HOST_ACCOUNT, AccountRefused, accounts_of
from .lifecycle import (
    ActiveSetFence,
    CleanupScope,
    RefCountFence,
    cleanup_commission_state,
)
from .types import (
    logger,
    _SESSION_NOT_GIVEN_BACK,
    _SHUT_DOWN_REASON,
    _START_REFUSAL_WAIT_SECONDS,
    _QUOTA_REASON,
    _QUOTA_RUN_REASON,
    _STOPPED_MEANWHILE_REASON,
    _CHILD_DISABLED_TOOLS,
    _PRESET_ON_RECORD_WITHIN,
    _NO_PLACE_REASON,
    _CHANGING_TOOLS,
    SCREENSHOT_POOL,
    _Beside,
    _LeaderAsk,
    _Session,
    _carried_on,
    preset_notes,
    said_together,
)
from .untold import Given, Word, turned_away, wakes_taken_back

# Late-binding read point for symbols that tests rebind on
# ``nekopower.host.task_agents`` via ``monkeypatch.setattr``. Do NOT
# from-import those names here: a from-import snapshots the value at
# import time and the facade patch would silently miss this module.
from nekopower.host import task_agents as _task_agents_facade


class SchedulingMixin:
    # -- starting ---------------------------------------------------------

    async def submit(
        self,
        commission: Commission,
        *,
        candidate_plugin_ids: Any = (),
        wait: bool = True,
        still_wanted: Callable[[], bool] | None = None,
        queued_still_wanted: Callable[[], bool] | None = None,
        queued_still_ready: Callable[[], bool] | None = None,
        on_handoff: Callable[[], None] | None = None,
        on_launch_result: Callable[[bool, bool], Awaitable[None]] | None = None,
        room_to_work: Callable[[Commission], Awaitable[bool]] | None = None,
    ) -> bool:
        """Hand a commission to a task agent: now if a place is free, else when one is.

        With ``wait`` False a commission that finds no free place is failed
        instead of queued. Returns whether it was started or queued.

        ``still_wanted`` is asked once its session is made ready, which
        takes a moment, and before it takes a place or is queued, with
        nothing awaited in between: a commission that is not wanted
        any more (NekoPower was switched off meanwhile) is neither
        started nor queued, and is left as it is for whoever handed
        it over to say what became of it.

        ``room_to_work`` is asked just before, once it is known which
        project the commission is for and where it is worked on: whether
        the disks have room for it. A commission without room is neither
        started nor queued; who is asked has said what became of it.
        """
        self._candidates[commission.id] = tuple(str(item) for item in candidate_plugin_ids)
        # How often everything was stopped before it is given a session, which waits for a
        # good deal: should that fail after a stop, it is no start that failed after it.
        stops_seen = self._starts_forgotten
        stops = self._idle_stops
        if commission.route != "task_agent":
            await self._ledger.update(commission.id, route="task_agent")
        # Whether it was told apart from what the member it went to works on (``_give_session``):
        # kept here, and on record only once it is queued behind that member (``_try_beside``).
        apart: str | None = None
        if not self._closed:
            try:
                commission = await self._out_of_copy(commission)
                try:
                    commission = await self._give_session(commission)
                except _LeaderAsk as ask:
                    # Work nobody waits beside (a scheduled run, whose claim is let go of as soon
                    # as this returns), and what is no longer wanted, is not held for a question:
                    # placed as in a project that is to have no leader, with nobody asked.
                    unattended = (
                        commission.source == "cron" or on_launch_result is not None or on_handoff is not None
                        or queued_still_wanted is not None or queued_still_ready is not None
                    )
                    if not unattended and (still_wanted is None or still_wanted()):
                        raise
                    self._leader_rulings[commission.id] = (False, ask.wanted)
                    try:
                        commission = await self._give_session(commission)
                    finally:
                        self._leader_rulings.pop(commission.id, None)
                apart = self._apart.pop(commission.id, None)
            except asyncio.CancelledError:
                self._excerpts.pop(commission.id, None)
                self._apart.pop(commission.id, None)
                raise
            except _LeaderAsk as ask:
                # It starts nowhere until the user said whether its project gets a leader, and is
                # handed over again then (``_ask_for_leader``). On record as asked about from
                # here, with nothing awaited between: whoever stops it meanwhile takes that back.
                self._asking_beside[commission.id] = _Beside("", asyncio.get_running_loop().create_future(), stays=True)
                self._leader_asks[commission.id] = (commission.lanlan_name, str(ask.wanted.project))
                self._spawn(
                    self._ask_for_leader(
                        commission.id, ask.wanted, still_wanted,
                        # As it was handed over, so it is handed over again once the user said.
                        again={
                            "wait": wait, "queued_still_wanted": queued_still_wanted,
                            "queued_still_ready": queued_still_ready, "on_handoff": on_handoff,
                            "on_launch_result": on_launch_result, "room_to_work": room_to_work,
                        },
                    )
                )
                return True
            except Exception as exc:  # noqa: BLE001 - the commission fails with the reason
                logger.warning("giving commission %s a session failed: %s", commission.id, exc)
                self._candidates.pop(commission.id, None)
                self._excerpts.pop(commission.id, None)
                await self._fail(
                    commission.id, f"the task agent could not be started: {exc}", said="start", detail=str(exc),
                    stops_seen=stops_seen,
                )
                if on_launch_result is not None:
                    try:
                        await asyncio.shield(on_launch_result(False, False))
                    except Exception:  # noqa: BLE001 - finalizer never masks launch outcome
                        logger.warning("launch result callback failed for %s", commission.id, exc_info=True)
                return False
        # (Not asked about what is no longer wanted: that is said of it below, and no disk is the reason.)
        if (
            room_to_work is not None and not self._closed and (still_wanted is None or still_wanted())
            and not await room_to_work(commission)
        ):
            self._discard_unplaced(commission.id)
            return False
        # Before the looks below, which nothing awaited may come between.
        await self._read_limit()
        if self._closed:
            self._discard_unplaced(commission.id)
            await self._ledger.transition(commission.id, "failed", reason=_SHUT_DOWN_REASON)
            return False
        if still_wanted is not None and not still_wanted():
            self._discard_unplaced(commission.id)
            return False
        self._new_work_in(self._session_of.get(commission.id), stops)
        # Up to when it was filed, which is when the sentence was dispatched.
        # (Kept then already for one that was filed by the task brain.)
        self._keep_excerpt(commission, upto=commission.created_at)
        queue_with_session = self._queue_with_session(commission.id)
        placed = not queue_with_session and self._take_place(commission.id)
        filed: int | None = None
        ordering_session = self._session_of[commission.id] if queue_with_session else None
        if not placed and wait:
            # Settled before it is queued (``_settle_for_the_queue``). That
            # waits: whether it is still wanted is asked again after it, and
            # a place that came free meanwhile is taken.
            # On record as on its way into the queue for as long as anything
            # is awaited: from here to the queue nothing is.
            # A queued commission could have been filed later. While we
            # look up the order, no drain may claim this free session.
            # The last contender wakes it, including on cancellation.
            fence = (
                RefCountFence(self._ordering_for_queue).hold(ordering_session, on_zero=self.poke_queue)
                if ordering_session is not None else contextlib.nullcontext()
            )
            with ActiveSetFence(self._settling_for_queue).hold(commission.id), fence:
                try:
                    await self._settle_for_the_queue(commission.id)
                    filed = await self._filed_number(commission.id)
                    queueable = await self._still_queueable(commission.id)
                    # A raise may have run out while it was settled: read before the looks below.
                    await self._read_limit()
                except (asyncio.CancelledError, Exception):
                    self._discard_unplaced(commission.id)
                    raise
                finally:
                    stopped = commission.id in self._stopped_while_settling
                    self._stopped_while_settling.discard(commission.id)
            if stopped or not queueable:
                # Over meanwhile (cancelled with everything else, say), when
                # nothing could find it to stop it: not queued.
                self._discard_unplaced(commission.id)
                return False
            if self._closed:
                # Shut down meanwhile: what was queued then has been seen to,
                # and this would wait in the queue for nobody.
                self._discard_unplaced(commission.id)
                await self._ledger.transition(commission.id, "failed", reason=_SHUT_DOWN_REASON)
                return False
            if still_wanted is not None and not still_wanted():
                self._discard_unplaced(commission.id)
                return False
            queue_with_session = self._queue_with_session(commission.id)
            placed = not queue_with_session and self._take_place(commission.id)
        if not placed:
            if not wait:
                self._discard_unplaced(commission.id)
                await self._ledger.transition(commission.id, "failed", reason=_NO_PLACE_REASON)
                return False
            if on_handoff is not None:
                on_handoff()
            if queued_still_wanted is not None:
                self._queued_wanted[commission.id] = queued_still_wanted
            if queued_still_ready is not None:
                self._queued_ready[commission.id] = queued_still_ready
            queued: dict[str, Any] = {"ahead": self._queue_as_filed(commission.id, filed)}
            session_id = self._session_of.get(commission.id, "")
            if queue_with_session and ordering_session is None and session_id not in self._ordering_for_queue:
                # The session only became free while settling, and no
                # competing submission is arranging a wake-up.
                self.poke_queue()
            holder = self._held_by.get(session_id)
            if holder is not None and holder != commission.id:
                # Its session is at work on another commission: it is next
                # after that one, however many places are free.
                queued["behind"] = holder
            try:
                await self._ledger.append_event(commission.id, "queued", queued)
            except Exception:  # noqa: BLE001 - the note is for showing; the commission is queued
                # Told as a handing over that failed, it would be put down
                # as failed while it still has its place in the queue, and
                # be started from there later.
                logger.warning("noting that commission %s is queued failed", commission.id, exc_info=True)
            # Queued behind another commission of its session: it may be
            # carried on in a copy of the session meanwhile. Where it is not
            # looked at for that, or is not carried on after all, another
            # member may do it beside that session's (``_try_beside``).
            if apart is not None:
                self._apart[commission.id] = apart
            if not self._try_carry_on(commission):
                self._try_beside(commission.id)
            return True
        # Started as a task of its own: whoever handed the commission over may
        # be cancelled (the host shutting down), and a session half set up
        # would then belong to nobody.
        if on_handoff is not None:
            on_handoff()
        # (And what the user said in the agency: NekoPower may be switched off as it is started.)
        if commission.source in ("ask", "cron", "console") and still_wanted is not None:
            return await asyncio.shield(
                self._spawn(
                    self._launch(
                        commission.id,
                        still_wanted=still_wanted,
                        on_launch_result=on_launch_result,
                    )
                )
            )
        await asyncio.shield(self._spawn(self._launch(commission.id, on_launch_result=on_launch_result)))
        return True

    def _spawn(self, work: Awaitable[Any]) -> asyncio.Task[Any]:
        """Run starting work as a task that shutting down waits for."""
        task = asyncio.ensure_future(work)
        self._starting.add(task)
        task.add_done_callback(self._starting.discard)
        return task

    def _discard_unplaced(self, commission_id: str) -> None:
        """Drop only the state collected before a submission gets a slot or enters the queue."""
        self._candidates.pop(commission_id, None)
        self._excerpts.pop(commission_id, None)
        self._session_of.pop(commission_id, None)

    def _queue_with_session(self, commission_id: str) -> bool:
        """Let the queue order new work when a free session already has work waiting.

        _start_next can be looking up the next writer between the release of
        the session and the claim of its slot. A direct submission would skip
        the filing order then. A commission resuming its own hold keeps it.
        """
        session_id = self._session_of.get(commission_id)
        if session_id is None or session_id in self._held_by or len(self._sessions) >= self.limit:
            return False
        if session_id in self._ordering_for_queue:
            return True
        if not self._queue or not self._session_free_for(commission_id):
            return False
        try:
            return any(self._session_of.get(item) == session_id and self._ready_in_queue(item) for item in self._queue)
        except (asyncio.CancelledError, Exception):
            # The queued work keeps its turn. Only this handoff failed.
            self._discard_unplaced(commission_id)
            raise

    def _ready_in_queue(self, commission_id: str, *, report: bool = False) -> bool:
        """A temporarily paused commission keeps its turn but does not block another one."""
        ready = self._queued_ready.get(commission_id)
        try:
            return ready is None or bool(ready())
        except Exception as exc:  # noqa: BLE001 - isolate this item, without catching cancellation
            # Admission can probe the same item many times. Only the drain
            # that actually defers it warns, never each probe or later poll.
            if report and commission_id not in self._deferred_queued:
                logger.warning("Queued readiness check failed (%s), deferring this item", type(exc).__name__)
            return False

    def _take_place(self, commission_id: str) -> bool:
        """Take a place for a commission, or return False when none is free.

        Checking and taking happen with no await in between, so callers that
        run at the same time cannot together go over the limit. Nothing gets a
        place once the manager is closed.

        A place is a session open in a runtime, and with it the commission
        takes hold of its session: none is free while another commission
        holds that session, whatever the limit says. The caller has made
        the commission's session known (``_give_session``).
        """
        session_id = self._session_of.get(commission_id)
        if session_id is None or not self._session_free_for(commission_id):
            return False
        if self._closed or commission_id in self._sessions or len(self._sessions) >= self.limit:
            return False
        self._sessions[commission_id] = _Session(commission_id, session_id=session_id, stops_seen=self._starts_forgotten)
        self._held_by[session_id] = commission_id
        # That it failed before, where the ledger did not take it yet (``_fail``), does not hold any more: it goes on,
        # and may be at rest, with no session open, by the time that would be written.
        self._rows_owed.pop((commission_id, "failed"), None)
        # It is no longer idle. (One that is being summed up right now is
        # cut short where the commission is started, ``_start``.)
        self._drop_idle_timer(session_id)
        return True

    def _session_free_for(self, commission_id: str) -> bool:
        """Whether a commission's session is held by no other commission."""
        session_id = self._session_of.get(commission_id, "")
        if commission_id in self._asking_beside:
            # The user is asked whether another member is to do it, or one is being made for
            # it: it starts nowhere until that is settled (``_beside``), whoever looks, and
            # however free its session is by then.
            return False
        if self._handing_back_to.get(session_id):
            # A commission a copy handed back is being put back in its place
            # among those that wait for the session (``_handed_back``).
            return False
        if session_id in self._merging:
            # Its member is being merged into another, whose commission this is in a moment (``merge``).
            return False
        holder = self._held_by.get(session_id)
        if holder is None and session_id in self._ordering_for_queue:
            return False
        if holder is not None and holder != commission_id:
            return False
        # One task agent that writes files works in a project's own
        # directory at a time: another member that does waits until that
        # one's commission is over. Those that read only do not wait, nor
        # does the leader, nor one that works in a git worktree of its own
        # (it is not noted as one that writes there, ``_note_writer``).
        where = self._writes_in.get(session_id)
        if where is not None:
            if where[0] in self._noting:
                # Who changes files in its project is being worked out: it waits until that is known.
                return False
            for other, held in self._held_by.items():
                theirs = self._writes_in.get(other)
                # (A member and the task agents it started are one: they work on its commission.)
                if other != session_id and held != commission_id and theirs is not None:
                    if theirs[0] == where[0] and theirs[1] != where[1]:
                        return False
        return True

    def _in_hand(self, commission_id: str) -> bool:
        """Whether a commission has a place, waits for one, or is on its way to one."""
        return (
            commission_id in self._sessions
            or commission_id in self._queue
            or commission_id in self._requeueing
            or commission_id in self._taking_up
        )

    def _in_hand_for(self, commission_id: str, session_id: str) -> bool:
        """Whether a commission holds a place, waits for one, or is on its way to one in ``session_id``."""
        live = self._sessions.get(commission_id)
        if live is not None and live.session_id == session_id:
            return True
        if self._session_of.get(commission_id) != session_id:
            return False
        return (
            commission_id in self._queue
            or commission_id in self._requeueing
            or commission_id in self._taking_up
        )

    async def _out_of_copy(self, commission: Commission) -> Commission:
        """Give a commission filed for a copy that carried another one on the session the copy was made of instead.

        Such a copy answered one side question and is not gone on in
        (``_carry_on_in_copy``): what follows that up, which names the
        copy (``TaskBrain._second_round``), goes to the session itself,
        which is told what came of it (``TASK_AGENT_COMMISSION_CONTINUES_IN_COPY``).
        Should the session be busy and this be a side question as well, it
        is answered in a new copy, of the session as it stands by then.
        """
        if not commission.session_id or not _carried_on(commission):
            return commission
        place = await self._ledger.get_session(commission.session_id)
        if place is None or place.kind != "fork" or not place.forked_from:
            return commission
        if not await self._ledger.carried_on_in(place.id) or await self._ledger.has_event(commission.id, "carried_on_in_copy"):
            # A copy made by other means, or the one this commission is
            # carried on in itself.
            return commission
        moved = await self._ledger.update(commission.id, session_id=place.forked_from)
        return moved if moved is not None else commission

    async def _give_session(self, commission: Commission) -> Commission:
        """Make known the session a commission is worked on in, giving it one when it has none.

        A commission that names a session keeps it: one that follows
        another up was given that one's session once it was chosen for a
        task agent (``TaskBrain._second_round``), and one that is to be
        worked on in a copy of a session was filed with the copy
        (``fork_session``). Otherwise: a task agent started by another gets a session
        of its own, whose parent is the session of the one that started it;
        a commission filed under a project gets the project's session, the
        one all commissions of that project are worked on in, for this
        character; any other gets a new session. No model is asked.

        A session that is made for a commission takes that commission's id
        as its own, as every session did when a commission and its session
        were one: its directory is named as it always was, and only a
        commission that joins a session another one opened has a session
        id that is not its own.
        """
        from config.nekopower_settings import TASK_AGENT_SESSION_NAME_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        if commission.session_id:
            self._session_of[commission.id] = commission.session_id
            await self._note_writer(commission.session_id)
            return commission
        if commission.pr_delivery_requested:
            commission, session = await self._give_pr_worktree_session(commission)
            self._session_of[commission.id] = session.id
            await self._note_writer(session.id)
            return commission
        if commission.pr_auto_allowed:
            commission = await self._file_under_project(commission)
            if commission.project:
                try:
                    commission, session = await self._give_pr_worktree_session(commission)
                except RuntimeError:
                    # The usual project placement still works if an independent writer cannot be seated.
                    pass
                else:
                    self._session_of[commission.id] = session.id
                    await self._note_writer(session.id)
                    return commission
        if (
            self._space is not None
            and commission.parent_id is None
            and not commission.session_dir
            and commission.started_at is None
        ):
            # One of hers that starts for the first time: where it goes is
            # worked out from what it says and what is there (``families.py``).
            # A project its words name has it, as ever.
            from nekopower.host.families import LeaderWanted

            ruled = self._leader_rulings.pop(commission.id, None)
            if ruled is not None:
                # Asked about before (``_ask_for_leader``): placed with what the user said, as
                # things stand by now.
                verdict = ruled[1].verdict
                placed = await self.families.place(commission, verdict, derive=ruled[0], carried=ruled[1])
            else:
                verdict = await self.families.decide(commission)
                placed = await self.families.place(commission, verdict)
            if isinstance(placed, LeaderWanted):
                # A rule would give its project a leader: nothing is given to it until the user said.
                if verdict.members and placed.project:
                    # Task agents that became the project's members with it are its members while
                    # the user is asked: counted as ones that change files from here on, as below.
                    guessed = {member for member in verdict.members if member not in self._writes_in}
                    for member in guessed:
                        self._writes_in[member] = (placed.project, member)
                    await self._note_members(placed.project, {*verdict.members, *self._held_by}, guessed)
                raise _LeaderAsk(placed)
            commission, session = placed
            self._session_of[commission.id] = session.id
            if verdict.apart and verdict.agent:
                # Should it wait for that member, the user may be asked whether another is to do it (``_try_beside``).
                self._apart[commission.id] = verdict.agent
            guessed: set[str] = set()
            if verdict.members and commission.project:
                # Those that became the project's members count as ones that change files from
                # here on, before anything is awaited: each is looked at below, and one that does
                # not is taken off again (at work or not: it was only guessed here).
                guessed = {member for member in verdict.members if member not in self._writes_in}
                for member in guessed:
                    self._writes_in[member] = (commission.project, member)
            if not verdict.members:
                await self._note_writer(session.id)
                return commission
            # Task agents that became a project's members with it: each may be at work, and so may
            # task agents they started, which were none of a project's when they began. Until all
            # of them are noted, none that changes files starts in the project (``_noting``): one
            # that came free meanwhile would start beside one not noted yet.
            await self._note_members(commission.project, {session.id, *verdict.members, *self._held_by}, guessed)
            return commission
        commission = await self._file_under_project(commission)
        # What the session takes, as the first line of its card says until
        # a review writes a better one: what it was made for. No model is
        # asked. (A session that is there already keeps its card.)
        if commission.parent_id is not None:
            parent = await self._ledger.get(commission.parent_id)
            parent_session = await self._ledger.get_session(parent.session_id) if parent is not None else None
            lead = parent_session.name if parent_session is not None else commission.parent_id
            chosen = await self._chosen(commission.id)
            commission, session = await self._ledger.give_session(
                commission.id,
                kind="child",
                name=f"{lead}/{commission.name or commission.id}",
                parent_id=parent_session.id if parent_session is not None else None,
                # The one its starter named; a worker when it named none.
                preset=await self._preset_chosen(commission.id),
                wanted_runtime=chosen.get("runtime"),
                duty=commission.title,
                # One of a leader's team that changes files works in a git worktree (``start_team``).
                seat="tree" if chosen.get("seat") == "tree" else None,
            )
        elif commission.project and commission.project != DEFAULT_PROJECT:
            commission, session = await self._project_home(commission)
        else:
            commission, session = await self._ledger.give_session(
                commission.id,
                kind="single",
                name=truncate_to_tokens(commission.title, TASK_AGENT_SESSION_NAME_MAX_TOKENS),
                duty=commission.title,
            )
        self._session_of[commission.id] = session.id
        await self._note_writer(session.id)
        # The model it is sent to is settled as the commission starts in it,
        # which is now unless it waits for a place (``_start``).
        return commission

    async def _give_pr_worktree_session(self, commission: Commission) -> tuple[Commission, Session]:
        """Give a PR task a worktree member of a known project."""
        from config.nekopower_settings import PROJECT_MEMBERS_MAX
        from nekopower.host.orchestrator import WORKING_PRESET
        from nekopower.host.paths import same_directory

        commission = await self._file_under_project(commission)
        if self._space is None or not commission.project or commission.project == DEFAULT_PROJECT:
            raise RuntimeError("Name a project with a Git working directory for PR delivery.")
        project, readable = await self._space.read_project(commission.project)
        if not readable or project is None or not project.workdir or not await asyncio.to_thread(Path(project.workdir).is_dir):
            raise RuntimeError("Set the project's Git working directory before requesting PR delivery.")
        if not commission.pr_delivery_requested and not await self.tree_possible(project.name, project.workdir):
            raise RuntimeError("This project cannot currently make a PR worktree.")

        async with self.families.placing:
            members = [
                member for member in await self._ledger.members(commission.lanlan_name, project.name)
                if await self._ledger.session_alive(member)
            ]
            earlier = await self._ledger.get(commission.continues) if commission.continues else None
            if earlier is not None:
                members.sort(key=lambda member: member.id != earlier.session_id)
            for member in members:
                if member.seat != "tree" or not same_directory(member.workdir, project.workdir):
                    continue
                try:
                    changes = (await self._template_of(member)).changes_files
                except RuntimeError:
                    continue
                if changes:
                    moved = await self._ledger.update(commission.id, session_id=member.id, workdir=project.workdir)
                    return moved or commission, member
            if len(members) >= PROJECT_MEMBERS_MAX:
                raise RuntimeError("This project has no free member slot or worktree member for PR delivery.")
            commission = await self._ledger.update(commission.id, workdir=project.workdir) or commission
            name = await self._ledger.member_name(commission.lanlan_name, project.name, project.name)
            return await self._ledger.give_session(
                commission.id, kind="line", name=name, preset=WORKING_PRESET,
                duty=project.description or commission.title, seat="tree",
            )

    async def _project_home(self, commission: Commission) -> tuple[Commission, Session]:
        """Give a commission of a project that was not sent anywhere (``families.py``) its session; returns both.

        One that was started before it had a session, or that names its
        own directory. The leader of its project when that has one; else
        the member last in use that can still be gone on with; else a new
        member. No leader is made here: one that only hands work on is
        made where a project is found to want one (``Families.place``).
        """
        from nekopower.host.orchestrator import WORKING_PRESET

        project = str(commission.project)
        about = await self._project_about(project) or commission.title
        # As where a commission is placed: no leader is made, and no other member named, between the look and the giving.
        async with self.families.placing:
            if await self._ledger.lead_session(commission.lanlan_name, project) is not None:
                return await self._ledger.give_session(commission.id, kind="project", name=project, duty=about)
            for member in await self._ledger.members(commission.lanlan_name, project):
                if await self._ledger.session_alive(member):
                    moved = await self._ledger.update(commission.id, session_id=member.id)
                    return moved or commission, member
            name = await self._ledger.member_name(commission.lanlan_name, project, project)
            return await self._ledger.give_session(
                commission.id, kind="line", name=name, preset=WORKING_PRESET, duty=about
            )

    async def _note_writer(self, session_id: str | None, *, guessed: bool = False, batch: bool = False) -> None:
        """Note whether a session writes files in a project, for one such to work there at a time (``_session_free_for``).

        A member of a project whose preset can change files, with a tool
        that writes or edits one or through the shell
        (``Template.changes_files``), and a task agent such a member
        started that can: noted with the member it works for, which it
        does not wait for, while the members of the project wait for it
        as they wait for the member (a task agent whose stop was not
        seen through may still be at it when the member is over). Not
        the project's leader, which has none of those tools, nor what
        the leader starts, which looks and checks; not a copy, which
        reads. One whose preset cannot be read counts as one that
        changes files. What a session does through ``capability_call``
        (a plugin, a connected service) is not counted, the leader's
        included: it is none of the runtime's tools that work in the
        project's directory, and goes by the permission of its own
        category. A plugin that changes a file of the project does so
        beside whichever member is at work.
        Noted as the project and the member: by project alone do they
        wait, every character's members working in its one directory.
        """
        if not session_id:
            return
        try:
            # Asked again where the ledger cannot be read just now: left unnoted, it would not wait.
            kept = await self._looked(
                lambda: self._ledger.get_session(session_id), what="for whether a session changes files in a project"
            )
            member = kept
            if kept is not None and kept.kind == "child" and kept.parent_id:
                member = await self._looked(
                    lambda: self._ledger.get_session(kept.parent_id), what="for the member a task agent works for"
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - left as it was known
            logger.warning("whether session %s changes files in a project could not be read", session_id, exc_info=True)
            return
        if (
            kept is None
            or member is None
            or member.kind != "line"
            or not member.project
            or member.project == DEFAULT_PROJECT
        ):
            self._unnote_writer(session_id, guessed=guessed, batch=batch)
            return
        # A run under way has the tools it was opened with, whatever its preset says by now.
        live = self._sessions.get(self._held_by.get(session_id) or "")
        opened = live.changes_files if live is not None and live.session_id == session_id else None
        if opened is not None:
            changes = opened
        else:
            try:
                changes = (await self._template_of(kept)).changes_files
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - not told: held to the rule
                changes = True
        if changes and ((kept is not member and kept.seat == "tree") or await self._works_in_tree(member)):
            # It changes files in a git worktree of its own, and so does a task agent it
            # started: neither waits for whoever works in the project's directory, nor is
            # waited for there. (Known of where it works, not guessed: taken off at work too.)
            self._unnote_writer(session_id, guessed=True, batch=batch)
            return
        if changes:
            self._writes_in[session_id] = (member.project, member.id)
        else:
            # (Known of the run itself, it is as good as looked at: taken off though it is at work.)
            self._unnote_writer(session_id, guessed=guessed or opened is not None, batch=batch)

    def _unnote_writer(self, session_id: str, *, guessed: bool = False, batch: bool = False) -> None:
        """Take a session off the ones that change files in a project, unless a run of it is under way.

        One at work was opened with the tools its preset had then: a
        template changed since, or a new commission filed for it, does
        not make that run one that reads. It is looked at again with the
        next commission, once this one let go of it. One that was noted
        on a guess (``guessed``: as it became a project's member, before
        it was looked at) is taken off whether at work or not: nothing
        but the guess said it changes files. What waited for it is looked
        at then, unless this is one of several being noted together
        (``batch``): whoever notes them looks once they all are.
        """
        if guessed or self._held_by.get(session_id) is None:
            taken = self._writes_in.pop(session_id, None) is not None
            if taken and not batch and self._queue and not self._closed:
                # One that waited for it may start now, and nothing else may come by to say so.
                self._spawn(self._start_next())

    async def _settle_for_the_queue(self, commission_id: str) -> None:
        """Settle the model of the session of a commission that found no place, before it is queued.

        Settled as it is queued, and not by what the user sets while it
        waits (``settle_model``). A place may come free meanwhile, while it
        is not yet in the queue for whoever gives places to see: the caller
        tries again for one.
        """
        try:
            queued_in = await self._ledger.get_session(self._session_of.get(commission_id))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - queued all the same, and settled when it starts
            logger.warning("the session of commission %s could not be read to settle its model", commission_id)
            return
        if queued_in is not None:
            await self.settle_model(queued_in)

    async def _filed_number(self, commission_id: str) -> int | None:
        """Return the number that says where a commission stands in the order they were filed (``Ledger.filed_order``); None when it cannot be read."""
        try:
            return (await self._ledger.filed_order([commission_id])).get(commission_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - it waits at the end of the queue, which is all that is lost
            logger.warning("reading when commission %s was filed failed", commission_id, exc_info=True)
            return None

    def _queue_as_filed(self, commission_id: str, filed: int | None) -> int:
        """Queue a commission that was handed over, before those of its session that were filed after it; return how many are ahead of it.

        Commissions are made ready side by side (``TaskBrain._second_round``),
        and one filed later may be ready, and queued, first. In a session
        they are worked on one after the other, and a later one may build
        on what an earlier one changes: so it goes in front of the first
        that waits for the same session and was filed after it, else to
        the end. Commissions of other sessions stay in the order they came
        in. One that is to be taken up again (``_again``), whose work is
        begun, is not one it goes in front of, nor is one that is not known
        to have been filed later: it goes before those only where one filed
        later, which it is to come before, stands before them already.
        Nothing is awaited here: whoever starts the next one finds it in
        its place.
        """
        at = len(self._queue)
        if filed is not None:
            self._filed[commission_id] = filed
            session_id = self._session_of.get(commission_id)
            for index, item in enumerate(self._queue):
                if (
                    self._session_of.get(item) == session_id
                    and item not in self._again
                    and self._filed.get(item, filed) > filed
                ):
                    at = index
                    break
        self._queue.insert(at, commission_id)
        return at

    async def _still_queueable(self, commission_id: str) -> bool:
        """Return whether a commission is still to be queued after a wait: not ended meanwhile. True when unknown."""
        try:
            current = await self._ledger.get(commission_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - queued, as it would have been
            return True
        return current is not None and current.status not in ENDED_STATUSES

    async def _preset_chosen(self, commission_id: str) -> str | None:
        """Return the preset a task agent was started with by the one that started it; None when that one named none.

        On record with its commission from the moment that was filed
        (``_cb_subagent_start``), and read from there whenever it is given
        its session: also when its start failed before it had one and it
        is taken up again later, or by another host process. A task agent
        that was to read only is not opened as a worker for that.
        """
        for event in await self._ledger.events(commission_id, limit=_PRESET_ON_RECORD_WITHIN):
            if event.type == "preset":
                return str(event.payload.get("preset") or "") or None
        return None

    async def _project_about(self, project: str) -> str:
        """Return what a project is for, as its record says; empty when it says nothing or cannot be read."""
        try:
            found = await self._space.get_project(project)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the session is made all the same, with its first commission's title
            logger.warning("reading what a project is for failed", exc_info=True)
            return ""
        return found.description if found is not None else ""

    async def _opened_to_change_files(self, kept: Session) -> bool:
        """Whether a session can change files by the template it is opened by (``Template.changes_files``); raises as ``_template_of``."""
        return bool((await self._template_of(kept)).changes_files)

    async def _launch(
        self,
        commission_id: str,
        *,
        begun: bool = False,
        still_wanted: Callable[[], bool] | None = None,
        on_launch_result: Callable[[bool, bool], Awaitable[None]] | None = None,
    ) -> bool:
        """Start a commission whose place is taken; a place it leaves unused goes to the queue."""
        started = False
        outcome: list[str] = []
        try:
            with call_audit.commission_entry():
                started = await self._start(
                    commission_id, begun=begun, still_wanted=still_wanted, outcome=outcome
                )
            if not started:
                await self._start_next()
            return started
        finally:
            if on_launch_result is not None:
                prompt_sent = started or outcome == ["prompted"]
                retryable = (not prompt_sent) and (
                    outcome == ["unwanted"]
                    or (
                        not outcome
                        and (self._closed or (still_wanted is not None and not still_wanted()))
                    )
                )
                try:
                    await asyncio.shield(on_launch_result(prompt_sent, retryable))
                except Exception:  # noqa: BLE001 - finalizer never masks launch outcome
                    logger.warning("launch result callback failed for %s", commission_id, exc_info=True)

    async def _start(
        self,
        commission_id: str,
        *,
        begun: bool = False,
        still_wanted: Callable[[], bool] | None = None,
        still_ready: Callable[[], bool] | None = None,
        outcome: list[str] | None = None,
    ) -> bool:
        """Open the session of a commission and give it its work. Returns whether it started.

        ``begun`` says that it is taken up again: it goes on from where its
        transcript ends with what waits to be said to it, and is told what it
        is only where that is not above (``opens_in``).

        The caller has taken the commission's place with ``_take_place``. When
        this returns False the place is given back, at once or, for a session
        that has to be closed again, once it is closed.

        ``still_wanted`` comes with a commission that was over and is taken
        up again (``tell``). A stop of everything ends what is under way,
        and such a commission is not until its status is written here: the
        stop does not find it. So it is asked here, after everything this
        waits for and before the commission is given its work. (It says no
        as well when NekoPower was switched off meanwhile.)
        """
        session = self._sessions.get(commission_id)
        if session is None:
            return False

        def unwanted() -> bool:
            return still_wanted is not None and not still_wanted()

        def paused() -> bool:
            return still_ready is not None and not still_ready()

        def receiving() -> bool:
            return (
                self._sessions.get(commission_id) is session and not session.closing and not unwanted() and not paused()
                and (session.stands is None or session.stands.status not in ENDED_STATUSES)
            )

        async def abandon_unwanted_start() -> None:
            if not await self._restore_unstarted_pr_repair(commission, detach=True):
                await self._ledger.transition(
                    commission.id, "cancelled", reason=_STOPPED_MEANWHILE_REASON,
                    only_from=("queued", "working", "waiting_user"),
                )

        brief_loaded = False
        loaded_space_fp: dict[str, Any] | None = None

        refusal: asyncio.Future[str] | None = None

        async def open_if_authorized(runtime, spec) -> bool:
            nonlocal brief_loaded, loaded_space_fp, refusal
            # A preset without memory is told nothing that was noted before:
            # it works with what it is handed. The user's rules it is told
            # like any other; they are no memory, and it may run commands.
            brief: str | None = ""
            loaded_space_fp = None
            if not spec.resume_only:
                brief, loaded_space_fp = await self._space_brief_with_fingerprint(
                    commission, receiving, rules_only=not template.remembers
                )
            if self._closed or self._sessions.get(commission_id) is not session:
                if outcome is not None and (self._closed or unwanted()):
                    outcome[:] = ["unwanted"]
                return False
            if session.closing or (session.stands is not None and session.stands.status in ENDED_STATUSES):
                if outcome is not None and (self._closed or unwanted()):
                    outcome[:] = ["unwanted"]
                self._discard(commission_id)
                return False
            if unwanted():
                if outcome is not None:
                    outcome[:] = ["unwanted"]
                await abandon_unwanted_start()
                self._discard(commission_id)
                return False
            if paused():
                moved_back = await self._ledger.transition(commission_id, "queued", reason="deferred while paused")
                if moved_back.applied:
                    await self._leave_cleared(session)
                    requeued = self._requeue_deferred(
                        commission_id,
                        session.session_id,
                        begun=begun,
                        still_wanted=still_wanted,
                        still_ready=still_ready,
                    )
                    if not requeued:
                        await self._ledger.transition(commission_id, "failed", reason=_SHUT_DOWN_REASON)
                    await self._tree_not_started(commission_id)
                else:
                    self._discard(commission_id)
                return False
            if spec.resume_only:
                # One the user began in another program is told what the user says, and no word of the host's: not the
                # user's rules for the task agents here either.
                brief_loaded = False
                spec = spec.model_copy(update={"space_brief_tokens": 0})
            elif brief is None:
                brief_loaded = False
                loaded_space_fp = None
                spec = spec.model_copy(update={"workspace_brief_unavailable": True, "space_brief_tokens": 0})
            else:
                brief_loaded = True
                if brief:
                    from utils.tokenize import count_tokens

                    if spec.instructions_encoded:
                        from nekopower.runtime.prompt import escape_system_prompt_boundary

                        encoded_brief = escape_system_prompt_boundary(brief)
                        joined = f"{spec.instructions}\n\n{encoded_brief}" if spec.instructions else encoded_brief
                    else:
                        joined = f"{spec.instructions}\n\n{brief}" if spec.instructions else brief
                    brief_tokens = await asyncio.to_thread(count_tokens, brief)
                    if self._closed or self._sessions.get(commission_id) is not session:
                        if outcome is not None and (self._closed or unwanted()):
                            outcome[:] = ["unwanted"]
                        return False
                    if session.closing or (session.stands is not None and session.stands.status in ENDED_STATUSES):
                        if outcome is not None and (self._closed or unwanted()):
                            outcome[:] = ["unwanted"]
                        self._discard(commission_id)
                        return False
                    spec = spec.model_copy(update={"instructions": joined, "space_brief_tokens": brief_tokens})
                else:
                    spec = spec.model_copy(update={"space_brief_tokens": 0})
            if driver is not None:
                # Should it refuse the session, it says so in an event, which may be
                # taken in before ``start`` returns. Marked ahead of that, or it counts
                # as the first provider output, and as the end of the commission.
                session.refused_runtime = driver.name
                if where.by == "asked" or (where.by == "owner" and account):
                    refusal = session.start_refusal = asyncio.get_running_loop().create_future()
            await runtime.start(spec)
            if driver is not None and not driver.opened(runtime, session.session_id):
                # Only the runtime that opens the session is told its preset.
                session.opened_in_runtime = False
                return True  # Authorized. The caller decides what becomes of it.
            if driver is not None:
                # (Not with the runtime that takes the place of one that refused: what that one
                # says of it may still be on its way, and is no word of this start.)
                session.refused_runtime = session.start_refusal = None
            session.opened_in_runtime = True
            if kept.model_was and choice.ident:
                # Its row says it is sent to another model than its task agent last ran on (its
                # preset was changed): it has run there once an event shows a run of this start
                # at work (``_note_ran_on``), not by the runtime having taken the command. A
                # start that is refused after this, whose first message is never sent, or whose
                # run fails before its first request, sent nothing of its conversation there.
                session.started_on = choice.ident
            if not told_as and last_as != now_as:
                # Nothing to tell it: what it is opened as is on record from here on, whatever
                # becomes of this start, for the next start to tell a change by; also one made
                # while this start was under way, which read the preset before it. (With
                # something to tell, once the session took the message that says it: a start
                # that is stopped or refused before that tells it with the next one.)
                session.started_as = now_as
                await self._note_started_as(session)
            return True

        # Read where the session's template is, below; "" until then.
        now_as = last_as = told_as = ""
        # What waits is this start's to say from the outset.
        for word in self._untold.of(commission_id):
            word.give_to(session)
        opening: list[Word] = []
        try:
            held = self._held.get(commission_id)
            if held is not None:
                # Its review is being written down this moment: it goes on
                # once that is done.
                await held.wait()
            clearing = self._clearing.get(session.session_id)
            if clearing is not None:
                # What was said in its session long ago is being removed
                # this moment; the session is opened once that is done.
                await clearing.wait()
            # The host is summing its session up this moment, nothing having
            # been at work in it: that is cut short, and the session is the
            # commission's once the runtime has let go of it.
            if not await self._stop_compacting(session.session_id):
                # The runtime has not said that it closed the session the
                # host had open. Opened for the commission now, what the
                # runtime says of that earlier opening would be taken for
                # the commission's. So the commission fails, with this as
                # its reason, and can be handed in again; the session
                # stays the host's until the runtime has said that it is
                # closed, or is gone.
                raise RuntimeError(_SESSION_NOT_GIVEN_BACK)
            commission = await self._ledger.get(commission_id)
            if commission is None or commission.status not in ("queued", "blocked", "failed", "waiting_user"):
                if outcome is not None and (self._closed or unwanted()):
                    outcome[:] = ["unwanted"]
                self._discard(commission_id)
                return False
            if not commission.session_id:
                # On record with no session: the user was asked whether another member is to do it,
                # and it could not be put back among the queued with its session (``_ask_beside``).
                # It is the session's it starts in.
                commission = await self._ledger.update(commission_id, session_id=session.session_id) or commission
            self._reported_before(commission)
            kept = await self._ledger.get_session(session.session_id)
            if kept is None:
                raise RuntimeError("the session of the commission is not on record")
            # The model the session is sent to: settled when it was made
            # (now, where it was not), and read anew.
            choice = await self.session_model(kept)
            config = self._config_of(choice, kept)
            chosen_as = kept.preset
            await self._use_project(commission)
            kept = await self._ledger.get_session(session.session_id)
            if kept is None:
                raise RuntimeError("the session of the commission is not on record")
            if kept.preset != chosen_as:
                # Given another preset since its model was read, and with it the model of that
                # one (``change_duty``): this start opens it as what is on this row, below, and
                # sends it where this row says, not where the preset it had was sent.
                choice = await self.session_model(kept)
                config = self._config_of(choice, kept)
            session.cleared_before = kept.status == "cleared"
            if session.cleared_before:
                self._bump_session_taint_gen(session.session_id)
                if kept.space_tainted:
                    await self._ledger.update_session(session.session_id, space_tainted=0)
            elif kept.space_tainted:
                self._tainted_sessions.add(session.session_id)
            # What the session may do and is told of its role. One whose
            # preset cannot be used fails here, with the reason.
            template = await self._template_of(kept)
            chosen = await self._chosen(commission.id) if commission.parent_id is not None else {}
            session.asked_in, session.started_by = chosen.get("partner") is True, kept.parent_id or ""
            if session.asked_in and chosen.get("seat") != "tree":
                # Asked in to read, where whoever asked works itself: held to that whatever
                # the user's own template of its preset allows (``partner_work.py``).
                template = template.that_reads()
            # What this start opens it as is the preset read here, whatever it is changed to
            # while the start is under way: the runtime is told (``head_of``), and puts the head
            # of its requests together anew where the one it kept was made for another. Where
            # its task agent last knew itself as another (``preset_told``), it is told of the
            # change with the first message (``duty_note`` below), once.
            now_as, last_as = kept.preset, kept.preset_told
            told_as = last_as if last_as and last_as != now_as else ""
            if (
                kept.kind == "fork"
                and kept.forked_from
                and _carried_on(commission)
                and await self._ledger.carried_on_in(kept.id)
            ):
                # A commission of the project carried on in a copy of its
                # session (``_carry_on_in_copy``), also when it is taken
                # up again there, or one that follows it up there; not one
                # filed in a copy made by other means.
                session.carries_on_for = kept.forked_from
            # Where a session is kept and where its task agent works are the
            # session's, on record from when it was first opened. Until then
            # they follow from what its first commission brings: the working
            # directory of its project, or the one it was started with.
            initial_workdir = kept.workdir or commission.workdir
            if (
                not initial_workdir
                and kept.kind == "single"
                and commission.parent_id is None
                and (not (kept.project or commission.project) or (kept.project or commission.project) == DEFAULT_PROJECT)
            ):
                initial_workdir = str(
                    self._paths.ad_hoc_work_dir(
                        commission.id, commission.title, created_at=commission.created_at
                    )
                )
            place = dataclasses.replace(
                kept, workdir=initial_workdir, project=kept.project or commission.project
            )
            from nekopower.runtime.protocol import GatewaySpec

            async def prepare_place(target_place: Any) -> tuple[str, str, str | None] | None:
                def resolve_paths() -> tuple[Any, Any, tuple[str, ...]]:
                    session_dir = self._session_dir_of(target_place)
                    workdir_path = self._workdir_of(target_place, session_dir)
                    return session_dir, workdir_path, self._path_aliases(workdir_path)

                while True:
                    session_dir_path, workdir_path, workdir_aliases = await asyncio.to_thread(resolve_paths)
                    if self._closed or self._sessions.get(commission_id) is not session:
                        return None
                    if not await self._claim_workdir_for_start(
                        commission_id, workdir_path, aliases=workdir_aliases
                    ):
                        continue
                    break

                def _mkdir_and_probe() -> tuple[str, str, str | None]:
                    # In here: where the session is kept, and which runtime holds
                    # what was said in it, is told by what is on the disk.
                    session_dir_path.mkdir(parents=True, exist_ok=True)
                    workdir_path.mkdir(parents=True, exist_ok=True)
                    owner = self._runtimes.session_owner(
                        target_place, session_dir_path, _task_agents_facade._begun_in,
                    )
                    return str(session_dir_path), str(workdir_path), owner

                from utils.asyncio_executor import to_thread_through_cancellation

                return await to_thread_through_cancellation(_mkdir_and_probe)

            prepared = await prepare_place(place)
            if prepared is None:
                if outcome is not None and (self._closed or unwanted()):
                    outcome[:] = ["unwanted"]
                self._starting_workdirs.pop(commission_id, None)
                return False
            session_path, workdir, begun_in = prepared
            # Where its session works; the commission itself may be worked on
            # in a git worktree of that directory, made now or found again
            # (``tree_work.py``). The session keeps the directory it has on
            # record: the next commission's worktree is made from there.
            home = workdir
            try:
                tree = await self._tree_to_work_in(commission, kept, home, bool(template.changes_files))
            except PullRequestUnderReview:
                self._discard(commission_id)
                return False
            if tree is not None:
                workdir = tree.workdir
                if commission.pr_auto_allowed and commission.parent_id is None and not tree.pr_url:
                    session.pr_repository = tree.pr_repository
            self._session_workdirs[commission_id] = workdir
            # Whether this commission was opened in its session before: the
            # message that says what it is was sent, and taken. And whether
            # it is the one its session is at: a commission that was stuck
            # lets the session go on with the next, and what it is told
            # after that reads as part of that other one.
            # (In this session: one begun in a copy of it and handed back
            # took its opening message there, which this one never saw.)
            opened_at = await self._ledger.opened_in(commission.id, session.session_id)
            opened = opened_at is not None
            # (And has it yet: where its runtime began the session anew since, which may have been
            # for another commission, neither that message is in it nor anything else it was told.)
            session.begun_anew = kept.begun_anew
            there = opened and await self._ledger.opened_in(commission.id, session.session_id, yet=True) is not None
            at_it = there and await self._ledger.opened_last(session.session_id, yet=True) == commission.id

            # A preset that withholds tools is held to in a runtime with tools of its own by
            # what its session is told (its role, and that those tools are not used:
            # ``preset_notes``) and by the tools of the host's it is opened without; the
            # runtime's own the host cannot keep from it. So such a session is opened
            # wherever any other would be, the leader of a project included (it hands work
            # out by the host's tools, which every runtime is served). What decides is
            # whether the runtime counts the requests of a preset that may make only so
            # many, and takes the model of one that has its own.
            where = await self._destination_of(commission, kept, template, begun_in)
            outside = kept.kind == SESSION_KIND_OUTSIDE
            if outside and self.outside_ready is not None:
                # What was said there meanwhile comes before what is done in it now.
                await self.outside_ready(kept.id)
            capabilities = self._runtimes.capabilities(where.name)
            # A partner is asked in for what it is: the model its preset or its starter has is none of its (``partner_work.py``).
            if where.by == "owner" or session.asked_in or outside:
                if not choice.agent and not capabilities.per_session_model:
                    # It goes on where it was begun, with the model that runtime has.
                    choice = await self.role_models.agent()
                    config = self._config_of(choice, kept)
                    # On record as what it is sent to, for whoever reads it.
                    await self._keep_model(kept, choice, True)
            if where.by != "owner" and not outside:
                unfit = unfit_for(capabilities, template, own_model=not choice.agent)
                if unfit is not None and where.by != "asked":
                    # Nobody meant that runtime for it, and it belongs in the built-in one.
                    where = Destination(RUNTIME_BUILTIN, where.by)
                elif unfit is not None and self._runtimes.driver_for(where.name) is not None:
                    # It was looked at when the runtime was named (``runtime_refusal``): its
                    # preset or its model was changed since, or the preset names the runtime
                    # itself. (Of one that is not there, that is the reason: ``choose``.)
                    raise RuntimeUnavailable(where.name, RUNTIME_REFUSALS[unfit], unfit)
            from nekopower.host.role_models import is_free_key

            model = await self._model_of(config)
            session.model = (config.get("base_url"), config.get("model"))
            session.free = choice.free
            session.fallback_free = (
                is_free_key(model.fallback_model.api_key) if model.fallback_model is not None else False
            )
            # As the model has them: a runtime on the user's own account sets them aside, and
            # the built-in one that takes over from it has them again.
            model_keys = (session.free, session.fallback_free)
            session.fallback_model = (
                model.fallback_model.model if model.fallback_model is not None else None
            )

            runtime_name, runtime, fallback = await self._choose_runtime(model, where)
            # Uninstall/replace must see this commission before pre-compaction or gateway setup yields.
            session.runtime, session.runtime_name = runtime, runtime_name
            driver = self._runtimes.driver_for(runtime_name)
            account = session.account = await self._account_for(kept, runtime_name, begun_in)
            if account == HOST_ACCOUNT:
                self._can_use_host_model(driver, model, choice.free)
            if self._on_own_account(runtime_name, account) or account == HOST_ACCOUNT:
                # It works on the user's own account there, and not with the model above:
                # nothing it does goes against the free daily quota. Nor does what is sent on for
                # it to that model, which is none that goes with the free key.
                session.free = False
                session.fallback_free = False
            # COMPACT-16: before resuming a long transcript of the host's on a new
            # model with a smaller context window, pre-compact once using the
            # previous larger-window model (best-effort, fail-open).
            if (
                begun_in == runtime_name
                and self._runtimes.capabilities(runtime_name).host_compacts
                and not session.cleared_before
            ):
                precompacted = await self._maybe_precompact_for_model_switch(
                    commission,
                    kept,
                    choice,
                    model,
                    workdir=home,
                    session_path=session_path,
                    template=template,
                    still_active=receiving,
                )
                if precompacted:
                    try:
                        refreshed = await self._ledger.get_session(session.session_id)
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001 - pre-compaction succeeded; fall back to cached session metadata
                        logger.warning(
                            "task agent %s: refreshing session metadata after pre-compaction failed; continuing with prior record",
                            session.session_id,
                            exc_info=True,
                        )
                        refreshed = None
                    if refreshed is not None:
                        kept = dataclasses.replace(
                            kept,
                            compacted_at=refreshed.compacted_at,
                            context_tokens=refreshed.context_tokens,
                        )
            url = await self._gateway.start() if self._gateway is not None else None
            # Freeze what the opening says immediately before its grant, by the ledger: all that waits,
            # in the order it was said, also what an earlier start or an earlier process did not get to
            # say. What is said from here on is sent once the session has this.
            await self._read_untold(commission.id)
            opening = list(self._untold.of(commission.id))
            for word in opening:
                word.give_to(session)
            # With what the user said to the commissions it goes on with, those that did not get done.
            earlier = await self._earlier_said(commission)
            gateway_spec = None
            if self._gateway is not None:
                from config.nekopower_settings import FIRST_TURN_DEVICE_TOOLS

                groups: tuple[str, ...] = ()
                browser_context = None
                custom_tools = {"tools", "tool_choice"}.intersection(model.extra_body or {})
                if FIRST_TURN_DEVICE_TOOLS and kept.kind != "fork" and not custom_tools:
                    from nekopower.device_intent import classify_device_intent

                    # On relaunch, a short follow-up like "click login" belongs to the
                    # same commission's browser task. A new commission starts afresh.
                    # After this commission's session has been summed up, the
                    # original dispatch is history. A restart or idle wake
                    # must not put a folded device back in the request.
                    summed_up = opened_at is not None and kept.compacted_at is not None and kept.compacted_at >= opened_at
                    # (Nor does what is said again to a session begun anew: nobody asks for it now.)
                    follow_up = "\n".join([
                        *(text for _each, text in ((await self._now_said(earlier, opening))[0] if not opened else ())),
                        *(word.text for word in opening if word.of_the_work and not word.heard),
                    ])
                    if not summed_up:
                        groups, browser_context = classify_device_intent(
                            commission.dispatch_text + "\n" + follow_up, browser_context=None,
                        )
                    elif follow_up:
                        _, browser_context = classify_device_intent(commission.dispatch_text, browser_context=None)
                        groups, browser_context = classify_device_intent(follow_up, browser_context=browser_context)
                    if groups and driver is not None and not driver.supports_device_schemas(runtime, model):
                        groups = ()
                token = self._gateway.issue(
                    commission.id,
                    candidate_plugin_ids=self._candidates.get(commission.id, ()),
                    supports_images=model.supports_images,
                    # A copy of a session changes nothing, whichever way; nor
                    # does a session whose preset is without the tool that calls.
                    reads_only=kept.kind == "fork" or template.calls_nothing,
                    first_turn_groups=groups,
                    # As the host filed it: a plugin in development is served to its own project alone.
                    project=commission.project,
                )
                gateway_spec = GatewaySpec(
                    url=url, token=token, opening_browser_context=browser_context if groups else None,
                )

            if unwanted():
                # Everything was stopped while this was being set up, and
                # the stop left a commission that was over alone: it stays
                # as it was. What it was to be told goes with the stop.
                if outcome is not None:
                    outcome[:] = ["unwanted"]
                # (What the user said in the agency has nobody to take it up again once its
                # request is answered: left queued and out of the queue, its session would be busy for good.)
                if commission.source in ("cron", "console") and commission.status not in ENDED_STATUSES:
                    await abandon_unwanted_start()
                elif commission.status == "queued":
                    # A PR repair has a worktree reservation to give back. Other
                    # commissions keep their status so a newer message can take over.
                    await self._restore_unstarted_pr_repair(commission, detach=True)
                self._discard(commission.id)
                await self._tree_not_started(commission.id)
                return False
            if paused():
                requeued = self._requeue_deferred(
                    commission.id,
                    session.session_id,
                    begun=begun,
                    still_wanted=still_wanted,
                    still_ready=still_ready,
                )
                if not requeued:
                    await self._ledger.transition(commission.id, "failed", reason=_SHUT_DOWN_REASON)
                await self._tree_not_started(commission.id)
                return False
            moved = await self._ledger.transition(
                commission.id,
                "working",
                reason="a task agent took it up",
                runtime=runtime_name,
                route="task_agent",
                workdir=workdir,
                session_dir=session_path,
            )
            if not moved.applied:
                # Stopped while it was being prepared.
                if outcome is not None and (self._closed or unwanted()):
                    outcome[:] = ["unwanted"]
                self._discard(commission.id)
                await self._tree_not_started(commission.id)
                return False
            # (A git worktree it goes on in is at work in from here on, and not before:
            # a start that came to nothing left it as the user was to decide on it.)
            await self._tree_at_work(commission.id, kept.id)
            # Where its session works was read above, and a commission that
            # was stuck or failed is not under way until the line before
            # this one: the user may have changed where the project works in
            # between, which nothing under way kept them from. From here on
            # it is under way and the directory stays (``Ledger.move_project``),
            # so it is read once more: a session that works somewhere else
            # by now starts there, and that is what is put on record, not
            # the directory this start began with.
            again = await self._ledger.get_session(session.session_id)
            if again is not None and again.workdir and again.workdir != kept.workdir:
                kept = again
                place = dataclasses.replace(
                    kept, workdir=kept.workdir, project=kept.project or commission.project
                )
                prepared = await prepare_place(place)
                if prepared is None:
                    self._starting_workdirs.pop(commission_id, None)
                    return False
                session_path, workdir, begun_in = prepared
                home = workdir
                self._session_workdirs[commission_id] = workdir
                commission = await self._ledger.update(commission.id, workdir=workdir) or commission
            # (A session of one commission may have been made a project's member since it
            # was read, by a commission that came for the same matter: ``Ledger.adopt``. This
            # start goes on as it began, whole: its runtime was chosen and its gateway token
            # issued by the preset as it was read, and a start that took the project's preset
            # for its tools alone would be neither. It is as with one that is at work when it
            # is made a member: the project's preset and rules are its own from its next start.
            # Only whose it is on record must not be written over: ``note_project`` below.)
            # A blocked or failed commission must be working again before its
            # opening brief can reserve a call against the new run.
            partners = await self._partners_for(commission, kept, template, opened=opened)

            async def spec_for(name: str) -> Any:
                # A runtime its sessions cannot be handed the gateway in is not handed it,
                # nor told of it: the built-in one that takes over from such a runtime is.
                return await self._spec(
                    commission, kept, model, workdir=workdir, session_dir=session_path,
                    gateway=gateway_spec if self._runtimes.capabilities(name).gateway else None,
                    template=template, head_of=now_as, account=account if name == runtime_name else "",
                    partners=tuple(partner.runtime for partner in self._partners_in(partners, name)) if self._by_tool(name) else (),
                    starts_task_agents=not self._by_tool(name),
                )

            spec = await spec_for(runtime_name)
            session.changes_files = not _CHANGING_TOOLS <= set(spec.disabled_tools)
            if session.changes_files and kept.kind == "child" and kept.parent_id and tree is None:
                # One a leader started was looked at when it asked for it
                # (``_leader_starts_readers``); its preset was read anew for
                # these tools, and a template may have changed in between.
                # It is not opened with tools its leader is without: nothing
                # would make it wait for the member that changes files in
                # the project (``_note_writer`` counts it as no member's).
                # (One of the leader's team has a git worktree to change
                # files in, ``start_team``: that one is opened.)
                starter = await self._ledger.get_session(kept.parent_id)
                if starter is not None and starter.kind == "project":
                    from config.prompts.prompts_nekopower_brain import LEADER_AGENT_CHANGES_FILES

                    raise RuntimeError(LEADER_AGENT_CHANGES_FILES)
            # Noted by the tools it is opened with: its preset was read anew for them, and may
            # say otherwise than when its session was looked at before (a template changed in
            # between). Others of its project wait for it from here on, or wait for it no more.
            await self._note_writer(session.session_id)
            # On record with the session from here on: a later commission of
            # it is opened in the same place. (That the session is at work
            # was written with the commission's status.)
            await self._ledger.update_session(
                session.session_id,
                runtime=runtime_name,
                account=account,
                # (Where the session works, not the worktree this commission has.)
                workdir=home,
                session_dir=session_path,
            )
            # Its project where it has none on record yet, and not over one it was made a
            # member of while this start was under way (what was read above is from before).
            await self._ledger.note_project(session.session_id, place.project)
            if fallback is not None:
                # It was to run elsewhere and runs in the built-in runtime instead.
                await self._ledger.append_event(
                    commission.id, "runtime_fallback",
                    {"wanted": where.name, "runtime": runtime_name, "reason": fallback},
                )
            # What the commission is: said once, in the session it is worked
            # on in, and again only where that is not there to be read, or
            # where the session has been at another commission since.
            # In three wordings, of which one is used: for a session whose
            # conversation is there to be read in the runtime that takes the
            # commission, for one that has none there (never begun, removed
            # since, or in the other runtime), and for the first of these
            # when the session was at another commission since.
            def opens_in(runtime_name: str) -> bool:
                # The commission is opened when it starts, and again when it
                # is taken up where its opening message is not: it never
                # reached the session (the start failed before the session
                # took it), or what was said is in the other runtime (began
                # in dsh, dsh is gone or would not take it), or nowhere any
                # more (removed, being old). Also when its session took the
                # opening message of another commission since: the session
                # is told which commission it is back at, and the runtime
                # keeps this message, not the other one's, through a summary.
                # Otherwise it goes on from what the session holds, with
                # what it is told now.
                return not begun or not there or begun_in != runtime_name or not at_it

            # Authorize space_brief and open the runtime session BEFORE preparing
            # space update notices or overflow prefetches so a denied or
            # unavailable brief can never leak space entries into the opening.
            if not await open_if_authorized(runtime, spec):
                return False
            if driver is not None and not session.opened_in_runtime:
                # The runtime was made ready and still opened no session. It
                # says why in an event, which came or is on its way.
                if refusal is not None:
                    refused = await self._said_of_refused_start(where.name, refusal)
                    code = getattr(refused, "code", None)
                    if where.by == "asked" or code in ACCOUNT_REFUSALS:
                        # It was asked for by name, or holds what was said and lacks only the
                        # account to go on with it: nothing else takes its place.
                        raise RuntimeUnavailable(where.name, refused, code or "runtime_not_started")
                    await self._ledger.append_event(
                        commission.id, "runtime_fallback",
                        {"wanted": where.name, "runtime": self._runtimes.fallback_name, "reason": str(refused)},
                    )
                # The reason is recorded there (``_on_error``). The runtime
                # does not hold the commission, so the built-in one takes it
                # here and now, as when it could not be made ready (starting
                # over, should it have a session of it from before): the user
                # is not left with a failed commission to hand in again.
                driver = None
                runtime_name, runtime = self._runtimes.fallback()
                session.runtime, session.runtime_name = runtime, runtime_name
                session.free, session.fallback_free = model_keys
                await self._ledger.update(commission.id, runtime=runtime_name)
                account = session.account = ""
                await self._ledger.update_session(session.session_id, runtime=runtime_name, account="")
                if gateway_spec is not None and spec.gateway is None:
                    spec = await spec_for(runtime_name)
                elif spec.account:
                    spec = spec.model_copy(update={"account": ""})
                if not await open_if_authorized(runtime, spec):
                    return False
            if driver is not None and begun_in == runtime_name and not (
                driver.capabilities.resume and driver.resumed(runtime, session.session_id)
            ):
                # The runtime is noted to have the session, and could not take it
                # up (its log is gone, say): it began a new one, in which
                # nothing was said. So the commission is opened there as in
                # a session that holds nothing, with what it is and, when
                # it follows another up, what came of that one.
                begun_in = None
            # (Not of a session the user began in another program: that one is gone on with, or none. What was
            # removed of it here is the host's own note, and what was said there is there.)
            if begun_in != runtime_name and kept.runtime and not outside:
                # On record before anything is said there: nothing it took before is in it, of no commission.
                session.begun_anew = kept.begun_anew + 1
                await self._ledger.update_session(session.session_id, begun_anew=session.begun_anew)
                there = at_it = False
            if not there and not outside and (opened or begun and begun_in != runtime_name):
                # Nor is what it was told of the commission since: that is said again with it. (Begun anew just now, also
                # where that it was opened could not be put on record: what it took is.)
                # (What is said from here on is sent once the session has this, as before.)
                again = await self._say_anew(commission.id, session.session_id)
                if again:
                    for word in again:
                        word.give_to(session)
                    opening = [word for word in self._untold.of(commission.id) if word in opening or word in again]
            # What none of their sessions had is this one's to be told, once: as it is opened first. (Looked at again: some may
            # have been said to it meanwhile, put back into the input; and which of them the session still holds is known now.)
            left_out, earlier = False, await self._earlier_said(commission)
            if not opened:
                carried, left_out = await self._carry_along(commission, session, earlier, opening)
                opening += carried
                # Whoever went on with it, a start of it having failed before, was to say what it was given as well.
                session.said_once_more += tuple(await self._ledger.carried_from(commission.id))
            for word in opening:
                # An answer the user gives only now is to what another session asked, or this one before that.
                word.asked_elsewhere = word.kind == "answer" and not there and not outside

            # With each of them, what the repository it works in keeps for
            # agents: looked for once, where the session works. Not looked
            # for when the commission is not opened in this runtime.
            opens_now = opens_in(runtime_name)
            documents = "" if not opens_now else await self._repository_documents(workdir, session_path)
            if session.cleared_before:
                self._prefetched_by_session.pop(session.session_id, None)
                self._snapshot_overflow_by_session.pop(session.session_id, None)
            reused_snapshot = (
                begun_in == runtime_name
                and not session.cleared_before
                and not (now_as and last_as and now_as != last_as)
            )
            if brief_loaded:
                if reused_snapshot:
                    if not opens_now:
                        space_updates, space_fp = "", None
                    else:
                        space_updates, updates_fp = await self._space_updates_notice(
                            commission, kept, rules_only=not template.remembers, reused=True
                        )
                        # Only advance marks when the update notice read succeeded;
                        # on transient read failure, keep prior marks so the next
                        # reused turn still delivers the notice once readable.
                        space_fp = updates_fp
                    overflow_for_prefetch = self._snapshot_overflow_by_session.get(session.session_id)
                else:
                    space_updates, space_fp = "", loaded_space_fp
                    overflow_for_prefetch = (
                        loaded_space_fp.get("overflowed_by_scope")
                        if isinstance(loaded_space_fp, dict)
                        else None
                    )
                    if isinstance(overflow_for_prefetch, dict):
                        self._snapshot_overflow_by_session[session.session_id] = overflow_for_prefetch
                    else:
                        self._snapshot_overflow_by_session.pop(session.session_id, None)
                space_prefetch, prefetched_keys = (
                    ("", [])
                    if not opens_now
                    else await self._space_prefetch(
                        commission,
                        session.session_id,
                        remembers=bool(template.remembers),
                        overflowed_by_scope=overflow_for_prefetch,
                    )
                )
            else:
                space_updates, space_fp = "", None
                space_prefetch, prefetched_keys = "", []
            # Once, for whichever wording is said: what it says of copies of
            # the session is what is put on record as told (``_note_opened``).
            try:
                copies = await self._copies_said(commission)
            except Exception:  # noqa: BLE001 - it starts all the same; what copies did is told with the next
                logger.warning("reading what copies of a session finished failed", exc_info=True)
                self._forks_said.pop(commission.id, None)
                self._handed_said.pop(commission.id, None)
                copies = ""

            # Once as well: the sessions that may bear on a commission taken as new work, and
            # what a member that changes no files is told of a commission that needs a change.
            related = await self._related_said(commission, kept)
            role_note = self._changes_nothing_said(commission, kept, template)

            # What they had, and this one does not hold. (Not in a session of another program: that one is gone on with, or none.)
            said_before, not_all = ([], False) if outside else await self._said_before_it(earlier, opening)
            # Begun anew before, and nothing was opened in it since (the first message did not go out): it is the
            # runtime's, and there is nothing in it.
            is_empty = bool(kept.begun_anew) and await self._ledger.opened_last(session.session_id, yet=True) is None
            left_out = left_out or not_all
            from config.prompts.prompts_nekopower_brain import TASK_AGENT_SAID_EARLIER_LEFT_OUT

            # What the user said before what it was given is told with that; what they said after it, before what they said since.
            said_first = [word for word in opening if word.earlier == "first" and not word.heard]
            said_after = sorted((word for word in opening if word not in said_first), key=lambda word: not word.earlier)

            async def worded(*, cleared: bool, back: bool = False, excerpt: str = "", past: str = "") -> str:
                return await self._opening(
                    commission,
                    cleared=cleared,
                    back=back,
                    excerpt=excerpt,
                    past=past,
                    documents=documents,
                    copies=copies,
                    # (A session that was begun anew and holds nothing yet has the brief it was begun with: what changed since is news to it.)
                    space_updates="" if cleared and not is_empty else space_updates,
                    space_prefetch=space_prefetch,
                    related=related,
                    role_note=role_note,
                    pr_available=bool(session.pr_repository),
                    said_first=said_first,
                )

            # A session that holds nothing in the runtime that takes the
            # commission (the second wording) is told, besides, what she
            # and the user said just before it: a session with something
            # in it has that to tell what the commission refers to.
            excerpt_as_of = self._times_dropped(commission)
            excerpt = self._excerpt(commission)
            # And, where its task agent did something before, who it is: a session that
            # holds nothing may be one it was recalled into, or one whose record was removed.
            # (Not one whose preset has it start from nothing it noted before, ``memory: none``:
            # what it did before would colour what it is to judge afresh.)
            past = await self._past_said(commission, kept) if template.remembers else ""
            # And of the members that were merged into it since it last started, once.
            took_over = await self._took_over_said(commission, kept)
            onward = await worded(cleared=False)
            anew = (
                await worded(cleared=True, excerpt=excerpt, past=past)
                if commission.continues or excerpt or past or space_updates
                else onward
            )
            back_at_it = await worded(cleared=False, back=True) if there and not at_it else onward

            theirs = await self._outside_of(kept) is not None

            def first_message(runtime_name: str) -> tuple[list[str | Word], bool]:
                here = begun_in == runtime_name and not is_empty
                opens = opens_in(runtime_name)
                if theirs:
                    # A session the user began in another program: it is told what the user says, and no word of the host's.
                    words = [*said_first, commission.user_text or commission.dispatch_text, *said_after] if opens else opening
                    return [*words], opens
                # Which runtime it is decides the wording, as it decides
                # whether it is said: a commission that follows another up
                # in a session that began in dsh and is taken by the
                # built-in runtime finds nothing "above", and is told what
                # came of the other instead.
                said: str | Word = anew if not here else back_at_it if there else onward
                if any(word.tainted for word in said_first):
                    # What is told with it (``said_first``) brings what was read outside: so does all of it, for what may be said along.
                    said = Word(commission.id, "host", said, (0, 0), tainted=True)
                asks_in = self._partners_said(partners, runtime_name)
                session.partners_told = tuple(item.runtime for item in self._partners_in(partners, runtime_name))
                return [
                    *preset_notes(
                        told_as, now_as, template,
                        in_dsh=self._runtimes.capabilities(runtime_name).preset_in_message,
                        # Whether what was said under the other preset is in the conversation
                        # that takes this message (not removed since, nor in the other runtime).
                        above=here and not session.cleared_before, opens=opens,
                    ),
                    *(took_over if opens else []),
                    *([asks_in] if opens and asks_in else []),
                    # (An answer from another session is worded once the runtime is ready to receive it.)
                    *([said, *([TASK_AGENT_SAID_EARLIER_LEFT_OUT] if left_out else []), *said_before, *said_after] if opens else opening),
                ], opens

            text, opens = first_message(runtime_name)
            self._note_merged_said(commission.id, opens)
            if opens and (commission.pr_delivery_requested or commission.pr_auto_allowed) and commission.continues:
                await self._inherit_pr_followup_taint(commission.id, session.session_id, commission.continues)

            async def stopped_meanwhile() -> bool:
                current = await self._ledger.get(commission.id)
                if self._closed or self._sessions.get(commission.id) is not session or current is None or current.status != "working":
                    if outcome is not None and (self._closed or unwanted()):
                        outcome[:] = ["unwanted"]
                    return True
                if unwanted():
                    # Everything was stopped while its status was being
                    # written: the stop looked at a commission that was
                    # over, and this one is at work with nothing to end it.
                    # It is stopped here, as it would have been there.
                    if outcome is not None:
                        outcome[:] = ["unwanted"]
                    await abandon_unwanted_start()
                    return True
                if paused():
                    moved_back = await self._ledger.transition(commission.id, "queued", reason="deferred while paused")
                    if moved_back.applied:
                        requeued = self._requeue_deferred(
                            commission.id,
                            session.session_id,
                            begun=begun,
                            still_wanted=still_wanted,
                            still_ready=still_ready,
                            keep_session_open=True,
                        )
                        if not requeued:
                            await self._ledger.transition(commission.id, "failed", reason=_SHUT_DOWN_REASON)
                    return True
                return False

            # Starting can take a while (the runtime process coming up). A stop
            # meanwhile found no session to close; this one must get no work.
            # The first request is paid for after that and before the prompt
            # that makes it: with the quota used up, a task agent sends
            # nothing at all, and a start that fails or is stopped costs
            # nothing. (Later requests are counted as their usage is reported.)
            # Counting takes a moment too, so a stop is looked for again; a
            # stop that lands then has paid for a request it does not make.
            if await stopped_meanwhile():
                await self._close_session(session)
                return False
            if not await self._pay_first_request(session):
                if outcome is not None:
                    outcome[:] = ["failed"]
                # What the user added before and while it was being set up
                # waits for when it is taken up again. The session keeps its
                # place until its own close comes back, as every other close
                # does: a new session of the same commission started before
                # that would be released by it.
                # Taken up again after it was at work on it before (its quota
                # ran out then, say): part of it may be done, and what she is
                # told, and keeps, must not say it never started.
                await self._fail(
                    commission.id,
                    _QUOTA_RUN_REASON if opened else _QUOTA_REASON,
                    said="quota_run" if opened else "quota",
                )
                await self._close_session(session)
                self._give_back_woken(commission.id)
                return False
            # The wake requests whose text this first message brings: what
            # was handed to the commission while it had no session open (it
            # rested, or was being started), and, for one that was filed for
            # notes and is told what it is, those notes. (Read before the
            # last look at whether it was stopped: reading waits.)
            riding = [wake for word in opening for wake in word.wakes]
            if opens and commission.source == "session":
                riding = [*riding, *await self._ledger.opening_wakes(commission.id)]
            has_answers = any(word.kind == "asked" for word in opening)
            for attempt in range(2):
                run = self._permissions.current_run(commission.id) if has_answers else None
                async with self._answer_delivery(session, opening) as render:
                    while True:
                        if await stopped_meanwhile():
                            # The stop has closed the session already.
                            await self._close_session(session)
                            return False
                        if not excerpt or self._times_dropped(commission) == excerpt_as_of:
                            # (Nothing is awaited between this and the message
                            # being sent: it is not stopped, and the session is
                            # still its own, when it is.)
                            break
                        # What is kept of the main dialogue was dropped while the
                        # session was being set up, which takes a while (NekoPower
                        # went off; it may be on again by now). What was said
                        # before that is not handed over after it: the opening
                        # message is made again, without it. Making it waits for
                        # something, so whether the commission was stopped, and
                        # whether more was dropped, is looked at once more.
                        excerpt_as_of = self._times_dropped(commission)
                        excerpt = self._excerpt(commission)
                        anew = (
                            await worded(cleared=True, excerpt=excerpt, past=past)
                            if commission.continues or excerpt or past or space_updates
                            else onward
                        )
                        text, opens = first_message(runtime_name)
                        self._note_merged_said(commission.id, opens)
                    # Whether a person's words are in it: what she dispatched or the
                    # user said, told to the session for the first time (the message
                    # that tells a commission what it is, unless it was filed for
                    # notes), or something kept to be said. Not where it is only
                    # what wake requests brought; nor is it for the message that
                    # says once more what the commission is, to a session that was
                    # at another one since or holds nothing of it, nor for what that
                    # one is told again with it: nobody spoke now.
                    # (A question another session asked, which a copy answers, is
                    # what a model wrote.)
                    if run is not None and not run() and attempt == 0:
                        # A peer message ended the receiving run while we checked.
                        # Close its pending row and borrow as the current run once.
                        continue
                    said_first = opens and not opened and commission.source not in ("session", "ask", "cron")
                    nobody = not said_first and not any(word.spoken_now for word in opening)
                    if told_as:
                        # On record as started under this preset once the session took the
                        # message, which tells it of the change (``_note_opened``).
                        session.started_as = now_as
                    repair = self._pr_repair_starts.get(commission.id)
                    if repair is not None and repair.head_to_record:
                        session.pr_repair = repair
                    said, receipt, holds = render(text)
                    # (Not sent, the start fails and nothing of it is taken: it is told with the next.)
                    await self._send(
                        runtime, session, "prompt", said, words=opening, opening=opens, wakes=riding, human=not nobody,
                        tells_preset=bool(told_as), repairs=session.pr_repair is not None, receipt=receipt,
                        tainted=holds or any(word.tainted for word in (*opening, *said_before) if word.kind != "asked"),
                        # The brief's marks and the keys looked up ahead go down only once the runtime
                        # took the message (and not at all where it refuses it).
                        space_marks=space_fp if brief_loaded and (opens or not reused_snapshot) else None,
                        prefetched=tuple(prefetched_keys) if opens else (),
                    )
                    if repair is not None:
                        repair.prompt_sent = True
                    if outcome is not None:
                        outcome[:] = ["prompted"]
                break
            session.ready = True
            # What was said while the session was being set up. (Not sent, the start has failed, and all of that
            # waits for the user to take the commission up again.)
            await self._say_what_waits(commission.id)
            return True
        except asyncio.CancelledError:
            if outcome is not None and outcome != ["prompted"] and (self._closed or unwanted()):
                outcome[:] = ["unwanted"]
            if not self._closed and self._close_unstarted(session):
                # Its session is open in a runtime: the place goes to the
                # queue when its close comes back.
                raise
            if commission_id in self._deferred_queued and commission_id in self._queue:
                self._queue.remove(commission_id)
                self._again.discard(commission_id)
                self._deferred_queued.discard(commission_id)
            self._discard(commission_id)
            if not self._closed:
                # Whoever started it was cancelled; the queue still gets the place.
                self._spawn(self._start_next())
            else:
                # Shutting down gave up on this start, possibly after it was
                # recorded as working: with its session gone, the commission
                # ends here rather than be left working for nobody.
                await asyncio.shield(
                    self._ledger.transition(commission_id, "failed", reason=_SHUT_DOWN_REASON)
                )
            raise
        except Exception as exc:  # noqa: BLE001 - the commission fails with the reason
            if outcome is not None and outcome != ["prompted"]:
                outcome[:] = ["failed"]
            logger.warning("starting a task agent for %s failed: %s", commission_id, exc)
            stuck_on = exc if isinstance(exc, RuntimeUnavailable) else None
            if commission_id in self._deferred_queued and commission_id in self._queue:
                if self._close_unstarted(session):
                    # Runtime close failed transiently for a paused deferred
                    # commission: retry close in background and keep its queue
                    # entry and readiness/wanted predicates intact until release.
                    return False
                # Unrecoverable close failure: remove from the queue before
                # discarding predicates so a paused commission can never start
                # without its readiness/wanted gates.
                self._queue.remove(commission_id)
                self._again.discard(commission_id)
                self._deferred_queued.discard(commission_id)
            # Noted as a start that failed in its session before what wake requests brought it is
            # put back to wait, with nothing awaited in between: a commission
            # filed for that at once would find no pause to wait out. (Not where its work went
            # through and what came after it was refused: see ``said`` below.)
            noted = self._start_failed(session.session_id, session.stops_seen) if not session.sent else None
            # Nothing more is said to it, nor is it taken up again for what waits as it goes (``_release``):
            # its commission is about to fail.
            session.ready = False
            self._give_back_woken(commission_id)
            if not self._close_unstarted(session):
                # Before the place is given back, which has the hold on the
                # session looked at, and its status written.
                await self._leave_cleared(session)
                self._discard(commission_id)
            # Its work may have gone through before what came after it was
            # refused (what was passed on meanwhile): then it was at work.
            said = "run" if session.sent else "start"
            reason = f"the task agent could not be started: {exc}"
            if stuck_on is not None and commission_id in self._starts_awaited:
                # The task agent that asked for it is told by the tool it called, and decides there.
                self._starts_awaited[commission_id] = str(exc)

                def failed(_goes_on: Any = None) -> Awaitable[Any]:
                    return self._ledger.transition(commission_id, "failed", reason=reason)

                await self._put_down_at_last(
                    commission_id, "failed", failed, later=self._unless_it_goes_on(commission_id, failed),
                )
            else:
                await self._fail(
                    commission_id, reason, said=said, detail=str(exc), free=session.free,
                    start_noted=noted, stuck_on=stuck_on,
                )
            # A git worktree this start took as its commission's is let go of (one that was
            # stuck before ends as it was, which nothing else acts on): the user decides on it.
            await self._tree_not_started(commission_id)
            return False

    async def _said_of_refused_start(self, runtime_name: str, refusal: asyncio.Future[str]) -> str:
        """Return why the runtime a session was asked to run in opened none, as its event says (``_on_error``)."""
        await asyncio.wait({refusal}, timeout=_START_REFUSAL_WAIT_SECONDS)
        if not refusal.done():
            # It may be said and not taken in yet, behind a write that takes its time. Left for later,
            # it would be taken for word of whatever start the session has next.
            await self._caught_up()
        if refusal.done():
            return refusal.result()
        # Not said at all. It is left alone for a while by whatever does not ask for it by name, all the same.
        reason = "it opened no session"
        self._runtimes.refused(runtime_name, reason)
        return reason

    async def _account_for(self, kept: Session, runtime_name: str, begun_in: str | None) -> str:
        """Return the account a session works with in a runtime, by its id; "" for a runtime that is given none.

        The one it worked with, or was made for; for any other the one used
        last there. It does not go over to another by itself: raises
        ``RuntimeUnavailable`` (``account_gone``) where the one it is to
        work with was removed.
        """
        driver = self._runtimes.driver_for(runtime_name)
        accounts = accounts_of(driver) if driver is not None else None
        if accounts is None:
            return ""
        # (An account is one of the runtime it was kept with: another has none of that id.)
        wanted = kept.account if runtime_name == (kept.runtime or kept.wanted_runtime) else ""
        if not wanted and begun_in == runtime_name:
            # Begun there before accounts were kept.
            return "own"
        try:
            if not wanted:
                if self.default_account_of is not None:
                    return await self.default_account_of(runtime_name)
                return await accounts.default(runtime_name)
            await accounts.account(runtime_name, wanted)
        except AccountRefused as exc:
            if exc.code == "no_account":
                raise RuntimeUnavailable(
                    runtime_name, "the account it works with was removed", "account_gone", {"account": wanted},
                ) from exc
            raise RuntimeUnavailable(runtime_name, "the accounts registered for it cannot be read") from exc
        return wanted

    @staticmethod
    def _config_of(choice: Any, kept: Any) -> dict[str, Any]:
        """Return the model a session is started with; raises where none is set up."""
        config = choice.config
        if config and config.get("model"):
            return config
        if kept.account == HOST_ACCOUNT:
            # It uses that model in the program of another maker, and is stuck on it as on an account.
            raise RuntimeUnavailable(
                kept.runtime or kept.wanted_runtime, HOST_MODEL_REFUSALS["host_model_none"], "host_model_none",
                {"account": HOST_ACCOUNT},
            )
        raise RuntimeError("no model is configured for task agents")

    @staticmethod
    def _can_use_host_model(driver: Any, model: Any, free: bool) -> None:
        """Raise ``RuntimeUnavailable`` where a runtime cannot use the model the user set up with the host, and why.

        A session keeps the account it was begun with, so it is told so rather than sent to another.
        """
        from nekopower.acp.accounts import host_model_refusal

        accounts = accounts_of(driver)
        refused = host_model_refusal(accounts.host_way(driver.name) if accounts is not None else None, {
            "model": model.model, "base_url": model.base_url, "provider_type": model.provider_type,
            "api_protocol": model.api_protocol,
        }, free=free)
        if refused is not None:
            raise RuntimeUnavailable(driver.name, HOST_MODEL_REFUSALS[refused], refused, {"account": HOST_ACCOUNT})

    async def _model_of(self, config: dict[str, Any], *, resolve_fallback: bool = True) -> Any:
        """Return the ``ModelConfig`` a session is opened with, from the model as it is configured.

        With what is remembered of the model where the configuration does
        not say: whether it sees pictures, the window its sessions are
        managed for, and the length from which a conversation is summed up.
        When ``TASK_AGENT_FALLBACK_MODEL_SLOT`` (or ``NEKO_TASK_AGENT_FALLBACK_MODEL_SLOT``)
        is explicitly enabled and resolves to a distinct model, attaches it as
        ``fallback_model`` without ever blocking primary construction.
        """
        from nekopower.host.role_models import configured_fallback_model_slot
        from nekopower.runtime import ModelConfig

        if "supports_images" not in config:
            config = {**config, "supports_images": await self._sees_images(config)}
        if "context_window" not in config:
            config = {**config, "context_window": await self._context_window(config)}
        if "compact_at" not in config:
            config = {**config, "compact_at": await self._compact_at(config)}
        if isinstance(config.get("fallback_model"), dict):
            nested = await self._model_of(config["fallback_model"], resolve_fallback=False)
            config = {**config, "fallback_model": nested}
        elif resolve_fallback and config.get("fallback_model") is None:
            fallback_target = configured_fallback_model_slot()
            if fallback_target:
                role_models = getattr(self, "role_models", None)
                if role_models is not None:
                    fb_raw = await role_models.resolve_fallback(fallback_target, primary=config)
                    if fb_raw is not None:
                        try:
                            fb_model = await self._model_of(fb_raw, resolve_fallback=False)
                        except Exception:  # noqa: BLE001 - fallback config must never break primary model construction
                            logger.debug("building fallback ModelConfig failed; continuing without fallback", exc_info=True)
                        else:
                            config = {**config, "fallback_model": fb_model}
        return ModelConfig(**config)

    async def model_cache_supported(self, model: Any) -> bool:
        """Whether prompt caching has been seen working for ``model`` (a ``ModelConfig``), for ``TaskAgentSpec.cache_supported``.

        False when nothing is known, and when looking it up fails: it is a hint
        to the session and must not keep one from opening.
        """
        if self._model_capabilities is None or not getattr(model, "model", None):
            return False
        try:
            ttl_info = await self._model_capabilities.cache_ttl_info(
                getattr(model, "base_url", None),
                model.model,
                dialect=getattr(model, "api_protocol", None),
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - optional hint must not block opening
            return False
        return ttl_info.get("cache_supported") is True

    async def _spec(
        self, commission: Commission, kept: Session, model: Any, *, workdir: str, session_dir: str, gateway: Any,
        idle_compaction: bool = False, template: Any = None, head_of: str = "", account: str = "",
        partners: tuple[str, ...] = (), starts_task_agents: bool = True,
    ) -> Any:
        """Return what a runtime is given to open a session with, for the commission that is worked on in it.

        ``template`` is the preset the session is opened by (``_template_of``;
        looked up here when it is not given): the tools it withholds are
        withheld besides those below, its sessions make no more requests
        in one run than it allows, and what it says of the role is in the
        instructions. ``head_of`` is the preset this start opens it as:
        where the system prompt and the tool definitions the runtime kept
        were put together for another, it puts them together anew. Left
        out for a copy, which is opened with what it was copied with.

        ``partners`` are those it asks in with tools of the host's
        (``partner_work.py``); ``starts_task_agents`` whether its runtime
        gives it the tool that starts task agents.

        ``kept`` is the session as the ledger has it. One that was made
        from another by copying what was said in it is opened without the
        tools that write files, run commands and call capabilities
        (``TASK_AGENT_FORK_WITHHELD_TOOLS``): it has the working directory
        of the session it was copied from, and a working directory is
        written by one session at a time. Its token for the gateway
        calls nothing either (``_start``).
        """
        from config.nekopower_settings import SESSION_ASK_MAX_REQUESTS, TASK_AGENT_FORK_WITHHELD_TOOLS
        from nekopower.runtime import TaskAgentSpec
        from nekopower.runtime.protocol import RuntimeLimits

        image_retention: dict[str, int] = {}
        image_pools: dict[str, str] = {}
        if self._gateway is not None:
            # For every built-in tool that hands pictures back, whether it
            # can be called right now or not: every one of them is reached
            # through the gateway's call tool, one that is switched on while
            # the task agent works included, and its screenshots are
            # limited too.
            image_retention, image_pools = self._image_retention(self._registry.builtins())
        image_evict_at = self._image_evict_at(image_retention)
        # A task agent started by a task agent starts none itself, and
        # neither writes to sessions outside its team nor asks to be woken
        # (``_CHILD_DISABLED_TOOLS``).
        withheld = set(_CHILD_DISABLED_TOOLS) if commission.parent_id is not None else set()
        if kept.kind == "fork":
            withheld.update(TASK_AGENT_FORK_WITHHELD_TOOLS)
        if template is None:
            template = await self._template_of(kept)
        withheld.update(template.withheld())
        theirs = await self._outside_of(kept)
        if theirs is not None:
            from nekopower.acp.driver import OFFERED_TOOLS

            # A session of the user's own in another program: it gets none of the host's tools.
            withheld.update(OFFERED_TOOLS)
        task_board_path: str | None = None
        task_owner: str | None = None
        if commission.parent_id is not None:
            chosen = await self._chosen(commission.id)
            raw_board = chosen.get("task_board_path")
            if isinstance(raw_board, str) and raw_board.strip():
                task_board_path = raw_board.strip()
                task_owner = commission.name or kept.name
                if template.read_only:
                    withheld.update(("task_create", "task_update"))
        elif kept.kind == "project":
            # A project leader shares <leader_dir>/tasks.json with teammates started via
            # start_team (tree_work.py). Open the leader's board in shared mode whenever
            # any active child still targets it so neither reconcile_board_epoch() nor
            # _leave_behind() wipes live teammate tasks (top_level=True keeps full leader authority).
            from nekopower.runtime.tools.tasks import TASKS_FILENAME

            leader_board = os.path.join(session_dir, TASKS_FILENAME)
            if await self._leader_has_active_team(commission.id, leader_board):
                task_board_path = leader_board
        if kept.kind != "project":
            # Only the leader of a project hands a commission over, or starts a team for one.
            withheld.update(("hand_over", "start_team"))
        # A copy that answers a question makes no more requests than this,
        # and no session more than its preset allows. Dialogue forks use the
        # tighter ``dialogue_ask_max_requests`` ceiling (default 3).
        ask_cap = SESSION_ASK_MAX_REQUESTS
        if commission.source == "ask":
            dialogue_cap = self._ask_dialogue_fork_max_requests.get(commission.id)
            if dialogue_cap is None and commission.ask_max_requests is not None:
                dialogue_cap = int(commission.ask_max_requests)
            if dialogue_cap is None and kept.kind == "fork" and kept.forked_from:
                fork_src = await self._ledger.get_session(kept.forked_from)
                if fork_src is not None and fork_src.kind == "dialogue":
                    from config.nekopower_settings import MESSENGER_ASK_SESSION_DIALOGUE_MAX_REQUESTS

                    dialogue_cap = int(MESSENGER_ASK_SESSION_DIALOGUE_MAX_REQUESTS)
            if dialogue_cap is not None:
                ask_cap = max(1, int(dialogue_cap))
        most = [ask_cap] if commission.source == "ask" else []
        if template.max_requests is not None:
            most.append(template.max_requests)
        limits = RuntimeLimits(max_turns=min(most)) if most else RuntimeLimits()
        # (A runtime whose sessions are not given the tool for it is not told what to start with it.)
        roster = await self._roster(commission, kept, template) if starts_task_agents else ()
        instructions = self._base_instructions(
            commission, with_gateway=gateway is not None, template=template, roster=roster
        )
        space_root: str | None = None
        if self._space is not None:
            try:
                space_root = str(self._paths.space().root)
            except Exception:  # noqa: BLE001 - optional hint must not block opening
                space_root = None
        cache_supported = await self.model_cache_supported(model)
        return TaskAgentSpec(
            session_id=kept.id,
            workdir=workdir,
            session_dir=session_dir,
            account=account,
            resume_only=theirs.foreign_id if theirs is not None else "",
            partners=list(partners) if theirs is None else [],
            model=model,
            instructions=instructions if theirs is None else None,
            instructions_encoded=bool(instructions) and theirs is None,
            idle_compaction=idle_compaction,
            head_of="" if kept.kind == "fork" else head_of,
            top_level=commission.parent_id is None,
            disabled_tools=sorted(withheld),
            image_retention=image_retention,
            image_pools=image_pools,
            image_evict_at=image_evict_at,
            gateway=gateway,
            limits=limits,
            task_board_path=task_board_path,
            task_owner=task_owner,
            space_root=space_root,
            cache_supported=cache_supported,
            commission_id=commission.id,
        )

    async def _outside_of(self, kept: Session) -> Any:
        """Return the session of another program this one goes on in (``outside_records.Outside``), or None."""
        if kept.kind != SESSION_KIND_OUTSIDE:
            return None
        from nekopower.host.outside_records import OutsideRecords

        theirs = await OutsideRecords(self._ledger).get(kept.id)
        if theirs is None:
            # Never as if it were one of the host's own: that would begin another in its place.
            raise RuntimeUnavailable(kept.wanted_runtime or "", "nothing is on record of the session it goes on in", "outside_gone")
        return theirs

    async def _leader_has_active_team(self, commission_id: str, leader_board_path: str) -> bool:
        """Return whether any active child task agent (including resumable ``blocked`` children) shares ``leader_board_path``."""
        target = os.path.normcase(os.path.abspath(leader_board_path))
        try:
            # ACTIVE_STATUSES includes queued/working/waiting_user plus resumable blocked
            # teammates (e.g. awaiting worktree resolution), while excluding terminal
            # done/failed/cancelled children so historical ended teams never block future resets.
            active = await self._ledger.select(statuses=ACTIVE_STATUSES)
            for item in active:
                if item.parent_id is None:
                    continue
                chosen = await self._chosen(item.id)
                raw_board = chosen.get("task_board_path")
                if isinstance(raw_board, str) and raw_board.strip():
                    if os.path.normcase(os.path.abspath(raw_board.strip())) == target:
                        return True
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - fail safe to shared mode rather than risking wiping teammate tasks
            logger.warning(
                "checking active team members for leader commission %s failed; keeping shared board mode",
                commission_id,
                exc_info=True,
            )
            return True
        return False

    async def _leave_cleared(self, session: _Session) -> None:
        """Write a session down as cleared again after a start that failed before a runtime had it open.

        What was said in it had been removed, being old. The commission
        was set working on the way, which says of the session that it is
        at work; when the hold on it is let go it would be written down as
        closed, as one with a conversation in it. No runtime opened it:
        nothing is in it still.
        """
        if not session.cleared_before or session.opened_in_runtime:
            return
        try:
            await self._ledger.update_session(session.session_id, status="cleared")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the status is for showing; the start has failed as it is
            logger.warning("noting that a session is still cleared failed", exc_info=True)

    def _close_unstarted(self, session: _Session) -> bool:
        """Close the runtime session of a start that failed after a runtime had opened it. False when none had.

        Such a start is not over when it fails: the session is still open
        in the runtime, without its work. Discarded as one that was never
        opened, its place and the session it holds would be free while the
        runtime still has it, and the next commission of the session would
        be started into a session that is there already. Closed instead, it
        keeps both until its close comes back, as every session does.
        """
        runtime = self._runtime_of(session)
        if not session.opened_in_runtime or runtime is None or session.closing:
            return False
        session.closing = True

        async def close() -> None:
            try:
                await runtime.close(session.session_id)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a runtime that cannot close it no longer has it
                logger.warning("closing the session of a start that failed did not work", exc_info=True)
                if self._sessions.get(session.commission_id) is session:
                    if session.commission_id in self._deferred_queued and session.commission_id in self._queue:
                        await self._release(session.commission_id)
                    else:
                        self._discard(session.commission_id)
                        self._spawn(self._start_next())

        self._spawn(close())
        return True

    async def _sees_images(self, config: dict[str, Any]) -> bool:
        """Return whether the task agent model is sent pictures; see ``model_capabilities.py``."""
        if self._model_capabilities is None:
            return True
        try:
            return bool(await self._model_capabilities.sees_images(config.get("base_url"), config.get("model")))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - not knowing is the same as not having learned otherwise
            logger.warning("looking up what the task agent model can see failed", exc_info=True)
            return True

    async def _context_window(self, config: dict[str, Any]) -> int:
        """Return the window a session with the task agent model is managed for; see ``model_capabilities.py``.

        What the user set for the model, else the setting; and no more than
        the model's provider said it takes, when that was learned.
        """
        from config.nekopower_settings import TASK_AGENT_CONTEXT_WINDOW

        if self._model_capabilities is None:
            return TASK_AGENT_CONTEXT_WINDOW
        try:
            return int(await self._model_capabilities.context_window(config.get("base_url"), config.get("model")))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - not knowing is the same as nothing set and nothing learned
            logger.warning("looking up the window of the task agent model failed", exc_info=True)
            return TASK_AGENT_CONTEXT_WINDOW

    async def _compact_at(self, config: dict[str, Any]) -> int | None:
        """Return the length from which a session with the task agent model is summed up; see ``model_capabilities.py``.

        None leaves it to the runtime, which takes the same part of the
        window as the presets are of each other.
        """
        if self._model_capabilities is None:
            return None
        try:
            # Of the window this session is started with, which the model's
            # configuration may have named itself.
            window = config.get("context_window")
            return int(
                await self._model_capabilities.compact_at(
                    config.get("base_url"), config.get("model"), window=int(window) if window else None
                )
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - not knowing is the same as nothing set
            logger.warning("looking up where a conversation with the task agent model is summed up failed", exc_info=True)
            return None

    @staticmethod
    def _image_retention(capabilities: list[Any]) -> tuple[dict[str, int], dict[str, str]]:
        """Return how many screenshots of the built-in tools stay in a task agent's context.

        Every tool that needs a model that sees pictures hands screenshots
        back. The first value gives the number for each such tool; the second
        puts them all in one pool, so the number is the most that stay in
        the context at all, whichever tools they came from: what one
        screenshot may weigh is set for that many (``SCREENSHOT_MAX_BYTES``).
        """
        from config.nekopower_settings import TASK_AGENT_SCREENSHOTS_KEPT
        from nekopower.host.gateway import CALL_TOOL

        retention: dict[str, int] = {}
        for capability in capabilities:
            if capability.needs_images and capability.group:
                retention[capability.tool_name] = TASK_AGENT_SCREENSHOTS_KEPT
        if retention:
            # A task agent calls these tools by name through the gateway's
            # own call tool (they are loaded a group at a time and never
            # listed), so their screenshots come back as results of that
            # tool: counted along. Their own names stay in, for a runtime
            # that calls the gateway by them.
            retention[CALL_TOOL] = TASK_AGENT_SCREENSHOTS_KEPT
        return retention, {name: SCREENSHOT_POOL for name in retention}

    @staticmethod
    def _image_evict_at(retention: dict[str, int]) -> dict[str, int]:
        """Return hysteresis eviction trigger counts for each retained image tool.

        When ``keep >= 2`` (default 3), older images stay byte-for-byte intact
        until the pool reaches ``TASK_AGENT_SCREENSHOTS_EVICT_AT`` (default 7),
        preserving KV prompt cache across intermediate steps before batch
        evicting down to ``keep``. When ``keep <= 1``, evict immediately on the
        next image so strict single-image configs keep their exact cap.
        """
        from config.nekopower_settings import TASK_AGENT_SCREENSHOTS_EVICT_AT

        return {
            name: max(keep + 1, TASK_AGENT_SCREENSHOTS_EVICT_AT) if keep >= 2 else keep + 1
            for name, keep in retention.items()
        }

    @asynccontextmanager
    async def _answer_delivery(self, session: _Session, parts: Sequence["str | Word"]):
        """Reserve at the receiving commission; render only at the final synchronous handoff.

        Rendered, it is the text, its audit where an answer is in it, and
        whether that answer brings what was read outside: for the text it is
        sent with (``Given``). It is made of plain texts and of what is on
        record as to be said (``Word``); an answer is one of those (``asked``).
        """

        def answers(texts: Sequence["str | Word"]) -> list[Word]:
            return [part for part in texts if isinstance(part, Word) and part.kind == "asked"]

        if not answers(parts):
            yield lambda texts: (said_together(texts), None, False)
            return

        unavailable = "the session answer could not be authorized for delivery"

        def withheld(texts: Sequence["str | Word"], notice: str = DENIED_BY_SETTINGS) -> tuple[str, None, bool]:
            left_out = answers(texts)
            return said_together(notice if any(part is each for each in left_out) else part for part in texts), None, False

        owner = session.commission_id
        live = self._permissions.current_run(owner)
        has_dialogue_answer = any(part.from_dialogue for part in answers(parts))
        owner_comm_db: Any = None
        owner_space_tainted = False
        # The persisted taint is read once, AFTER the permission check below (it may wait on an approval
        # prompt), so the final synchronous handoff sees the state as of the last await.
        async with AsyncExitStack() as stack:
            # The answer was produced elsewhere. Its delivery belongs to the recipient.
            stack.enter_context(call_audit.commission_entry())
            record = None
            try:
                record = await call_audit.start_call(self._ledger, owner, "session_action", "receive_answer")
                record.status = "cancelled"
                record.scope_ref = session.session_id

                async def settle_unsubmitted():
                    if record.status != "running":
                        await call_audit.finish_call(record, record.status)

                stack.push_async_callback(settle_unsubmitted)
                decision = await self._permissions.check(
                    owner, "outside_read", scope=SessionActionScope("host:session", "receive_answer", owner), hold_once=True,
                )
            except Exception as exc:  # Fail closed without stopping the recipient's other work.
                if record is not None:
                    record.status, record.reason = "failed", "delivery_unavailable"
                logger.warning("could not register answer delivery (%s)", type(exc).__name__)
                yield lambda texts: withheld(texts, unavailable)
                return
            grant = decision.grant_id
            stack.callback(self._permissions.release_grant, grant)
            record.grant_id = self._permissions.authorization_ref(grant)
            if has_dialogue_answer:
                # The permission check above may have waited a long time (approval prompts): the ledger can
                # have marked the recipient's session tainted meanwhile without touching the in-memory sets,
                # so read the persisted taint again now, after the last await before the synchronous handoff.
                try:
                    owner_comm_db = await self._ledger.get(owner)
                    owner_space_tainted = bool(await self._ledger.commission_is_space_tainted(owner))
                except Exception as exc:  # noqa: BLE001 - fail closed if live taint status cannot be verified
                    logger.warning(
                        "could not re-verify live taint after permission check (%s)", type(exc).__name__
                    )
                    owner_space_tainted = True
            def render(texts: Sequence["str | Word"]) -> tuple[str, Any, bool]:
                if not live():
                    return withheld(texts, unavailable)  # The unsubmitted receipt stays cancelled.
                # (Of all it goes with: what a task agent of its handed back is in the same message.)
                has_tainted = any(part.tainted for part in texts if isinstance(part, Word))
                dialogue_in_texts = any(part.from_dialogue for part in answers(texts))
                recipient_tainted = False
                if dialogue_in_texts:
                    # Re-check live taint synchronously right at final handoff so external
                    # tool returns arriving after fork launch block private dialogue answers.
                    if (
                        owner_space_tainted
                        or owner in self._tainted_commissions
                        or session.session_id in self._tainted_sessions
                        or self._tainted_on_its_way(owner)
                        or has_tainted
                    ):
                        recipient_tainted = True
                    elif owner_comm_db is not None and (
                        str(getattr(owner_comm_db, "origin_trust_tier", "T0") or "T0") not in ("T0", "T1")
                        or self._is_externally_tainted(owner_comm_db)
                    ):
                        recipient_tainted = True
                if (
                    decision.allow and self._permissions.grant_active(grant)
                    and not recipient_tainted
                    and all(part.commission_id == owner for part in answers(texts))
                ):
                    record.status = "running"  # The runtime's taken or refusal event settles the row.
                    return said_together(texts), record, has_tainted
                record.status = "denied"
                if recipient_tainted:
                    record.reason = "tainted_before_delivery"
                if not decision.allow and decision.reason != DENIED_BY_SETTINGS:
                    return withheld(texts, unavailable)
                return withheld(texts)

            # A prompt can start a new task. It must not inherit this delivery as
            # the audit parent of everything the recipient does afterwards.
            yield render

    async def _send_word(self, session: _Session, word: Word, *, command: str = "steer", along: Iterable[Word] = ()) -> bool:
        """Send a session one thing that is to be said to it; False where that changed meanwhile and it waits yet.

        Nothing is awaited between whoever looked whether it can be said
        there and its being sent; but for the answer of another session,
        whose handing over is authorized first, and looked at again then.
        ``along`` is what the user said besides that goes in the same message,
        each in its place.
        """
        runtime, words = self._runtime_of(session), sorted((word, *along), key=lambda each: each.order)
        refused = [each for each in words if each.kind == "redirect" and each.back]
        for each in words:
            each.give_to(session)
        if word.kind != "asked":
            try:
                await self._send(
                    runtime, session, command, said_together(words), words=words, wakes=word.wakes,
                    human=any(each.spoken_now for each in words), tainted=any(each.tainted for each in words),
                )
            except BaseException:
                for each in refused:
                    # (As it was: known as that by whoever says it again.)
                    each.back = True
                raise
            for each in refused:
                # Refused as that, it is said as more of its work: what the pages show it was told, which its
                # being refused took from there.
                try:
                    await self._ledger.append_event(session.commission_id, "told", {"text": each.text})
                except Exception:  # noqa: BLE001 - it is for the pages; it is said all the same
                    logger.warning("noting that a refused redirect was said again failed", exc_info=True)
            return True
        sent, live = False, self._permissions.current_run(session.commission_id)
        try:
            async with self._answer_delivery(session, [word]) as render:
                if (
                    live() and self._sessions.get(session.commission_id) is session and not self._comes_along(session.commission_id)
                    and (session.stands is None or session.stands.status not in ENDED_STATUSES) and self._untold.holds(word)
                ):
                    said, receipt, holds = render([word])
                    sent = True
                    await self._send(runtime, session, command, said, words=(word,), human=False, receipt=receipt, tainted=holds)
        finally:
            if not sent and word.given_to is session:
                word.given_to = None
        return sent

    async def _send(
        self,
        runtime: Any,
        session: _Session,
        command: str,
        text: str,
        *,
        words: Iterable[Word] = (),
        human: bool,
        opening: bool = False,
        wakes: Iterable[int] = (),
        **goes_with: Any,
    ) -> None:
        """Send a session a text, and count it.

        Counted before it is sent: the end of a run that has not taken it may
        be handled while the command is on its way. ``opening`` says that
        the text opens the commission (a ``prompt``): the runtime keeps it
        word for word when it sums the conversation up.

        ``words`` is what it says of what was to be said to the commission:
        with the session from here on, until that is known to have it or to
        have turned it away (``what_became_of``). A text without any is told
        by nothing else should it not get through.

        ``wakes`` are the wake requests whose text this brings: they are on
        their way from here until the runtime says that this text, by its
        number, is in the session's conversation (``_on_taken``). A session
        that closes before that has them put back.

        ``human`` says whether a person wrote the text. The runtime is told
        only where nobody did (a note from another session, a time that has
        come, the answer of a copy of another session): that carries
        nobody's permissions, and the run it starts is not one the user
        spoke in.

        ``goes_with`` is what else goes with it until the session took it
        (the fields of ``Given``).
        """
        words, wakes = tuple(words), list(wakes)
        for word in words:
            word.give_to(session)
            word.sent(session)
        # (What wake requests brought is known by them from here on.)
        woken = [word for word in words if word.wakes]
        self._untold.drop(woken)
        session.serial += 1
        given = Given(session.serial, words=tuple(word for word in words if not word.wakes), wakes=wakes, **goes_with)
        session.given.append(given)
        session.idle = False
        # A steer to an idle session starts a new run. An answer arriving
        # meanwhile must then wait for that run to end (``run_ended``)
        # rather than be sent as a prompt the busy session refuses.
        woke = command == "steer" and session.run_ended
        if woke:
            session.run_ended = False
        said = {} if human else {"human": False}
        try:
            if opening:
                session.opening_sent = True
                await runtime.prompt(session.session_id, text, opening=True, serial=given.serial, **said)
            else:
                await getattr(runtime, command)(session.session_id, text, serial=given.serial, **said)
        except BaseException:
            # By its own number: another text may have been sent meanwhile.
            turned_away(session, given.serial)
            for word in given.words:
                word.sent(session, taken_back=True)
            if opening:
                session.opening_sent = False
            if woke:
                session.run_ended = True
            if given.receipt is not None:
                await call_audit.finish_call(given.receipt, "failed")
            if woken and not self._closed:
                await asyncio.shield(self._put_back(given.wakes))
            raise

    def _give_back_woken(self, commission_id: str) -> None:
        """Have what wake requests brought a commission wait for whatever its session is at next: this one is over, or about to be.

        They are pending again (``_return_untaken``). Kept for this one as
        well, the same text would be said a second time when it is taken up
        again, and its being taken would count for a request that is another
        commission's by then.
        """
        woken = [word for word in self._untold.of(commission_id) if word.wakes]
        if woken:
            self._untold.drop(woken)
            if not self._closed:
                # Looked up in the ledger, and not put back from what the text
                # names: one that was put back already (the session refused it)
                # may be on its way to another commission by now.
                self._spawn(self._return_untaken(commission_id, self._ledger.fired_mark()))


    def _cancel_control_calls(self, commission_id: str) -> None:
        session = self._sessions.get(commission_id)
        if session is not None:
            for record, grant in session.control_calls.values():
                self._permissions.release_grant(grant)
                self._settle_call_soon(record, "cancelled")
            session.control_calls.clear()

    def _settle_call_soon(self, record: call_audit.Call, status: str) -> None:
        settlement = asyncio.create_task(call_audit.finish_call(record, status))
        self._control_settlements.add(settlement)
        settlement.add_done_callback(self._control_settlements.discard)

    def _finish_control_event(self, session: _Session, event: dict[str, Any]) -> None:
        pending = session.control_calls.pop(str(event.get("tool_call_id", "")), None)
        if pending is not None:
            record, grant = pending
            self._permissions.release_grant(grant)
            self._settle_call_soon(record, "failed" if event["is_error"] else "completed")

    def _close_answer_receipts(self, session: _Session) -> None:
        for given in session.given:
            if given.receipt is not None:
                self._settle_call_soon(given.receipt, "cancelled")
                given.receipt = None

    def _discard(self, commission_id: str) -> None:
        """Give a commission's place back: its session is not, or no longer, open in a runtime for it.

        The commission goes on holding its session until it is known to be
        over (``_settle_hold``): one that waits for an answer keeps it.
        """
        self._cancel_control_calls(commission_id)
        session = self._sessions.pop(commission_id, None)
        if session is not None:
            self._nobody_writes_what_waits(session)
            if session.handing_back is not None and session.session_id in self._tainted_sessions:
                # Preserve commission-level taint: the session it goes back to is known to hold what came from
                # outside only if the commission actually goes back to it (``_moved_to``).
                self._tainted_commissions.add(commission_id)
            session.first_output.set()
            self._close_answer_receipts(session)
            for whether in session.withdrawing.values():
                # Its runtime says nothing of it any more: not known to be taken back, it is not.
                if not whether.done():
                    whether.set_result(False)
            session.withdrawing.clear()
        # Drop both slot-ephemeral and round-ephemeral tables from the shared lifecycle spec;
        # terminal-only markers (e.g. ``_voice_dispatched``, ``_tainted_commissions``) stay
        # until ``_on_commission_change`` observes ``done`` / ``cancelled``.
        cleanup_commission_state(self, commission_id, CleanupScope.SLOT_EPHEMERAL, CleanupScope.ROUND_EPHEMERAL)
        self._drop_search_ruling(commission_id)
        desk = getattr(self, "plugin_desk", None)
        if desk is not None:
            # Not the checks it has yet to take up: it may only be waiting for the user (dropped once it is over).
            desk.forget(commission_id, checks=False)
        if self._gateway is not None:
            self._gateway.revoke(commission_id)
        session_id = session.session_id if session is not None else self._session_of.get(commission_id)
        if session_id and not self._closed:
            pending_gen = self._unpersisted_tainted_sessions.get(session_id)
            if pending_gen is not None:
                self._spawn_persist_session_taint(session_id, True, gen=pending_gen)
            self._spawn(self._settle_hold(session_id))

    async def _settle_hold(self, session_id: str) -> None:
        """Let a session go once the commission that holds it is over and has left the runtime.

        Until then nothing else is worked on in it: the next commission of
        the session would find a runtime session still closing, or take its
        turn in the middle of a question and its answer. Over means done,
        failed, stopped, or blocked (a blocked commission is taken up again
        when the user says more of it, and queues for its session then like
        any other). The session's status is written while it is still held.
        """
        commission_id = self._held_by.get(session_id)
        if commission_id is None or self._closed or self._in_hand_for(commission_id, session_id):
            return
        commission = await self._ledger.get(commission_id)
        if self._held_by.get(session_id) != commission_id:
            # Let go meanwhile, by another look at the same hold, and maybe
            # taken by the next commission: its status is that one's to say.
            return
        try:
            # By what the commission is when this is written, not by what
            # was read above: it may have been taken up again since (an
            # answer came), and is then at work, which is on record. What
            # follows goes by that same read, not a later one: a commission
            # that ended right after it had its session's status left as it
            # was, and keeps the hold for the look its end brings, which
            # writes the status. Let go here, that look would find the hold
            # gone and write nothing, and the session would stay ``running``.
            commission = await self._ledger.settle_session(session_id, commission_id)
        except Exception:  # noqa: BLE001 - the status is for showing; the hold is what counts
            # The hold is let go all the same: left here, nothing else
            # would ever start in the session.
            logger.warning("noting where a session stands failed", exc_info=True)
        # Looked at again: it may have been taken up, or let go, meanwhile.
        if self._held_by.get(session_id) != commission_id or self._closed or self._in_hand_for(commission_id, session_id):
            return
        same_session = (
            commission is not None
            and commission.session_id == session_id
            and self._session_of.get(commission_id, session_id) == session_id
        )
        if same_session and commission.status not in ENDED_STATUSES and not commission.resting:
            # It waits for the user, or for task agents it started.
            return
        # (One that rests lets its session go like one that is over: nobody
        # is at work on it until what it waits for comes, which may be
        # hours, and other commissions of the session are worked on
        # meanwhile. Woken, it waits for its session like any other.)
        del self._held_by[session_id]
        if commission is not None and commission.status in ("done", "cancelled"):
            self._prune_terminal_session_of(commission_id, session_id)
        if same_session and not commission.resting:
            # Nothing more is asked of the user for it, and nobody is told
            # to hand anything over: it is over (taken up again, a stuck
            # one is asked about anew). A resting commission stays in the
            # same round until it ends, so its usage refusal and remaining
            # wind-up requests stay on record.
            self._usage_settled(commission)
        if self._queue:
            self._spawn(self._start_next())
        # A note that waited because this commission was in the way may go now.
        self._kick_waker()
        # What its requests used that the ledger did not take is tried again.
        self._settle_usage_of(session_id)
        unused_copy = self._unused_ask_copies.pop(session_id, None)
        if unused_copy is not None:
            await self._discard_copy(unused_copy)
        else:
            await self._schedule_idle_compact(session_id)
        self._prune_idle_session_state(session_id)

    def _settle_hold_of(self, commission_id: str) -> None:
        """Have the hold on a commission's session looked at again, if it holds one.

        For where a commission leaves the hands it was in (the queue, a
        start or a queueing under way) with no runtime session of its own
        to end: whoever looked while it was in hand left the hold alone,
        and nobody would look again. The session would stay held by a
        commission that is over, and nothing else would ever start in it.
        """
        session_id = self._session_of.get(commission_id)
        if session_id is not None and self._held_by.get(session_id) == commission_id and not self._closed:
            self._spawn(self._settle_hold(session_id))

    def _on_commission_change(self, commission: Commission, previous: str | None) -> None:
        """A ledger listener: a commission that held its session without a place in a runtime is over."""
        if previous == "waiting_user" and not self._closed:
            # What was kept back while it waited for the user may go now.
            self._kick_waker()
        live = self._sessions.get(commission.id)
        if live is not None:
            live.stands = commission
        # What follows for the git worktree it was worked on in, and for a leader's team.
        self._tree_commission_changed(commission, previous)
        if commission.status != "working":
            self._clear_doing_state(commission.id)
        if commission.status in ENDED_STATUSES:
            self._side_said.pop(commission.id, None)
            if commission.id not in self._sessions:
                if not commission.session_id or self._held_by.get(commission.session_id) != commission.id:
                    self._usage_settled(commission)
        if commission.status in ("done", "cancelled"):
            desk = getattr(self, "plugin_desk", None)
            if desk is not None:
                # The checks it did not take up are for nobody now. (One blocked or failed may be
                # taken up again when the user says more: its checks are kept for that.)
                desk.forget(commission.id)
            # Over with what came from outside sent to its session, and no word yet of whether it took
            # that (some say so only as the turn ends, and report that they are done in the midst of it):
            # it may be in its conversation, which other work goes on in.
            if live is not None:
                self._mark_what_it_has(live, None)
            # Nobody is told any more of it: the ledger has it so with the status it wrote.
            left = [word for word in self._untold.waiting(commission.id, live) if not word.wakes]
            if left and commission.status == "done":
                # Its session turned it away as often as it is sent it (``SENT_AT_MOST``).
                logger.warning("commission %s is done; %d thing(s) said to it did not get through", commission.id, len(left))
            if live is not None and commission.status == "cancelled" and live.opening_sent and live.taken:
                # Stopped before it put out anything: its session said that it has the message that opened it, and
                # nothing went wrong there. What comes after goes on with this one.
                self._spawn(self._note_opened_or_later(live))
            # Where that waits with others as well, it is over there too if this one had ever begun: as the ledger has it.
            others = {other.commission_id for word in self._untold.of(commission.id) for other in self._untold.elsewhere(word)}
            for other in others if not self._closed else ():
                self._spawn(self._read_untold(other))
            self._untold.forget(commission.id)
            cleanup_commission_state(self, commission.id, CleanupScope.COMMISSION_TERMINAL)
            self._prune_terminal_session_of(commission.id, commission.session_id)
        if (
            commission.status in ENDED_STATUSES
            and previous not in ENDED_STATUSES
            and not self._closed
            and commission.route == "task_agent"
            and commission.session_id
            and _carried_on(commission)
        ):
            self._spawn(self._ended_in_copy(commission.session_id))
        if (
            commission.status in ENDED_STATUSES
            and previous not in ENDED_STATUSES
            and not self._closed
            # Only a task agent's commission is handed anything: one that a
            # plugin carries out has no session to hand it to, and is not
            # looked up for nothing.
            and commission.route == "task_agent"
            and commission.session_id
        ):
            self._spawn(self._return_untaken(commission.id, self._ledger.fired_mark()))
        session_id = commission.session_id
        if (
            not self._closed
            and session_id
            and commission.status in ENDED_STATUSES
            and self._held_by.get(session_id) == commission.id
            and not self._in_hand_for(commission.id, session_id)
        ):
            self._spawn(self._settle_hold(session_id))

    async def _release(self, commission_id: str) -> None:
        """Forget a session that is gone and give its place to the next in the queue.

        Called while a runtime event is handled. The next session is started
        as a task of its own, which shutting down waits for: waiting here for
        it to come up would hold up every other event meanwhile.
        """
        session = self._sessions.get(commission_id)
        # What was sent to the session and not seen taken goes back with it,
        # however it went (a runtime whose process is gone says so with an
        # error, and no ``closed`` follows): nothing is left on record as
        # handed to a session that is not there.
        back = wakes_taken_back(session) if session is not None else []
        if session is not None:
            if session.pr_repair is not None:
                await self._record_pr_repair_delivery(session.pr_repair)
            # What copies finished that it was told of and did not take: told
            # with the next commission opened in it, or steered in again.
            handed_back = []
            for given in session.given:
                self._copies_on_the_way.difference_update(given.copies)
                handed_back += given.handed_back
                given.copies, given.handed_back = [], []
            if handed_back and session.session_id:
                # Told again, should they still wait for it then (``_tell_of_copies``).
                self._handed_back_news[session.session_id] = [
                    *handed_back,
                    *self._handed_back_news.get(session.session_id, []),
                ]
        if commission_id in self._queue or commission_id in self._requeueing:
            # Queued to be taken up again: drop slot-ephemeral state while keeping
            # round-ephemeral tables (candidates, excerpts, rulings, queue predicates)
            # for the next attempt. It goes on holding its session (unless it already
            # moved out of an old copy).
            self._cancel_control_calls(commission_id)
            if session is not None:
                session.first_output.set()
                self._close_answer_receipts(session)
            for word in self._untold.of(commission_id):
                # What is still to be said outlasts the session, and does not keep it, with all it was sent.
                if word.given_to is session:
                    word.given_to = None
                if word.sent_to is session:
                    word.sent_to = None
            self._sessions.pop(commission_id, None)
            if session is not None:
                self._nobody_writes_what_waits(session)
            cleanup_commission_state(self, commission_id, CleanupScope.SLOT_EPHEMERAL)
            if (
                session is not None
                and session.session_id
                and self._held_by.get(session.session_id) == commission_id
            ):
                if commission_id in self._deferred_queued:
                    del self._held_by[session.session_id]
                elif session.session_id != self._session_of.get(commission_id) and not self._closed:
                    self._spawn(self._settle_hold(session.session_id))
            if self._gateway is not None:
                self._gateway.revoke(commission_id)
        else:
            self._discard(commission_id)
        if back and not self._closed:
            await self._put_back(back)
        if session is None or session.ready:
            # What was said to it and the session did not take, or was said as it closed: takes a commission
            # that is at work up again, and one that waits for the answer to its question where that is among it.
            self._say_soon(commission_id)
        if self._queue and not self._closed:
            self._spawn(self._start_next())

    async def _start_next(self) -> None:
        """Give free places to queued commissions, in the order they were queued."""
        # Those found, on a second look, to have to wait for another that changes files in their project.
        waits: set[str] = set()

        def held(commission_id: str) -> bool:
            # The user is taking something back, this moment, from one of its session (itself, or another), which may leave that
            # one nothing to go on with. Whether it keeps its turn is known after that (this is looked at again then), and
            # nothing of its session goes ahead of it meanwhile.
            return self._session_of.get(commission_id) in {self._session_of.get(item) for item in self._taking_back.values() if item}

        # How many places there are now, temporary raises counted in.
        await self._read_limit(give_out=False)
        # A session a commission waits for while the user is asked about it may have come free:
        # what is asked is taken back, and nothing starts in that session until that is seen
        # to. Before places are looked at: taken back though none is free for it to start at.
        # (Whoever lets a session go has places given out anew, so this comes by; one let go
        # while this waits below is seen by that, and the commission itself takes no place
        # meanwhile, ``_session_free_for``.)
        self._beside_came_free()
        while not self._closed and len(self._sessions) < self.limit:
            # One whose old session is still on its way out keeps its turn;
            # it is started when that session has gone. So does one whose
            # session another commission holds: it is next when that one is
            # over, and those behind it in other sessions go ahead meanwhile.
            commission_id = next(
                (
                    item
                    for item in self._queue
                    if item not in self._sessions and item not in waits and not held(item) and self._session_free_for(item)
                ),
                None,
            )
            if commission_id is None:
                return
            # Whether its session changes files in a project is looked at once more, as it is
            # about to start: its preset may say otherwise than when it was queued (a template
            # changed meanwhile), and it is opened by what the preset says now.
            await self._note_writer(self._session_of.get(commission_id))
            # A raise may have run out while that was read (or while the last one started).
            await self._read_limit(give_out=False)
            if self._closed or len(self._sessions) >= self.limit:
                # The last place went to another while that was read: it stays queued, for the next one that comes free.
                return
            if commission_id not in self._queue or commission_id in self._sessions or held(commission_id):
                # Taken, or gone, while that was read.
                continue
            if not self._session_free_for(commission_id):
                waits.add(commission_id)
                continue
            session_id = self._session_of.get(commission_id)
            if commission_id != next(
                item
                for item in self._queue
                if self._session_of.get(item) == session_id
                and item not in self._sessions
                and item not in waits
                and self._session_free_for(item)
            ):
                # One of its session was queued before it while that was read (``_queue_as_filed``): that one is next.
                continue
            # (From the looks above to the place being taken below nothing is awaited.)
            queued_wanted = self._queued_wanted.get(commission_id)
            if queued_wanted is not None and not queued_wanted():
                # Pin permanently unwanted before awaiting ledger cancellation so a
                # transient DB error can retry cancellation without ever starting it.
                self._queued_wanted[commission_id] = lambda: False
                try:
                    queued = await self._ledger.get(commission_id)
                    if (
                        queued is not None and queued.status == "queued"
                        and not await self._restore_unstarted_pr_repair(queued)
                    ):
                        await self._ledger.transition(
                            commission_id, "cancelled", reason=_STOPPED_MEANWHILE_REASON, only_from=("queued",),
                        )
                except Exception:  # noqa: BLE001 - keep queued state retryable on transient ledger failure
                    logger.warning(
                        "cancelling unwanted queued commission %s failed; keeping retryable",
                        commission_id,
                        exc_info=True,
                    )
                    waits.add(commission_id)
                    self._deferred_queued.add(commission_id)
                    if self._on_deferred_queue is not None:
                        self._on_deferred_queue()
                    continue
                if commission_id in self._queue:
                    self._queue.remove(commission_id)
                self._queued_wanted.pop(commission_id, None)
                self._queued_ready.pop(commission_id, None)
                self._deferred_queued.discard(commission_id)
                self._again.discard(commission_id)
                self._discard(commission_id)
                continue
            if not self._ready_in_queue(commission_id, report=True):
                waits.add(commission_id)
                self._deferred_queued.add(commission_id)
                if self._on_deferred_queue is not None:
                    self._on_deferred_queue()
                continue
            self._queue.remove(commission_id)
            self._queued_wanted.pop(commission_id, None)
            queued_ready = self._queued_ready.pop(commission_id, None)
            self._deferred_queued.discard(commission_id)
            begun = commission_id in self._again
            self._again.discard(commission_id)
            if self._take_place(commission_id):
                with call_audit.commission_entry():
                    await self._start(
                        commission_id,
                        begun=begun,
                        still_wanted=queued_wanted,
                        still_ready=queued_ready,
                    )
            else:
                # Its session is not known, which every way into the queue
                # sees to: it must not stay queued for nobody.
                logger.error("queued commission %s has no session to start in", commission_id)
                await self._fail(
                    commission_id, "the task agent could not be started: its session is not known", said="start"
                )

    def leader_asks_moot(self, lanlan_name: str, project: str) -> list[str]:
        """Take back what the user is asked about a leader for a project that has one by now; returns the commissions asked about.

        The user made its leader themselves meanwhile. Each of those
        commissions is placed once its question is answered
        (whatever with: whoever calls this sees to that), as things
        stand then, and nothing is on record of an answer of the
        user's to a question they did not answer.
        """
        moot = []
        for commission_id, whose in list(self._leader_asks.items()):
            asking = self._asking_beside.get(commission_id)
            if whose == (lanlan_name, project) and asking is not None and not asking.withdrawn:
                asking.withdrawn = "moot"
                moot.append(commission_id)
        return moot

    def _note_merged_said(self, commission_id: str, opens: bool) -> None:
        """Keep which merges a commission's first message tells of: those read for it, where it opens with what a session is told."""
        told = self._merged_ids.get(commission_id) if opens else None
        if told:
            self._merged_said[commission_id] = list(told)
        else:
            self._merged_said.pop(commission_id, None)

    async def _note_members(self, project: str | None, sessions: set[str], guessed: set[str]) -> None:
        """Look at each of these sessions for whether it changes files in a project, with none starting there meanwhile.

        For task agents that became a project's members together: until
        all of them are noted, none that changes files starts in the
        project (``_noting``). ``guessed`` are those counted as ones
        that change files before this was awaited, each of which is
        taken off again when it does not.
        """
        fence = RefCountFence(self._noting).hold(project) if project else contextlib.nullcontext()
        try:
            with fence:
                for other in sessions:
                    await self._note_writer(other, guessed=other in guessed, batch=True)
        finally:
            # What waited is looked at once, now that all of them are noted.
            if self._queue and not self._closed:
                self._spawn(self._start_next())

    async def _know_session(self, commission_id: str) -> bool:
        """Make a commission's session known to this manager, from the ledger; False for a commission without one.

        For a commission that is taken up again: this process may never
        have handed it to a task agent itself.
        """
        if commission_id in self._session_of:
            # Whether it changes files in a project is looked at as well: after a restart nothing
            # is noted yet, and a commission taken up again comes by here and not by ``_give_session``.
            await self._note_writer(self._session_of[commission_id])
            return True
        commission = await self._ledger.get(commission_id)
        if commission is None or commission.route != "task_agent":
            return False
        try:
            await self._give_session(commission)
        except _LeaderAsk as ask:
            # One that never started and is taken up again (it failed while the user was asked,
            # with the host that asked): nobody is asked here, and it is placed as in a project
            # that is to have no leader, as where nobody can be asked.
            self._leader_rulings[commission_id] = (False, ask.wanted)
            try:
                await self._give_session(commission)
            finally:
                self._leader_rulings.pop(commission_id, None)
        # (Taken up again, it is not looked at for another member: ``_try_beside`` is for what is handed over.)
        self._apart.pop(commission_id, None)
        return commission_id in self._session_of
