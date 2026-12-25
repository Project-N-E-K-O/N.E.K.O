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


"""Live commission steering: interrupt, abort, tell, answer, redirect, side-ask, and note handoff.

Method-only mixin: every instance attribute is initialized in
``TaskAgentManager.__init__`` (``nekopower.host.task_agents.manager``).
"""

from __future__ import annotations

import asyncio
import collections
import json
import os
import uuid
from collections.abc import Callable
from typing import Any

from nekopower.host.ledger import (
    ENDED_STATUSES,
    Commission,
)
from nekopower.host.runtimes import ACCOUNT_REFUSALS, RUNTIME_BUILTIN
from .lifecycle import ActiveSetFence
from .types import (
    logger,
    _NOT_SAID,
    _SHUT_DOWN_REASON,
    _STOPPED_MEANWHILE_REASON,
    _WOKEN_REASON,
    _STOPPABLE_CHILD_STATUSES,
    _Session,
    _carried_on,
    _not_sent,
    _Redirect,
    _Handed,
    _Unsaid,
    _Found,
    _NonHumanNote,
    answered_words,
    build_answers,
)

# Late-binding read point for symbols that tests rebind on
# ``nekopower.host.task_agents`` via ``monkeypatch.setattr``. Do NOT
# from-import those names here: a from-import snapshots the value at
# import time and the facade patch would silently miss this module.
from nekopower.host import task_agents as _task_agents_facade



class SteeringMixin:
    # -- driving ----------------------------------------------------------

    async def interrupt(self, commission_id: str, reason: str) -> None:
        """Fail a commission that is at work because its runtime is restarted, and let its session go.

        ``reason`` goes on record. As when the process it ran in went away:
        what was said is kept, and it goes on from there once the user says
        something to it.
        """
        await self._fail(commission_id, reason, said="hostRestart")
        await self._end_what_it_started(commission_id)
        session = self._sessions.get(commission_id)
        if session is not None:
            await self._close_session(session)

    async def interrupt_runs_in(self, runtime_name: str, reason: str) -> None:
        """``interrupt`` the commissions whose session is in a run in a runtime, which is about to be ended.

        Also one that waits for the user's answer to a question asked in the
        middle of its run (whether it may run a command, say): that run is
        what the answer would go to. Not those that wait with no run under
        way, for an answer to what they reported, a time or a task agent
        they started: they are taken up again when it comes, as after their
        runtime was idle for long.
        """
        for session in list(self._sessions.values()):
            if session.runtime_name != runtime_name or session.idle:
                continue
            # One that cannot be ended keeps neither the others nor the runtime from it.
            try:
                commission = await self._ledger.get(session.commission_id)
                waits_in_run = session.question is not None
                if commission is not None and (
                    commission.status == "working" or (commission.status == "waiting_user" and waits_in_run)
                ):
                    await self.interrupt(session.commission_id, reason)
            except Exception:  # noqa: BLE001 - its session is closed with the runtime all the same
                logger.warning("interrupting commission %s failed", session.commission_id, exc_info=True)

    async def abort(self, commission_id: str) -> None:
        """Stop a commission's task agent, and the task agents it started.

        The caller has set the commission ``cancelled`` already. Calling
        this again for it does nothing more than closing what is still open
        of it: one whose closing failed at the stop is closed then. So are
        the task agents it started that were stopped already (with it, or
        before it): one whose own closing failed is closed this way too.

        One of those that cannot be stopped or closed does not keep the
        others, nor this commission's own session, from being ended: the
        first failure is raised once the rest is done.
        """
        failed: Exception | None = None
        try:
            children = await self._ledger.select(parent_id=commission_id, statuses=_STOPPABLE_CHILD_STATUSES)
        except Exception as exc:  # noqa: BLE001 - raised once this one is ended
            logger.warning("finding what commission %s started failed", commission_id, exc_info=True)
            children, failed = [], exc
        for child in children:
            try:
                if child.status != "cancelled":
                    # Not closed unless its stop is written: closing is for a stopped one.
                    moved = await self._ledger.transition(child.id, "cancelled", reason="its parent was stopped")
                    if not moved.applied and (moved.commission is None or moved.commission.status != "cancelled"):
                        # It ended meanwhile, some other way: its session is its own.
                        continue
                # One stopped already is closed again with nothing written: a
                # ledger that cannot be written to does not keep it open.
                await self.abort(child.id)
            except Exception as exc:  # noqa: BLE001 - raised once the rest is ended
                logger.warning("stopping commission %s with its parent failed", child.id, exc_info=True)
                if failed is None:
                    failed = exc
        try:
            await self._abort_own(commission_id)
        except Exception:
            if failed is None:
                raise
            logger.warning("closing stopped commission %s failed", commission_id, exc_info=True)
        if failed is not None:
            raise failed

    async def _abort_own(self, commission_id: str) -> None:
        """``abort`` for the commission itself, once the task agents it started are seen to."""
        if commission_id in self._queue:
            self._queue.remove(commission_id)
        self._queued_wanted.pop(commission_id, None)
        self._queued_ready.pop(commission_id, None)
        self._deferred_queued.discard(commission_id)
        # Asked whether another member is to do it: nobody answers that any more.
        self._withdraw_beside(commission_id, "stopped")
        if commission_id in self._settling_for_queue:
            # On its way into the queue: it is not put there.
            self._stopped_while_settling.add(commission_id)
        self._notes.pop(commission_id, None)
        self._carried.pop(commission_id, None)
        self._resume.pop(commission_id, None)
        self._prepaid_starts.discard(commission_id)
        session = self._sessions.get(commission_id)
        if session is None:
            # Stopped before it had a place: what was kept of the main
            # dialogue for its opening message is of no use any more.
            self._excerpts.pop(commission_id, None)
            # It may have held its session without a place in a runtime (it
            # waited for an answer, or for a place to be taken up again at):
            # no runtime session ends, so the hold is looked at here.
            self._settle_hold_of(commission_id)
            return
        if session.question is not None and not session.question.done():
            session.question.cancel()
        # What it did not take goes with it, whatever its run says as it stops.
        session.to_tell, session.refused_to_tell = {}, []
        # Closing stops the run, kills its background jobs and frees the place.
        await self._close_session(session)

    async def take_back(self, commission_id: str, seq: int) -> bool:
        """Take back what the user said (the row ``seq``) to a commission that waits for its turn. Returns whether it was.

        Only while it is still among what goes along with the work once that
        is given (``tell``): from the moment it is started, its task agent
        may have it, and nothing is taken back.
        """
        rows = [
            row for row in await self._ledger.events(commission_id, after=seq - 1)
            if row.type == "told" and row.payload.get("human") is not False
        ]
        if not rows or rows[0].seq != seq:
            return False
        text = str(rows[0].payload.get("text") or "")
        # From here to where it is taken out nothing is awaited: a start takes all of them in one go.
        waits = self._notes.get(commission_id, []) if commission_id in self._queue else []
        # (What is not the user's own is a kind of its own.)
        same = [at for at, note in enumerate(waits) if type(note) is str and note == text]
        # Said more than once in the same words, it is the one that as many of them come after as on record.
        later = sum(str(row.payload.get("text") or "") == text for row in rows[1:])
        if later >= len(same):
            # Those that wait were all said after it: it went to an earlier run of it.
            return False
        at = same[len(same) - 1 - later]
        note = waits.pop(at)
        writing = asyncio.ensure_future(self._ledger.take_back_said(commission_id, seq))

        def look(written: asyncio.Future[bool]) -> None:
            if written.cancelled() or written.exception() is not None or not written.result():
                # On record as said still (that could not be written, or another page was first): it is said.
                self._notes.setdefault(commission_id, []).insert(at, note)

        writing.add_done_callback(look)
        # Whoever asks may leave; the ledger writes it all the same, and what is on record then is what counts.
        return await asyncio.shield(writing)

    async def tell(
        self,
        commission_id: str,
        text: str,
        *,
        still_wanted: Callable[[], bool] | None = None,
        recorded: bool = False,
        human: bool = True,
        allow_queue: bool = True,
        seen_question: Any = _NOT_SAID,
    ) -> bool:
        """Pass a sentence on to a commission's task agent. Returns whether it was delivered.

        ``seen_question``, where given, is the question the user saw as they
        said it (its id; None for none): the sentence is not taken where the
        commission waits on another one, for it would be taken for the answer
        to that. Not given, a sentence said while it waits is its answer.

        ``recorded``: it is on record as said already (it was being
        passed on as the commission came to be stuck, and takes it up
        again now), and is not put on record a second time.

        ``still_wanted``, when given, is asked before a commission that is
        blocked or failed is taken up again, after whatever that had to
        wait for and up to where it is given its work: False (everything
        was stopped meanwhile, or NekoPower switched off) leaves it as it
        is. Where its status was written just then, behind the back of the
        stop, it is stopped instead. With ``allow_queue=False``, a wake that
        cannot take up an ended commission immediately is left to its caller to retry.
        """
        if self._closed:
            return False
        commission = await self._ledger.get(commission_id)
        if commission is None or commission.route != "task_agent" or self._closed:
            return False
        if not allow_queue and commission.status not in ("blocked", "failed"):
            return False
        if seen_question is not _NOT_SAID:
            asked = commission.question() if commission.status == "waiting_user" else None
            if (asked.get("id") if asked else None) != seen_question:
                return False
        outbound = (
            text
            if human or isinstance(text, (_Handed, _Unsaid, _Found, _NonHumanNote))
            else _NonHumanNote(text)
        )
        is_human_msg = human and not isinstance(outbound, (_Handed, _Unsaid, _Found, _NonHumanNote))

        def _told_payload(**extra: Any) -> dict[str, Any]:
            body: dict[str, Any] = {"text": text, **extra}
            if not is_human_msg:
                body["human"] = False
            return body

        session = self._sessions.get(commission_id)
        if commission_id in self._said_while_handed:
            # Its leader is handing it over: said to the task agent it goes
            # to, once it is queued for that one (``_handed_over``). The
            # leader's session is being closed, and the other one sees
            # nothing of it.
            self._said_while_handed[commission_id].append(outbound)
            await self._ledger.append_event(commission_id, "told", _told_payload(queued=True))
            return True
        # Taken as an answer, it is the answer to the question the user saw where that is said:
        # to no other that waits by the time it is given (``answer``).
        answers = seen_question if isinstance(seen_question, str) else None
        if session is not None and self._runtime_of(session) is not None and session.awaiting_prompt:
            if human and seen_question is not _NOT_SAID and session.question_id != seen_question:
                # Asked meanwhile: not what the user answered.
                return False
            if human:
                return await self.answer(commission_id, text, question_id=answers, replied_in_chat=True)
            # Non-human inter-agent messages must never answer a user prompt;
            # queue them so they are steered once the user answers and work resumes.
            self._notes.setdefault(commission_id, []).append(outbound)
            await self._ledger.append_event(commission_id, "told", _told_payload(queued=True))
            return True
        if commission_id in self._asking_beside and commission.status == "waiting_user":
            # Not started yet, the user being asked whether another member is to do it: this
            # is no answer to that (which is a choice), and goes along with the work when it
            # is given, as what is said to any commission that is queued. (Only while it
            # waits so: one stopped a moment ago, whose question is still being taken back,
            # is over, and takes nothing.)
            self._notes.setdefault(commission_id, []).append(outbound)
            await self._ledger.append_event(commission_id, "told", _told_payload(queued=True))
            return True
        if session is None and commission.status == "waiting_user":
            # Its session was closed while it waited (an idle runtime exits).
            if human:
                return await self.answer(commission_id, text, question_id=answers, replied_in_chat=True)
            self._notes.setdefault(commission_id, []).append(outbound)
            await self._ledger.append_event(commission_id, "told", _told_payload(queued=True))
            return True
        if commission.status in ("blocked", "failed"):
            if await self._ledger.awaits_project_pr(commission_id):
                return False
            # Take it up again where its transcript ends: unless its session
            # has ended (a session of one commission, over for long), which
            # nothing is given to any more. What was said is then work of
            # its own, as for a commission that was done.
            # (Asked of the session it would be taken up in, which for one that ended in a copy
            # it was carried on in is the session the copy was made of, ``_back_from_copy``; and
            # of that one's task agent, which may have been dismissed: ``Ledger.goes_on_in``.)
            if commission.session_id and not await self._ledger.goes_on_in(
                commission.session_id, out_of_copy=_carried_on(commission)
            ):
                return False
            if still_wanted is not None and not still_wanted():
                return False
            called_off = self._called_off(commission_id)
            if called_off is not None:
                # A taking up that was called off (everything was stopped
                # after it began) gives up once it gets to look, and takes
                # back what it was to bring: this is said once that is
                # through, and brings that itself (``_back_from_copy``).
                await asyncio.wait([called_off])
                return await self.tell(
                    commission_id, outbound, still_wanted=still_wanted, recorded=recorded, human=human,
                    allow_queue=allow_queue, seen_question=seen_question,
                )
            # One that ended in a copy carried it on in is taken up in the
            # session itself, told what came of it in the copy.
            from_copy = await self._back_from_copy(commission)
            if still_wanted is not None and not still_wanted():
                return False
            if not recorded:
                await self._ledger.append_event(commission_id, "told", _told_payload(resumed=True))
            # Should it open a session with nothing said in it (its start
            # failed before, or what was said was removed, being old), it is
            # handed what was said in the main dialogue just before this:
            # what was kept when it was first handed over went when it ended.
            # (Or is still there, when its start failed and it is taken up
            # before that was let go of: this round is about what is said
            # now, so that takes its place.) Read here, and kept only if
            # this call is the one that starts or queues the round: one
            # that joins a round under way adds its words to it, and the
            # round keeps what was said before it began.
            fresh = self._said_before(commission)
            taken = await self._take_up_again(
                commission_id, outbound, still_wanted=still_wanted, excerpt=fresh, from_copy=from_copy,
                allow_queue=allow_queue,
            )
            if not taken and fresh and self._excerpts.get(commission_id) is fresh:
                del self._excerpts[commission_id]
            if not taken and from_copy:
                left = [item for item in self._notes.get(commission_id, []) if not any(item is piece for piece in from_copy)]
                if left:
                    self._notes[commission_id] = left
                else:
                    self._notes.pop(commission_id, None)
            return taken
        if session is None and commission.resting:
            # It rests, waiting for something it asked to be woken for: the
            # user's words wake it instead, and are its next work. It is
            # under way all along, so a stop of everything finds it; what is
            # asked here is whether that stop came before this sentence did.
            if still_wanted is not None and not still_wanted():
                return False
            await self._ledger.append_event(commission_id, "told", _told_payload(resumed=True))
            return await self._wake_working(commission_id, outbound, reason=_WOKEN_REASON, human=human)
        if commission.status == "queued" or (session is not None and not session.ready and not session.closing):
            called_off = self._called_off(commission_id)
            if called_off is not None:
                # What is queueing it, or setting it up, was called off and
                # ends the commission once it looks: this sentence, said
                # after that, is not added to what goes down with it.
                await asyncio.wait([called_off])
                return await self.tell(commission_id, outbound, still_wanted=still_wanted, human=human, seen_question=seen_question)
            # Not started yet, or its session not yet given its work: it goes
            # along with the work when that is given.
            self._notes.setdefault(commission_id, []).append(outbound)
            await self._ledger.append_event(commission_id, "told", _told_payload(queued=True))
            return True
        if session is not None and self._runtime_of(session) is not None:
            if session.closing or commission.status not in ("working", "waiting_user"):
                return False
            if commission_id in self._landing_ends:
                # What it changed is landed (or its run is over, ``_end``'s ``hold``), and it is being
                # put down as done this moment: whether more was said to it was looked at just before
                # (``_landed_or_not``, ``unless``), and steered
                # in now this would start a run of a commission that is done. Said to it as it
                # stands once that is written (done, this is work of its own).
                await self._landing_end_written(commission_id)
                return await self.tell(commission_id, outbound, still_wanted=still_wanted, human=human, seen_question=seen_question)
            await self._ledger.append_event(commission_id, "told", _told_payload())
            if commission_id in self._said_while_handed:
                # Its leader handed it over while that was written.
                self._said_while_handed[commission_id].append(outbound)
                return True
            # A landing may be writing how it ends this moment (as above), or the commission may
            # have come to an end while that was put on record, its session not yet on its way
            # out: gone by how it stands now, with nothing awaited between this look and the text
            # being sent.
            await self._landing_end_written(commission_id)
            stands = session.stands
            if stands is not None and stands.status in ("blocked", "failed"):
                # Stuck meanwhile (what it changed was left for the user, say): taken up again
                # with this, as what is said to any that is stuck. It is on record already.
                return await self.tell(
                    commission_id, outbound, still_wanted=still_wanted, recorded=True, human=human,
                    seen_question=seen_question,
                )
            if stands is not None and stands.status in ENDED_STATUSES:
                # Over: steered in, it would start a run in a session that is about to be closed.
                return False
            if self._sessions.get(commission_id) is not session:
                moved = await self._ledger.get(commission_id)
                if moved is not None and moved.handed_by and moved.session_id != session.session_id:
                    # Its leader handed it over while that was written, and it waits for the other
                    # task agent or is at work there: said where it is now. (Only then: a session
                    # that went for another reason is told as it was before.)
                    return await self._wake_working(commission_id, outbound, reason=_WOKEN_REASON, human=human)
            elif session.closing:
                # Still the commission's, and on its way out meanwhile (closed to rest, say): what
                # is steered in now is lost with it.
                return False
            await self._send_text(self._runtime_of(session), session, "steer", outbound, human=human, keep=True)
            return True
        return False

    async def stuck_on_runtime(self, commission: Commission) -> dict[str, Any] | None:
        """Return ``{"wanted", "reason", "code"}`` of a commission that is stuck on the runtime it is to run in, None for any other.

        One that could not start in the runtime it was asked to run in
        (``Ledger.stuck_on_runtime``), in a session in which nothing was said:
        the built-in runtime can take it over (``give_to_builtin``). Once
        another commission is or was at work there, the session stays
        where that is: said more to, this one goes on there as well. Or one
        that is stuck on the account its session works with
        (``ACCOUNT_REFUSALS``), whatever was said there: it goes on once the
        user has seen to that, and ``builtin`` says whether the built-in runtime
        can take it over all the same. (Also while its session is still being let
        go of: that is over a moment after it is stuck, and nobody is told of it.)
        """
        stuck = await self._ledger.stuck_on_runtime(commission.id)
        if stuck is None:
            return None
        if stuck["code"] in ACCOUNT_REFUSALS:
            return {**stuck, "builtin": await self._fit_for_builtin(commission)}
        if self._in_use(str(commission.session_id), except_hold_of=commission.id):
            return None
        return None if await self._holds_something(commission) else stuck

    async def _fit_for_builtin(self, commission: Commission) -> bool:
        """Whether the built-in runtime can go on with a stuck commission in its session: nothing was said there that it cannot read."""
        return not (
            await self._holds_something(commission)
            or not await self._ledger.goes_on_in(commission.session_id)
            or await self._ledger.awaits_project_pr(commission.id)
        )

    async def _holds_something(self, commission: Commission) -> bool:
        """Whether something was said in the session a commission is worked on in, in whichever runtime (or it is gone)."""
        kept = await self._ledger.get_session(commission.session_id)
        if kept is None or await self._outside_of(kept) is not None:
            # What the user began in another program is there, whether or not it could be taken up here.
            return True

        def owner() -> str | None:
            return self._runtimes.session_owner(kept, self._session_dir_of(kept), _task_agents_facade._begun_in)

        return await asyncio.to_thread(owner) is not None

    async def give_to_builtin(self, commission_id: str) -> bool:
        """Have the built-in runtime take a commission that is stuck on the one it was asked to run in, as the user says.

        For one that could not start there (``stuck_on_runtime``).
        Its session is asked for in the built-in runtime from here on, over
        what its preset names too, and the commission is started anew with
        what it was given to start with. Returns whether it was given to it:
        False for one that is not stuck on that, or not any more. What
        becomes of the start is told of the commission, as of any other's:
        that it goes to the built-in runtime stands either way. Raises
        ``LookupError`` for an unknown commission.
        """
        if self._closed:
            return False
        commission = await self._ledger.get(commission_id)
        if commission is None or commission.route != "task_agent":
            raise LookupError(commission_id)
        stuck = await self.stuck_on_runtime(commission)
        if stuck is None or not await self._fit_for_builtin(commission):
            return False
        if self._in_use(str(commission.session_id), except_hold_of=commission_id) or not (
            await self._ledger.give_to_runtime(commission_id, RUNTIME_BUILTIN)
        ):
            # Taken up meanwhile, or given to it by another press of the same button.
            return False
        await self._take_up_again(
            commission_id, None, excerpt=self._said_before(commission, upto=commission.created_at)
        )
        return True

    async def _back_from_copy(self, commission: Commission) -> "list[str] | None":
        """Put a commission that ended stuck in a copy it was carried on in on record as the session itself's.

        A copy is not gone on in once its commission ended
        (``_carry_on_in_copy``): taken up again, the commission is the
        session's. Returns what the session is told of it, ahead of
        the words that take it up: what came of it in the copy, then what
        the user said to it and answered there, none of which is above in
        the session. None for any other commission. Told so as long as the
        session itself has not opened it: also where the first taking up
        was called off after it was moved (``back_from_copy``).
        """
        import secrets

        from config.nekopower_settings import TASK_AGENT_FORK_FINDINGS_MAX_TOKENS
        from config.prompts import prompts_nekopower_brain as texts
        from config.prompts.prompts_nekopower_sessions import frame
        from utils.tokenize import truncate_to_tokens

        if not commission.session_id or not _carried_on(commission):
            return None
        place = await self._ledger.get_session(commission.session_id)
        if place is not None and place.kind == "fork" and place.forked_from and await self._ledger.carried_on_in(place.id):
            copy_id, main = place.id, str(place.forked_from)
            moved_at = await self._ledger.append_event(commission.id, "back_from_copy", {"copy": copy_id, "to": main})
            await self._ledger.update(commission.id, session_id=main)
            if copy_id in self._tainted_sessions or commission.id in self._tainted_commissions:
                self._mark_tainted(commission.id, session_id=main)
        else:
            # Moved before, and not opened in the session itself since (its
            # taking up was called off then): told now what it was to be told.
            # A closing copy session still in ``_sessions`` is not a taking-up
            # in ``main``; only work in hand for ``main`` itself already brings it.
            main = commission.session_id
            if self._in_hand_for(commission.id, main) and self._under_way.get(commission.id) is None:
                # Being taken up by what was said just before this, which
                # brings it: this goes along as more of what is said.
                return None
            moved = await self._last_back_from_copy(commission.id, main)
            if moved is None or await self._ledger.opened_in(commission.id, main) is not None:
                return None
            copy_id, moved_at = moved
        self._session_of[commission.id] = main
        # What was said to it before it was moved: not what was said to a
        # taking up that was called off after (it is said again, if at all).
        said_there = await self._told_in_copy(commission.id, before=moved_at)
        self._leave_out_what_is_told(commission.id, said_there)
        nonce = secrets.token_hex(8)
        found = _Found(
            frame(
                texts.TASK_AGENT_TAKEN_UP_FROM_COPY.format(status=commission.status, session=copy_id[:8], nonce=nonce),
                truncate_to_tokens(
                    " ".join((commission.result_summary or commission.status_reason or "").split()),
                    TASK_AGENT_FORK_FINDINGS_MAX_TOKENS,
                )
                or texts.TASK_AGENT_FORK_FOUND_NOTHING,
                nonce,
            )
        )
        return [found, *said_there]

    def _leave_out_what_is_told(self, commission_id: str, told: list[str]) -> None:
        """Take out of what is kept for a commission's next start what ``told`` says anyway, one for one.

        What was said to it in a copy is read from the ledger: kept as not
        taken there as well, it would be said twice. What ``told`` has no
        word of stays: what a task agent it started came to, and what was
        said since it left the copy (for a taking up that failed), also
        where that is the same words once more. Its old session may be on
        its way out yet, and keep what it did not take only then.
        """
        left = collections.Counter(str(text) for text in told)

        def stays(text: str) -> bool:
            if left[str(text)] <= 0:
                return True
            left[str(text)] -= 1
            return False

        kept = [text for text in self._carried.pop(commission_id, []) if stays(text)]
        if kept:
            self._carried[commission_id] = kept
        session = self._sessions.get(commission_id)
        if session is not None:
            session.refused_to_tell = [said for said in session.refused_to_tell if stays(said[1])]
            session.to_tell = {number: said for number, said in session.to_tell.items() if stays(said[1])}

    async def _last_back_from_copy(self, commission_id: str, main: str) -> tuple[str, int] | None:
        """Return the copy a commission was last moved out of to the session itself (``back_from_copy``), and that event's number; None for none."""
        if not await self._ledger.has_event(commission_id, "back_from_copy"):
            return None
        found: tuple[str, int] | None = None
        after = 0
        while True:
            page = await self._ledger.events(commission_id, after=after)
            for event in page:
                if event.type == "back_from_copy" and event.payload.get("to") == main and event.payload.get("copy"):
                    found = (str(event.payload["copy"]), event.seq)
            if not page:
                return found
            after = page[-1].seq

    async def _take_up_again(
        self,
        commission_id: str,
        text: str | None,
        *,
        still_wanted: Callable[[], bool] | None = None,
        same_round: bool = False,
        excerpt: list[Any] | None = None,
        from_copy: list[str] | None = None,
        allow_queue: bool = True,
    ) -> bool:
        """Start a commission's task agent again where its transcript ends, ``text`` its next work.

        No text is for one that never began, and starts with what it is.

        Its old session is gone or on its way out. Without a free place it is
        queued, which a stop can still end. Returns whether it was started or
        queued. A caller with ``allow_queue=False`` retries when there is a free place.

        ``same_round`` is for the answer to a question its task agent
        asked: more of the round it was at, not a new one (what was
        refused for the round, and what it has left to hand over, stand).
        ``excerpt`` is what was said in the main dialogue just before,
        for one that is taken up as a new round: kept for it when this
        call is the one that starts or queues it, and not when it only
        joins one that is doing so already.
        """
        if self._closed:
            return False
        held = self._held.get(commission_id)
        if held is not None:
            # Its review is being written down, or its old session files are
            # being removed, this moment. Queueing it changes its status as
            # starting it does, so both wait: what is written is about the
            # commission as it was, and is finished before it goes on.
            await held.wait()
            if self._closed:
                return False
        if still_wanted is not None and not still_wanted():
            # Everything was stopped while this waited. A stop does not end
            # a commission that is over; taken up now, it would start its
            # work after the stop.
            return False
        if await self._ledger.awaits_project_pr(commission_id):
            return False
        # Which session it goes on in is read from the ledger when this
        # process has not had the commission in hand before.
        if not await self._know_session(commission_id) or self._closed:
            return False
        # Before the looks below, which nothing awaited may come between.
        await self._read_limit()
        if still_wanted is not None and not still_wanted():
            # Stopped while the ledger was read.
            return False
        if not allow_queue and (
            commission_id in self._queue or commission_id in self._taking_up or commission_id in self._requeueing
        ):
            return False
        if commission_id in self._queue:
            # An earlier sentence took it up again, and it waits for a place
            # by now (this one read the commission before that was
            # written): it goes along with that one. Queued a second
            # time, it would take the place of the first sentence, or be
            # refused and be lost.
            if text is not None:
                self._notes.setdefault(commission_id, []).append(text)
            return True
        if commission_id in self._taking_up or commission_id in self._requeueing:
            called_off = self._called_off(commission_id)
            if called_off is not None:
                # The one under way was called off (everything was stopped
                # after it began) and gives up once it gets to look. This
                # sentence came after that: it does not go down with the
                # other, said to have been passed on. It waits for the
                # other to be out of the way and takes the commission up
                # by itself.
                await asyncio.wait([called_off])
                return await self._take_up_again(
                    commission_id,
                    text,
                    still_wanted=still_wanted,
                    same_round=same_round,
                    excerpt=excerpt,
                    from_copy=from_copy,
                    allow_queue=allow_queue,
                )
            # An earlier sentence is taking it up again or queueing it right
            # now: this one goes along with that rather than starting or
            # queueing a second time, which would then be refused.
            if text is not None:
                self._notes.setdefault(commission_id, []).append(text)
            return True
        if commission_id not in self._sessions and self._take_place(commission_id):
            # As in ``submit``: a task of its own that shutting down waits for,
            # so a caller cancelled meanwhile does not leave a half set-up
            # session behind a commission that says it is working.
            self._taking_up.add(commission_id)
            self._new_round_of(commission_id, same_round=same_round, excerpt=excerpt)
            if from_copy:
                self._notes.setdefault(commission_id, [])[0:0] = from_copy
            launch = self._spawn(self._launch(commission_id, prompt=text, still_wanted=still_wanted))
            self._note_under_way(commission_id, still_wanted, launch)

            def taken_up(_done: Any) -> None:
                self._taking_up.discard(commission_id)
                # A start that failed left the commission over while it was
                # still on its way here: its session is let go now.
                self._settle_hold_of(commission_id)

            launch.add_done_callback(taken_up)
            return await asyncio.shield(launch)
        if not allow_queue:
            return False
        # Its old session is still on its way out, or no place is free: it is
        # queued. That runs as a task shutting down waits for, so a shutdown
        # while the status is written still finds the commission afterwards.
        # Marked at once, before anything is awaited, so a sentence arriving
        # meanwhile joins this one (and a closing old session's ``_release``
        # keeps ``from_copy`` in ``_notes`` instead of discarding it).
        release_requeue = ActiveSetFence(self._requeueing).claim(commission_id)
        try:
            self._new_round_of(commission_id, same_round=same_round, excerpt=excerpt)
            if from_copy:
                self._notes.setdefault(commission_id, [])[0:0] = from_copy
            queueing = self._spawn(
                self._requeue(
                    commission_id,
                    text,
                    still_wanted=still_wanted,
                    release_requeue=release_requeue,
                )
            )
        except BaseException:
            release_requeue()
            raise
        queueing.add_done_callback(release_requeue)
        self._note_under_way(commission_id, still_wanted, queueing)
        return await asyncio.shield(queueing)

    def _new_round_of(
        self, commission_id: str, *, same_round: bool = False, excerpt: list[Any] | None = None
    ) -> None:
        """Note that a commission is taken up again: started now, or queued for a place.

        Its session has something new to be worked on in it (it may be
        summed up again once that is over, ``_new_work_in``). And
        whether more may be used was refused for the round that is over:
        that may still be on record, since this can come before the hold
        on its session is looked at, which is where it is forgotten.
        Kept, the new round would be told to hand over at once instead
        of the user being asked.

        Not so for more of the same round (``same_round``: the answer to
        a question the task agent asked, in a session that was closed
        meanwhile): the user answers that question, and is not asked
        about usage a second time; what the task agent had left to hand
        over stands as well.

        ``excerpt`` takes the place of what was kept for the commission
        before: this is where a round becomes this call's.
        """
        self._new_work_in(self._session_of.get(commission_id), self._idle_stops)
        if not same_round:
            self._refused_more.discard(commission_id)
            self._refused_work.discard(commission_id)
            self._winding_up.pop(commission_id, None)
            self._excerpts.pop(commission_id, None)
            if excerpt:
                self._excerpts[commission_id] = excerpt

    def _note_under_way(
        self, commission_id: str, still_wanted: Callable[[], bool] | None, task: asyncio.Future[Any]
    ) -> None:
        """Keep, for as long as it runs, the task that takes a commission up again for a sentence that may be called off."""
        if still_wanted is None:
            return
        entry = (still_wanted, task)
        self._under_way[commission_id] = entry

        def over(_done: Any) -> None:
            if self._under_way.get(commission_id) is entry:
                del self._under_way[commission_id]

        # Before whoever waits for the task goes on: callbacks run in the
        # order they were added.
        task.add_done_callback(over)

    def _called_off(self, commission_id: str) -> asyncio.Future[Any] | None:
        """Return the task that is taking a commission up again when what it does that for is no longer wanted.

        Everything was stopped after it began, say: it gives the commission
        up, or ends it, once it gets to look. What is said of the
        commission until then was said after the stop, and is not the
        stop's to end.
        """
        under_way = self._under_way.get(commission_id)
        if under_way is None or under_way[0]():
            return None
        return under_way[1]

    async def _requeue(
        self,
        commission_id: str,
        text: str | None,
        *,
        still_wanted: Callable[[], bool] | None = None,
        release_requeue: Callable[[], None] | None = None,
    ) -> bool:
        # Marked (by the caller) while the status is written: the old
        # session's end meanwhile then keeps the candidate plugins and notes
        # for the retry.
        self._requeueing.add(commission_id)
        try:
            moved = await self._ledger.transition(commission_id, "queued", reason="taken up again; waiting for a place")
        finally:
            if release_requeue is not None:
                release_requeue()
            else:
                self._requeueing.discard(commission_id)
        stopped = False
        if moved.applied and self._closed:
            # Shutting down emptied the queue while the status was written.
            await self._ledger.transition(commission_id, "failed", reason=_SHUT_DOWN_REASON)
        elif moved.applied and still_wanted is not None and not still_wanted():
            # Everything was stopped while the status was written: the stop
            # looked at a commission that was over, and from here on it
            # waits for a place with nothing to end it. It is stopped here,
            # as it would have been there. (Queued, a later stop finds it:
            # nothing more is asked when it gets its place.)
            await self._ledger.transition(commission_id, "cancelled", reason=_STOPPED_MEANWHILE_REASON)
            stopped = True
            # Over for good, as after any stop: nothing said is kept for it.
            self._carried.pop(commission_id, None)
            self._notes.pop(commission_id, None)
        if not moved.applied or self._closed or stopped:
            if commission_id not in self._sessions:
                self._candidates.pop(commission_id, None)
                self._notes.pop(commission_id, None)
                # Not queued after all (it was stopped meanwhile, say).
                self._settle_hold_of(commission_id)
            return False
        if text is not None:
            self._resume[commission_id] = text
        if still_wanted is not None and commission_id in self._pr_repair_starts:
            self._queued_wanted[commission_id] = still_wanted
        if commission_id not in self._queue:
            self._queue.append(commission_id)
        # A place may have come free while the status was written; the queue
        # was empty then, so nothing took it. Move it on now.
        if len(self._sessions) < self.limit:
            self._spawn(self._start_next())
        return True

    async def answer(
        self,
        commission_id: str,
        text: str,
        choice: str | None = None,
        *,
        question_id: str | None = None,
        selected: dict[str, list[str]] | None = None,
        replied_in_chat: bool = False,
        has_note: bool = False,
        user_text: str | None = None,
        split_reason: str = "",
        also_new: str = "",
    ) -> bool:
        """Give the user's answer to a commission that waits for it.

        ``selected`` is which options of the questions put with
        ``ask_user_question`` the user picked with a button
        (``build_answers``); nothing else that is asked reads it.

        ``question_id`` is which question the answer was read against
        (the ``id`` of what the commission asked, as the ledger had
        it then). Reading a sentence as an answer takes a while, and
        that question may be answered or gone by now, with another
        one waiting in its place: the answer is not that one's, and
        is turned away with nothing changed. Not said (None), the
        answer is for whichever question waits.
        """
        session = self._sessions.get(commission_id) or self._direct_questions.get(commission_id)
        if session is None:
            return await self._answer_closed(
                commission_id,
                text,
                question_id=question_id,
                selected=selected,
                replied_in_chat=replied_in_chat,
            )
        if session.unloaded_for_wait:
            # Unload handoff in flight: accept one matching answer and hand it
            # to cold resume once ``closed`` releases the slot.
            if commission_id in self._answering_closed:
                return False
            if question_id is not None and question_id != session.unloaded_question_id:
                return False
            if session.unloaded_answer is not None:
                return False
            session.unloaded_answer = (text, question_id, selected, replied_in_chat)
            return True
        if question_id is not None and question_id != session.question_id:
            return False
        if session.question is not None and not session.question.done():
            if session.at_answer is not None:
                # With nothing awaited between this and the answer being
                # in: whoever asked gets to go on only later.
                session.at_answer()
            answer_payload: dict[str, Any] = {
                "text": text,
                "choice": choice,
                "selected": selected,
                "replied_in_chat": replied_in_chat,
                "has_note": bool(has_note),
            }
            if user_text is not None:
                answer_payload["user_text"] = user_text
            if split_reason:
                answer_payload["split_reason"] = split_reason
            if also_new:
                answer_payload["also_new"] = also_new
            session.question.set_result(answer_payload)
            return True
        if session.awaiting_prompt and self._runtime_of(session) is not None:
            if not session.run_ended:
                # The run that asked is still winding down. The answer is kept
                # and handed over the moment it has ended. A question takes
                # one answer: a later one does not replace the kept one.
                if session.held_answer is not None or session.untaken_answer is not None:
                    return False
                session.held_answer = text
                return True
            return await self._deliver_answer(session, text)
        return False

    async def _answer_closed(
        self,
        commission_id: str,
        text: str,
        *,
        claimed: bool = False,
        release_claim: Callable[[], None] | None = None,
        question_id: str | None = None,
        selected: dict[str, list[str]] | None = None,
        replied_in_chat: bool = False,
    ) -> bool:
        """Answer a ``waiting`` report or unloaded ``questions`` prompt whose session closed meanwhile.

        A runtime with nothing to do exits after a while and closes its idle
        sessions, those waiting for an answer included (MULTI-09). The answer
        then takes the commission up again where its transcript ends. ``claimed``
        is True for an answer its session kept, claimed for it when the session
        closed.
        """
        if not claimed:
            if self._closed or commission_id in self._answering_closed:
                # Another answer is taking it up again: that one is its next work.
                return False
            release_claim = self._claim_answering_closed(commission_id)
        try:
            if self._closed:
                return False
            commission = await self._ledger.get(commission_id)
            if commission is None or commission.route != "task_agent" or commission.status != "waiting_user":
                return False
            question = commission.question() or {}
            qkind = question.get("kind")
            if qkind not in ("report", "questions"):
                return False
            if question_id is not None and question_id != question.get("id"):
                # Read against another question than the one it waits with now.
                return False
            resumed_text = text
            noted: dict[str, Any] = {}
            if qkind == "questions":
                from nekopower.runtime.tools.host_tools import render_answers

                qs = list(question.get("questions") or [])
                built = build_answers(qs, text, selected)
                if replied_in_chat:
                    built["replied_in_chat"] = True
                resumed_text = render_answers(built)
                # What the user said, for the journal (the text is what its runtime is given).
                noted["said"] = answered_words(built, text, selected)
            await self._ledger.append_event(commission_id, "answered", {"text": resumed_text, "resumed": True, **noted})
            return await self._take_up_again(commission_id, resumed_text, same_round=True)
        finally:
            if release_claim is not None:
                release_claim()
            elif not self._answering_closed_refs.get(commission_id):
                self._answering_closed.discard(commission_id)

    async def redirect(
        self,
        commission_id: str,
        text: str,
        *,
        spare_background_jobs: bool = True,
    ) -> bool:
        """Soft-interrupt a working task agent and redirect it in the same hot session (LOOP-16)."""
        if self._closed or not text.strip():
            return False
        session = self._sessions.get(commission_id)
        if session is None or session.closing or not self._runtimes.live_capabilities(session.runtime_name).redirect:
            return False
        runtime = self._runtime_of(session)
        if runtime is None:
            return False
        commission = await self._ledger.get(commission_id)
        if commission is None or commission.status != "working":
            return False
        if self._closed or self._sessions.get(commission_id) is not session or session.closing:
            return False
        # Before it is put on record: a refusal names the text by this (``error``), and another may be
        # on its way by then. (One that is not sent after all leaves its number unused.)
        session.serial += 1
        serial = session.serial
        try:
            await self._ledger.append_event(
                commission_id,
                "redirected",
                {"text": text, "spare_background_jobs": spare_background_jobs, "serial": serial},
            )
        except Exception:  # noqa: BLE001 - best-effort redirect audit failure aborts redirect
            logger.warning("recording soft redirect for commission %s failed", commission_id, exc_info=True)
            return False
        if self._closed or self._sessions.get(commission_id) is not session or session.closing:
            return False
        session.sent += 1
        number = session.sent
        session.numbered[serial] = number
        session.to_tell[number] = (serial, _Redirect(text))
        session.idle = False
        try:
            await runtime.redirect(
                session.session_id,
                text,
                human=True,
                serial=serial,
                spare_background_jobs=spare_background_jobs,
            )
            return True
        except asyncio.CancelledError:
            _not_sent(session, serial)
            raise
        except Exception:  # noqa: BLE001 - withdraw unsent input so earlier run ends are not stalled
            _not_sent(session, serial)
            logger.warning("soft redirect for commission %s failed", commission_id, exc_info=True)
            return False

    async def ask_ephemeral(
        self,
        commission_id: str,
        question: str,
        *,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        """Run a zero-tool, non-persisted one-shot side-question on an active session (LOOP-19/20)."""
        if self._closed:
            from nekopower.host.service import HostShuttingDown

            raise HostShuttingDown("the host is shutting down")
        if not question.strip():
            raise ValueError("question must be a non-empty string")
        session = self._sessions.get(commission_id)
        if session is None or session.closing:
            raise LookupError("commission has no active session")
        if not self._runtimes.live_capabilities(session.runtime_name).ephemeral_ask:
            raise RuntimeError("the runtime this session is in answers no side question")
        runtime = self._runtime_of(session)
        if runtime is None:
            raise LookupError("commission runtime is unavailable")
        if session.wind_up_left is not None or session.wound_up:
            raise RuntimeError("commission token budget exhausted")
        limit = await self._usage_limit()
        if limit > 0:
            async with self._usage_read():
                standing = await self._ledger.usage_standing(commission_id)
                owed = await self._owed_tokens(standing.root) if standing is not None else 0
            if standing is not None:
                cap = standing.allowed if standing.allowed is not None else limit
                if standing.used + owed >= cap:
                    raise RuntimeError("commission token budget exhausted")
        if self._closed:
            from nekopower.host.service import HostShuttingDown

            raise HostShuttingDown("the host is shutting down")
        if self._sessions.get(commission_id) is not session or session.closing:
            raise LookupError("commission has no active session")
        prepaid_ephemeral = False
        if session.free and self._meter is not None:
            if (
                getattr(self, "_token_meter", None) is not None
                or getattr(self, "_quota_check", None) is not None
                or bool(getattr(self, "_quota_out", False))
            ):
                await self._caught_up()
                if self._closed:
                    from nekopower.host.service import HostShuttingDown

                    raise HostShuttingDown("the host is shutting down")
                if self._sessions.get(commission_id) is not session or session.closing:
                    raise LookupError("commission has no active session")
            if self._quota_out:
                now = self._ledger._clock()
                asked_again_at = float(getattr(self, "_quota_asked_again_at", 0.0))
                if now < asked_again_at:
                    raise RuntimeError("daily free quota exhausted")
                if getattr(self, "_quota_check", None) is not None:
                    if await self._check_shared_free_quota_blocked(commission_id):
                        raise RuntimeError("daily free quota exhausted")
                    if self._closed:
                        from nekopower.host.service import HostShuttingDown

                        raise HostShuttingDown("the host is shutting down")
                    if self._sessions.get(commission_id) is not session or session.closing:
                        raise LookupError("commission has no active session")
            req_checked_at = self._ledger._clock()
            deny_epoch = int(getattr(self, "_quota_deny_epoch", 0))
            metered_ok = False
            try:
                allowed = bool(await self._meter(commission_id))
                metered_ok = True
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a meter that cannot count does not block
                logger.warning("counting an ephemeral side-question request failed", exc_info=True)
                allowed = True
            if metered_ok:
                if allowed:
                    if int(getattr(self, "_quota_deny_epoch", 0)) == deny_epoch:
                        self._note_quota(True)
                    prepaid_ephemeral = True
                else:
                    self._note_quota(False, asked_again=bool(self._quota_out), now=req_checked_at)
                    raise RuntimeError("daily free quota exhausted")
        if self._closed:
            from nekopower.host.service import HostShuttingDown

            raise HostShuttingDown("the host is shutting down")
        if self._sessions.get(commission_id) is not session or session.closing:
            raise LookupError("commission has no active session")
        ask_id = uuid.uuid4().hex
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._ephemeral_waiters[ask_id] = fut
        if prepaid_ephemeral:
            self._prepaid_ephemeral_asks.add(ask_id)
        try:
            await runtime.ask_ephemeral(session.session_id, ask_id, question)
            event = await asyncio.wait_for(fut, timeout=max(0.5, float(timeout)))
            answer_text = str(event.get("answer") or event.get("text") or "")
            return {
                "ask_id": ask_id,
                "answer": answer_text,
                "text": answer_text,
                "needs_disk": bool(event.get("needs_disk")),
                "cancelled": bool(event.get("cancelled")),
                "error": event.get("error"),
            }
        except asyncio.TimeoutError:
            self._ephemeral_waiters.pop(ask_id, None)
            try:
                await runtime.cancel_ephemeral(session.session_id, ask_id)
            except Exception:  # noqa: BLE001 - best-effort cancel
                pass
            return {
                "ask_id": ask_id,
                "answer": "",
                "text": "",
                "needs_disk": False,
                "cancelled": True,
                "error": "ephemeral side-question timed out",
            }
        except asyncio.CancelledError:
            self._ephemeral_waiters.pop(ask_id, None)
            try:
                await runtime.cancel_ephemeral(session.session_id, ask_id)
            except Exception:  # noqa: BLE001 - best-effort cancel
                pass
            raise
        finally:
            self._prepaid_ephemeral_asks.discard(ask_id)
            self._ephemeral_waiters.pop(ask_id, None)

    async def side_ask(
        self,
        session_id: str,
        question: str,
        *,
        allow_tools: bool = False,
        timeout: float = 45.0,
        max_turns: int = 4,
        model_override: Any = None,
    ) -> dict[str, Any]:
        """Answer a read-only side question against any session without mutating parent state.

        When the session is actively running in the built-in runtime and
        ``allow_tools`` is False, delegates to the fast zero-tool ``ask_ephemeral``
        path (reusing the live prompt cache). When the session is idle/asleep/
        archived or ``allow_tools`` is True, forks the parent's transcript into a
        temporary directory, opens an isolated strictly read-only session framed
        with ``SIDE_CONVERSATION_BOUNDARY``, runs up to ``max_turns``, and removes
        all temporary files on exit.
        """
        import shutil
        from pathlib import Path

        from config.prompts import prompts_nekopower as texts
        from nekopower.runtime.fork import ForkError, fork_record
        from nekopower.runtime.host import HostCallbacks
        from nekopower.runtime.protocol import RuntimeLimits, TaskAgentSpec
        from nekopower.runtime.session import TaskAgentSession
        from nekopower.runtime.tools import STREAM_PRE_DISPATCH_TOOLS, tool_schemas
        from .types import _in_builtin

        if self._closed:
            from nekopower.host.service import HostShuttingDown

            raise HostShuttingDown("the host is shutting down")
        cleaned = str(question or "").strip()
        if not cleaned:
            raise ValueError("question must be a non-empty string")

        # Fast path: live built-in session with zero-tool side-question.
        if not allow_tools and model_override is None:
            holder = self._held_by.get(session_id)
            live = self._sessions.get(holder) if holder is not None else None
            if (
                holder is not None
                and live is not None
                and not live.closing
                and self._runtimes.live_capabilities(live.runtime_name).ephemeral_ask
            ):
                ephemeral = await self.ask_ephemeral(holder, cleaned, timeout=timeout)
                return {
                    **ephemeral,
                    "session_id": session_id,
                    "mode": "ephemeral",
                    "read_only": True,
                    "allow_tools": False,
                }

        kept = await self._ledger.get_session(session_id)
        if kept is None:
            raise LookupError(f"session not found: {session_id}")
        # Match regular forks even if a previous built-in transcript remains.
        unsupported = "read-only side-ask fork is only supported in the built-in runtime"
        if self._runtimes.capabilities(kept.runtime).owns_transcript:
            raise RuntimeError(unsupported)
        source_dir = await asyncio.to_thread(self._session_dir_of, kept)
        has_record = await asyncio.to_thread(_in_builtin, source_dir)
        if not has_record:
            if await asyncio.to_thread(self.external_transcript_reason, kept, source_dir):
                raise RuntimeError(unsupported)
            raise LookupError(f"session has no readable transcript: {session_id}")

        choice = await self.session_model(kept, record=False)
        if choice.config is None:
            if model_override is None:
                raise RuntimeError("no model configured for side-ask")
            model_cfg = await self._model_of({"model": "side-ask-override"}, resolve_fallback=False)
        else:
            cfg = {
                **choice.config,
                "max_output_tokens": min(int(choice.config.get("max_output_tokens") or 2_048), 2_048),
                "request_timeout_seconds": max(5.0, float(timeout)),
                "max_retries": 0,
            }
            model_cfg = await self._model_of(cfg, resolve_fallback=False)

        # Resolve any active / under-way commission tied to this session so token
        # budget checks and UsageEvent ledger accounting share the same budget and
        # quota enforcement as ``ask_ephemeral`` and normal commission turns.
        commission_id = self._held_by.get(session_id)
        if commission_id is None:
            hand = await self._ledger.usage_in_hand(session_id)
            if hand is not None and hand[1] is not None:
                commission_id = hand[1].id
        uses_free = bool(getattr(choice, "free", False))
        usage_key = commission_id or f"side_ask:{session_id}"
        usage_tasks: list[asyncio.Task[Any]] = []
        budget_stop_reason: str | None = None
        prepaid_requests = 0

        async def _flush_usage_tasks() -> None:
            while usage_tasks:
                batch = list(usage_tasks)
                usage_tasks.clear()
                results = await asyncio.gather(*batch, return_exceptions=True)
                for res in results:
                    if isinstance(res, BaseException) and not isinstance(res, asyncio.CancelledError):
                        logger.warning("recording side-ask usage failed: %s", res)
            await self._caught_up()

        async def _check_and_charge_request(*, charge: bool = True) -> str | None:
            if self._closed:
                from nekopower.host.service import HostShuttingDown

                raise HostShuttingDown("the host is shutting down")
            await _flush_usage_tasks()
            if self._closed:
                from nekopower.host.service import HostShuttingDown

                raise HostShuttingDown("the host is shutting down")
            if commission_id is not None:
                active_sess = self._sessions.get(commission_id)
                if active_sess is not None and (active_sess.wind_up_left is not None or active_sess.wound_up):
                    return "commission token budget exhausted"
                limit = await self._usage_limit()
                if limit > 0:
                    async with self._usage_read():
                        standing = await self._ledger.usage_standing(commission_id)
                        owed = await self._owed_tokens(standing.root) if standing is not None else 0
                    if standing is not None:
                        cap = standing.allowed if standing.allowed is not None else limit
                        if standing.used + owed >= cap:
                            return "commission token budget exhausted"
            if uses_free:
                if self._quota_out:
                    now = self._ledger._clock()
                    asked_again_at = float(getattr(self, "_quota_asked_again_at", 0.0))
                    if now < asked_again_at:
                        return "daily free quota exhausted"
                if getattr(self, "_quota_check", None) is not None:
                    if await self._check_shared_free_quota_blocked(usage_key):
                        return "daily free quota exhausted"
                if charge and self._meter is not None:
                    req_checked_at = self._ledger._clock()
                    deny_epoch = int(getattr(self, "_quota_deny_epoch", 0))
                    metered_ok = False
                    try:
                        allowed = bool(await self._meter(usage_key))
                        metered_ok = True
                    except asyncio.CancelledError:
                        raise
                    except Exception:  # noqa: BLE001 - a meter that cannot count does not block
                        logger.warning("counting a side-ask request failed", exc_info=True)
                        allowed = True
                    if metered_ok:
                        if allowed:
                            if int(getattr(self, "_quota_deny_epoch", 0)) == deny_epoch:
                                self._note_quota(True)
                        else:
                            self._note_quota(False, asked_again=bool(self._quota_out), now=req_checked_at)
                            return "daily free quota exhausted"
            return None

        # Pre-flight read-only budget/quota check before allocating tempdir or copying records.
        # Actual free-request metering happens only after the forked session opens cleanly.
        denied_reason = await _check_and_charge_request(charge=False)
        if denied_reason is not None:
            raise RuntimeError(denied_reason)

        async def _side_ask_budget(_fork_sid: str, payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal prepaid_requests, budget_stop_reason
            del _fork_sid, payload
            if self._closed:
                return {"stop": True}
            if prepaid_requests > 0:
                prepaid_requests -= 1
                return {}
            reason = await _check_and_charge_request()
            if reason is not None:
                budget_stop_reason = reason
                return {"stop": True}
            return {}

        async def _account_usage(usage_ev: dict[str, Any]) -> None:
            await self._note_usage(session_id, commission_id, usage_ev)
            if uses_free:
                clock = getattr(self._ledger, "_clock", None)
                checked_at: float | None = clock() if callable(clock) else None
                if not await self._record_free_tokens(True, usage_key, usage_ev):
                    if checked_at is not None:
                        self._note_quota(False, now=checked_at)
                    else:
                        self._note_quota(False)
            self._note_request_of_session(session_id, {**usage_ev, "ephemeral": True})

        ask_id = uuid.uuid4().hex
        side_ask_root = await asyncio.to_thread(self._paths.side_ask_temp_dir)
        temp_dir = side_ask_root / f"neko-sideask-{ask_id}"
        norm_temp_dir = os.path.normcase(os.path.normpath(str(temp_dir)))
        # Register before creating on disk so concurrent orphan reconciliation never
        # mistakes this live side-ask directory for a crash leftover.
        self._side_ask_dirs.add(norm_temp_dir)
        session_obj: TaskAgentSession | None = None
        make_dir_task: asyncio.Future[Any] | None = None
        fork_task: asyncio.Future[Any] | None = None
        try:
            def _make_side_ask_dir() -> None:
                side_ask_root.mkdir(parents=True, exist_ok=True)
                temp_dir.mkdir(parents=True, exist_ok=False)

            make_dir_task = asyncio.ensure_future(asyncio.to_thread(_make_side_ask_dir))
            make_dir_task.add_done_callback(lambda done: done.cancelled() or done.exception())
            await asyncio.shield(make_dir_task)
            fork_task = asyncio.ensure_future(asyncio.to_thread(fork_record, source_dir, temp_dir))
            fork_task.add_done_callback(lambda done: done.cancelled() or done.exception())
            try:
                await asyncio.shield(fork_task)
            except ForkError as exc:
                raise LookupError(str(exc)) from exc

            all_known = set(tool_schemas()) | {
                "more_tools",
                "subagent",
                "report",
                "ask_user",
                "note_lesson",
                "read_session",
                "message_session",
                "schedule",
            }
            if allow_tools:
                disabled = sorted(all_known - set(STREAM_PRE_DISPATCH_TOOLS))
                turn_limit = min(max(1, int(max_turns)), 6)
                head_tag = "side_ask_readonly"
            else:
                disabled = sorted(all_known)
                turn_limit = 1
                head_tag = "side_ask_notools"

            resolved_workdir = Path(self._workdir_of(kept, source_dir))
            if not kept.workdir and not resolved_workdir.is_dir():
                resolved_workdir = source_dir

            space_root: str | None = None
            if self._space is not None:
                try:
                    space_root = str(self._paths.space().root)
                except Exception:  # noqa: BLE001 - optional hint must not block side-ask
                    space_root = None

            spec = TaskAgentSpec(
                session_id=f"sideask-{ask_id[:12]}",
                workdir=str(resolved_workdir),
                session_dir=str(temp_dir),
                model=model_cfg,
                head_of=head_tag,
                top_level=False,
                limits=RuntimeLimits(max_turns=turn_limit),
                disabled_tools=disabled,
                space_root=space_root,
            )

            chunks: list[str] = []
            loop = asyncio.get_running_loop()
            done: asyncio.Future[dict[str, Any]] = loop.create_future()

            def _ev_get(event: Any, field: str, default: Any = None) -> Any:
                return event.get(field, default) if isinstance(event, dict) else getattr(event, field, default)

            override_model = ""
            if model_override is not None:
                for attr in ("model", "model_name"):
                    cand = getattr(model_override, attr, None)
                    if isinstance(cand, str) and cand.strip():
                        override_model = cand.strip()
                        break
                if not override_model:
                    cand_cfg = getattr(model_override, "config", None)
                    cand_name = getattr(cand_cfg, "model", None) if cand_cfg is not None else None
                    if isinstance(cand_name, str) and cand_name.strip():
                        override_model = cand_name.strip()
            side_ask_primary_model = override_model or str(getattr(model_cfg, "model", "") or "task_agent")
            fb_cfg = getattr(model_cfg, "fallback_model", None)
            side_ask_fallback_model = str(getattr(fb_cfg, "model", "") or "")

            def _emit(event: Any) -> None:
                kind = _ev_get(event, "type")
                if kind == "text":
                    delta = _ev_get(event, "delta", "")
                    if delta:
                        chunks.append(str(delta))
                elif kind == "usage":
                    # Omit context_tokens (0) so the ephemeral fork never overwrites
                    # the parent session's recorded context length while still billing
                    # all tokens/requests to the ledger and free quota.
                    is_summary = bool(_ev_get(event, "summary", False))
                    is_fallback = bool(_ev_get(event, "fallback", False))
                    usage_ev = {
                        "type": "usage",
                        "input": _ev_get(event, "input", 0) or 0,
                        "output": _ev_get(event, "output", 0) or 0,
                        "cache_read": _ev_get(event, "cache_read", 0) or 0,
                        "cache_write": _ev_get(event, "cache_write", 0) or 0,
                        "context_tokens": 0,
                        "summary": is_summary,
                        "fallback": is_fallback,
                        # Only shown (``host/usage_board.py``).
                        "duration_ms": _ev_get(event, "duration_ms", None),
                        "first_output_ms": _ev_get(event, "first_output_ms", None),
                        "model": _ev_get(event, "model", None),
                    }
                    tracker_model = (
                        side_ask_fallback_model if is_fallback and side_ask_fallback_model else side_ask_primary_model
                    )
                    tracker_call_type = "task_agent_compact" if is_summary else "task_agent_side_ask"
                    self._record_token_tracker_usage(
                        usage_ev,
                        model=tracker_model,
                        call_type=tracker_call_type,
                    )
                    usage_tasks.append(loop.create_task(_account_usage(usage_ev)))
                elif kind == "model_fallback":
                    from_model = str(_ev_get(event, "from_model", "") or "") or side_ask_primary_model
                    fb_call_type = "task_agent_compact" if bool(_ev_get(event, "summary", False)) else "task_agent_side_ask"
                    self._record_token_tracker_error(model=from_model, call_type=fb_call_type)
                elif kind == "model_error":
                    err_model = str(_ev_get(event, "model", "") or "") or side_ask_primary_model
                    err_call_type = "task_agent_compact" if bool(_ev_get(event, "summary", False)) else "task_agent_side_ask"
                    self._record_token_tracker_error(model=err_model, call_type=err_call_type)
                elif kind == "ended":
                    if bool(_ev_get(event, "model_error", False)):
                        failed_model = str(_ev_get(event, "error_model", "") or "") or side_ask_primary_model
                        self._record_token_tracker_error(model=failed_model, call_type="task_agent_side_ask")
                    if not done.done():
                        done.set_result(
                            {
                                "reason": _ev_get(event, "reason", "completed"),
                                "text": _ev_get(event, "text", ""),
                                "error": _ev_get(event, "error"),
                            }
                        )

            session_obj = await TaskAgentSession.open(
                spec,
                HostCallbacks(budget=_side_ask_budget),
                _emit,
                model=model_override,
            )
            # Charge the first turn only once the temp fork & session are ready to prompt.
            denied_reason = await _check_and_charge_request(charge=True)
            if denied_reason is not None:
                raise RuntimeError(denied_reason)
            prepaid_requests = 1
            framed = (
                f"{texts.SIDE_CONVERSATION_BOUNDARY}\n\n"
                f"User side question:\n{cleaned}"
            )
            session_obj.prompt(framed, human=True)
            try:
                outcome = await asyncio.wait_for(done, timeout=max(0.5, float(timeout)))
            except asyncio.TimeoutError:
                session_obj.abort()
                return {
                    "ask_id": ask_id,
                    "session_id": session_id,
                    "answer": "",
                    "text": "",
                    "mode": "readonly_fork",
                    "read_only": True,
                    "allow_tools": bool(allow_tools),
                    "cancelled": True,
                    "error": "side-ask timed out",
                }

            answer_text = (str(outcome.get("text") or "") or "".join(chunks)).strip()
            reason = str(outcome.get("reason") or "completed")
            error_msg = outcome.get("error") or budget_stop_reason
            return {
                "ask_id": ask_id,
                "session_id": session_id,
                "answer": answer_text,
                "text": answer_text,
                "mode": "readonly_fork",
                "read_only": True,
                "allow_tools": bool(allow_tools),
                "cancelled": reason == "aborted",
                "error": error_msg,
            }
        finally:
            try:
                if session_obj is not None:
                    try:
                        await session_obj.close()
                    except Exception:  # noqa: BLE001 - best-effort cleanup of temp side-ask session
                        pass
                try:
                    await _flush_usage_tasks()
                except Exception:  # noqa: BLE001 - best-effort flush of fork usage accounting
                    logger.warning("flushing side-ask usage tasks failed", exc_info=True)
            finally:
                async def _cleanup_side_ask_dir() -> None:
                    try:
                        # Wait for any in-flight dir creation or fork copy worker thread to
                        # settle before deleting ``temp_dir`` so cancellation mid-setup cannot
                        # race ``rmtree`` ahead of directory creation or open file handles.
                        for pending_io in (make_dir_task, fork_task):
                            if pending_io is not None and not pending_io.done():
                                try:
                                    await pending_io
                                except Exception:  # noqa: BLE001 - best-effort wait before rmtree
                                    pass
                                except asyncio.CancelledError:
                                    if not pending_io.cancelled():
                                        raise
                        await asyncio.to_thread(shutil.rmtree, temp_dir, True)
                    finally:
                        self._side_ask_dirs.discard(norm_temp_dir)

                rm_task = asyncio.ensure_future(_cleanup_side_ask_dir())
                rm_task.add_done_callback(lambda done: done.cancelled() or done.exception())
                await asyncio.shield(rm_task)

    async def context_breakdown(self, session_id: str) -> dict[str, Any] | None:
        """Return a 6-part token diagnostic breakdown for ``session_id`` (LOOP-26)."""
        from config.nekopower_settings import TASK_AGENT_CONTEXT_WINDOW
        from nekopower.runtime.context import (
            ContextPolicy,
            compact_ratio,
            estimate_tokens,
            output_allowance,
        )
        from nekopower.runtime.loop.session import JsonlSessionStorage, SessionState
        from nekopower.runtime.protocol import ModelConfig
        from nekopower.runtime.snapshot import read_snapshot
        from utils.tokenize import count_tokens

        # Fast path: a session open in a runtime of this process has exact live measurements.
        live = self._runtimes.live_view(session_id)
        if live is not None:
            return await live.context_breakdown()

        record = await self._ledger.get_session(session_id)
        if record is None:
            return None
        resolved_window = int(TASK_AGENT_CONTEXT_WINDOW)
        resolved_compact_at: int | None = None
        resolved_max_output = int(ModelConfig.model_fields["max_output_tokens"].default)
        estimated = True
        try:
            choice = await self.session_model(record, record=False)
            cfg = choice.config if choice is not None else None
            if isinstance(cfg, dict) and cfg.get("model"):
                resolved_window = int(cfg.get("context_window") or await self._context_window(cfg))
                raw_compact_at = cfg.get("compact_at")
                if isinstance(raw_compact_at, int) and not isinstance(raw_compact_at, bool) and raw_compact_at > 0:
                    resolved_compact_at = raw_compact_at
                else:
                    resolved_compact_at = await self._compact_at(cfg)
                if cfg.get("max_output_tokens"):
                    resolved_max_output = int(cfg["max_output_tokens"])
        except Exception:  # noqa: BLE001 - fall back to configured default window
            logger.debug("resolving context window for diagnostic breakdown failed", exc_info=True)
        session_dir = await asyncio.to_thread(self._session_dir_of, record)

        def _compute() -> dict[str, Any]:
            snapshot = read_snapshot(session_dir)
            system_tokens = count_tokens(snapshot.system) if snapshot is not None else 0
            tools_tokens = (
                count_tokens(
                    json.dumps(
                        [[t.name, t.description, dict(t.parameters)] for t in snapshot.tools],
                        ensure_ascii=False,
                    )
                )
                if snapshot is not None
                else 0
            )
            from nekopower.runtime.loop.session.jsonl import entries_from_json_lines
            from nekopower.runtime.transcript_io import read_transcript_bytes, resolve_transcript_path

            transcript_path = resolve_transcript_path(session_dir)
            messages_tokens = 0
            parse_fallback = False
            if transcript_path is not None and transcript_path.is_file():
                try:
                    raw_bytes = read_transcript_bytes(transcript_path)
                    lines = raw_bytes.decode("utf-8").splitlines()
                    entries = entries_from_json_lines(lines)
                    state = SessionState.from_entries(entries) if entries else None
                    if state is not None:
                        messages_tokens = sum(estimate_tokens(msg) for msg in state.messages)
                except Exception:  # noqa: BLE001 - best-effort diagnostic without double-counting prefix
                    parse_fallback = True
                    recorded_total = max(0, int(getattr(record, "context_tokens", 0) or 0))
                    messages_tokens = max(0, recorded_total - (system_tokens + tools_tokens))
            window = max(4_000, resolved_window)
            policy = ContextPolicy(
                window=window,
                max_output=output_allowance(window, resolved_max_output),
                threshold_ratio=compact_ratio(window, resolved_compact_at),
            )
            used = system_tokens + tools_tokens + messages_tokens
            free_before_compact = max(0, policy.threshold - used)
            free_hard = max(0, policy.window - used)
            compact_buffer = min(max(0, policy.window - policy.threshold), free_hard)
            return {
                "system": system_tokens,
                "tools": tools_tokens,
                "space_brief": 0,
                "messages": messages_tokens,
                "compact_buffer": compact_buffer,
                "free": free_before_compact,
                "free_hard": free_hard,
                "total_used": used,
                "compaction_window": policy.threshold,
                "hard_limit": policy.window,
                "estimated": estimated or parse_fallback,
            }

        return await asyncio.to_thread(_compute)

    async def _deliver_answer(self, session: _Session, text: str) -> bool:
        """Give an idle session the answer to its ``waiting`` report as its next work."""
        commission_id = session.commission_id
        if session.untaken_answer is not None:
            # Another answer is on its way to it: that one is its next work.
            return False
        # Marked before anything is awaited: a session that closes meanwhile
        # leaves the answer to its end, which takes the commission up again.
        session.untaken_answer = text
        moved = await self._ledger.transition(commission_id, "working", reason="the user answered")
        if not moved.applied:
            if session.untaken_answer == text:
                session.untaken_answer = None
            return False
        session.awaiting_prompt = False
        session.held_answer = None
        await self._ledger.append_event(commission_id, "answered", {"text": text})
        if self._sessions.get(commission_id) is not session or session.untaken_answer != text:
            # Closed while the status was written: its end has the answer.
            return True
        runtime = self._runtime_of(session)
        try:
            await self._send_text(runtime, session, "prompt", text)
        except BaseException:
            session.untaken_answer = None
            raise
        if not await self._drain_steered_notes(commission_id, session):
            self._spawn(self._retry_steered_notes(commission_id, session))
        return True

    async def _drain_steered_notes(self, commission_id: str, session: _Session) -> bool:
        """Steer queued notes onto ``session`` without re-queuing earlier delivered notes.

        Returns True when all queued notes were delivered or handed off to
        ``_wake_working``. On transient transport error, preserves the failed
        note and unattempted suffix in ``self._notes`` with ``session.keep_notes = True``
        and returns False so the caller can retry or hand off on session close.
        """
        runtime = self._runtime_of(session)
        if runtime is None:
            return not self._notes.get(commission_id)
        notes = self._notes.pop(commission_id, [])
        for idx, note in enumerate(notes):
            note_human = not isinstance(note, (_Handed, _Unsaid, _Found, _NonHumanNote, self._TaintedNote))
            try:
                sent = await self._send_text(runtime, session, "steer", note, human=note_human, keep=True)
            except asyncio.CancelledError:
                self._notes[commission_id] = [*notes[idx:], *self._notes.get(commission_id, [])]
                session.keep_notes = True
                raise
            except Exception:  # noqa: BLE001 - preserve unsent suffix and keep_notes for retry/handoff
                self._notes[commission_id] = [*notes[idx:], *self._notes.get(commission_id, [])]
                session.keep_notes = True
                logger.warning("steering queued note for commission %s failed; preserving suffix", commission_id, exc_info=True)
                return False
            if not sent:
                if notes[idx + 1 :]:
                    self._notes[commission_id] = [*notes[idx + 1 :], *self._notes.get(commission_id, [])]
                    session.keep_notes = True
                elif not session.unloaded_for_wait:
                    session.keep_notes = False
                await self._wake_working(
                    commission_id,
                    note,
                    reason="its idle session was closed; a queued note takes it up again",
                    human=note_human,
                )
                return True
        if not self._notes.get(commission_id) and not session.unloaded_for_wait:
            session.keep_notes = False
        return True

    async def _handoff_preserved_notes(self, commission_id: str) -> None:
        """Hand off notes preserved across a session close/failure without silent drop."""
        if self._closed:
            return
        session = self._sessions.get(commission_id)
        starting = commission_id in self._taking_up and (session is None or not session.ready and not session.closing)
        if commission_id in self._queue or commission_id in self._requeueing or starting:
            # On its way back: they go along with its work, in the order they were said.
            return
        notes = self._notes.get(commission_id)
        if not notes:
            return
        first = notes.pop(0)
        if not notes:
            self._notes.pop(commission_id, None)
        note_human = not isinstance(first, (_Handed, _Unsaid, _Found, _NonHumanNote, self._TaintedNote))
        try:
            woken = await self._wake_working(
                commission_id,
                first,
                reason="delivering queued note preserved after answer",
                human=note_human,
            )
            if not woken:
                told = await self.tell(commission_id, first, human=note_human)
                if not told:
                    logger.error(
                        "could not hand off preserved note for commission %s after retries exhausted",
                        commission_id,
                    )
        except asyncio.CancelledError:
            self._notes[commission_id] = [first, *self._notes.get(commission_id, [])]
            raise
        except Exception:  # noqa: BLE001 - preserve note and log explicit delivery failure
            self._notes[commission_id] = [first, *self._notes.get(commission_id, [])]
            logger.error("handing off preserved note for commission %s failed", commission_id, exc_info=True)

    async def _retry_steered_notes(self, commission_id: str, session: _Session) -> None:
        """Retry steering queued notes whose delivery failed after an answer prompt succeeded."""
        from config.nekopower_settings import REST_LOOK_RETRY_DELAYS

        for delay in REST_LOOK_RETRY_DELAYS:
            await asyncio.sleep(delay)
            if self._closed or not self._notes.get(commission_id):
                if not session.unloaded_for_wait:
                    session.keep_notes = False
                return
            if self._sessions.get(commission_id) is not session or session.closing:
                if self._sessions.get(commission_id) is None:
                    await self._handoff_preserved_notes(commission_id)
                return
            if await self._drain_steered_notes(commission_id, session):
                return
        if self._closed or not self._notes.get(commission_id):
            return
        if self._sessions.get(commission_id) is session and not session.closing:
            try:
                await self._close_session(session)
                return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - release broken handle and hand off explicitly
                logger.warning("closing session %s after note retry exhaustion failed", commission_id, exc_info=True)
                await self._release(commission_id)
        if self._sessions.get(commission_id) is None:
            await self._handoff_preserved_notes(commission_id)

    async def _answer_untaken(
        self,
        commission_id: str,
        text: str,
        *,
        release_claim: Callable[[], None] | None = None,
    ) -> None:
        """Take a commission up again with an answer its session closed before taking.

        The answer moved it to ``working``; it goes back to waiting for that
        answer, which then takes it up again as an answer to a closed session does.
        The commission was claimed for this answer when its session closed.
        """
        try:
            moved = await self._ledger.transition(
                commission_id,
                "waiting_user",
                reason="its session closed before it took the answer",
                # (From where the answer moved it to: a queued one is asked about by ``_ask_beside`` alone.)
                only_from=("working",),
            )
            if (
                moved.applied
                and not await self._take_up_again(commission_id, text, same_round=True)
                and self._closed
            ):
                # Shutting down began while the status was written: nothing will
                # take the answer up, and neither the queue nor the sessions hold
                # it for shutting down to end. It ends here, as they do.
                await self._ledger.transition(commission_id, "failed", reason=_SHUT_DOWN_REASON)
        finally:
            if release_claim is not None:
                release_claim()
            elif not self._answering_closed_refs.get(commission_id):
                self._answering_closed.discard(commission_id)
