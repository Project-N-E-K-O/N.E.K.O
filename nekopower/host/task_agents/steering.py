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


"""Live commission steering: interrupt, abort, tell, answer, redirect, side-ask, and what waits to be said.

Method-only mixin: every instance attribute is initialized in
``TaskAgentManager.__init__`` (``nekopower.host.task_agents.manager``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import uuid
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from nekopower.host.ledger import (
    ENDED_STATUSES,
    QUESTIONS_ANSWERED_IN_WORDS,
    TO_TELL_BY_THE_USER,
    Commission,
    ToTell,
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
    answered_words,
    build_answers,
)
from .untold import HEARD_BEFORE_THE_ANSWER, Given, Word, turned_away, withdrawn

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
        # (What was said to it and it did not take went with its stop: ``_on_commission_change``.)
        self._again.discard(commission_id)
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
        # Closing stops the run, kills its background jobs and frees the place.
        await self._close_session(session)

    async def take_back(self, commission_id: str, seq: int) -> bool:
        """Take back what the user said (the row ``seq``) to a commission. Returns whether it was: its task agent never hears it then.

        While the commission waits for its turn, where it is still among
        what goes along with the work once that is given (``tell``); and
        where it is all that the commission is taken up again for, that
        stands as it did before. While its session is being set up, where it
        was said since that began: what waited then is that start's to say.
        While its task agent is at work, where that has not come to it
        yet, which its runtime knows (``_withdraw``). And while the user is
        asked something, for whose answer it waits with the host, whether or
        not the session is still open.

        Never what is not among the ``unheard`` of the ledger. Where it is,
        and is not taken back, it is heard.
        """
        key = (commission_id, seq)
        taking = self._takes_back.get(key)
        if taking is None:
            taking = self._takes_back[key] = self._spawn(self._take_back_unheard(commission_id, seq))
            taking.add_done_callback(lambda _done: self._takes_back.pop(key, None))
        # Whoever asks may leave; the ledger writes it all the same, and what is on record then is what counts.
        return await asyncio.shield(taking)

    async def _take_back_unheard(self, commission_id: str, seq: int) -> bool:
        # What its task agent was handed is on record before it is looked at what that did not hear yet.
        if not await self._write_rows_owed(handed_to=commission_id) or seq not in await self._ledger.unheard(commission_id):
            return False
        stands = await self._ledger.get(commission_id)
        word = next((word for word in self._untold.of(commission_id) if word.kind == "said" and word.event_seq == seq), None)
        session = self._sessions.get(commission_id)
        # From here to where it is taken out nothing is awaited: a start takes all of them in one go.
        if word is None:
            return False
        if session is None:
            if commission_id not in self._queue and (
                stands is None or stands.status != "waiting_user" or self._comes_along(commission_id)
            ):
                return False
        elif session.ready:
            if not self._is_with_nobody(session, word):
                return await self._withdraw(session, word)
        elif session.closing or word.given_to is not None:
            return False
        self._untold.drop([word])
        self._taking_back[word] = commission_id if session is None and commission_id in self._again else ""
        return await self._take_back(word, seq)

    def _is_with_nobody(self, session: _Session, word: Word) -> bool:
        """Whether something that waits is with the host alone, its session having turned it away, and nothing goes by its being said.

        The end of a run may be held for it (``_more_to_say``): from there to
        where it is sent once more it is that session's. Not while the session
        stands at a question: until the user answered, it is said to nobody.
        """
        if (
            session.closing or session.handing_over is not None or session.handing_back is not None
            or word not in self._untold.waiting(session.commission_id, session)
        ):
            return False
        return session.awaiting_prompt or word not in self._untold.sayable(session) or (
            session.held_end is None and session.ending is None and session.settling == 0
        )

    async def _take_back(self, word: Word, seq: int) -> bool:
        """``take_back``, once the sentence is out of what is to be said."""
        commission_id, taken = word.commission_id, None
        try:
            if self._taking_back[word]:
                more = any(other.wakes for other in self._untold.of(commission_id))
                taken, stands = await self._ledger.take_back_going_on(commission_id, seq, more=more)
                if stands is not None:
                    self._up_no_more(commission_id)
            else:
                taken = await self._ledger.take_back_said(commission_id, seq)
        finally:
            del self._taking_back[word]
            if taken is None:
                # On record as still to be said: it is, where it stood, and by whoever the commission is with by now.
                self._untold.add(word)
                self._say_soon(commission_id)
            elif taken:
                self._untold.nowhere_else(word)
            self.poke_queue()
        return bool(taken)

    async def _withdraw(self, session: _Session, word: Word) -> bool:
        """``take_back`` for what a session was sent: its runtime is asked for it back.

        Only a plain yes of the runtime, and then the ledger's, takes it
        back. Where neither comes, it is said as it would have been.
        """
        from config.nekopower_settings import TAKE_BACK_ANSWER_SECONDS

        given = next((given for given in session.given if word in given.words), None)
        withdraw = getattr(self._runtime_of(session), "withdraw", None)
        if (
            given is None or not given.is_only(word) or word.back or withdraw is None or given.serial in session.withdrawing
            or session.closing or session.handing_over is not None or session.handing_back is not None
        ):
            return False
        whether = session.withdrawing[given.serial] = asyncio.get_running_loop().create_future()
        try:
            await withdraw(session.session_id, given.serial)
            # Only the runtime is waited for no longer than that: once it said so, what counts is what is on record.
            await asyncio.wait([whether], timeout=TAKE_BACK_ANSWER_SECONDS)
        except Exception:  # noqa: BLE001 - not asked, it says nothing: as one that does not in time
            logger.warning("asking for what was said to commission %s back failed", word.commission_id, exc_info=True)
        if not whether.done() and session.withdrawing.pop(given.serial, None) is not None:
            return False
        return await whether

    async def _have_it_wait_for_the_answer(self, session: _Session) -> None:
        """Ask back what a session was sent and did not come to, now that it stands at a question it put to the user.

        Left there it would set the session to work with its question open:
        what that needs the user's word for would be refused, and a report
        that it is done would take the question back with nobody having
        answered. Given back (``_on_withdrawn``), it waits with the host, can
        be had back by the user, and is said with the answer
        (``_deliver_answer``); what wake requests brought is handed over once
        that is given (``_hand_to``). None of it is with the agent by then:
        whoever reported waits until this is through (``_cb_report``).
        """
        withdraw = getattr(self._runtime_of(session), "withdraw", None)
        for given in tuple(session.given) if withdraw is not None else ():
            if not given.waits_for_the_answer:
                continue
            try:
                await withdraw(session.session_id, given.serial)
            except Exception:  # noqa: BLE001 - its process is gone, most likely: that is told as its end
                logger.warning("asking a session that waits for the user for what it did not hear failed", exc_info=True)

    async def _on_withdrawn(self, session: _Session, serial: int, done: bool) -> None:
        """A runtime says whether it gave a text back unread.

        Put on record here, before anything else it says is acted on: the
        end of the run comes after it, and finds nothing left to be said.
        Where no user waits to have it back, it is with the host again,
        and what wake requests brought is pending again.
        """
        whether = session.withdrawing.pop(serial, None)
        given = withdrawn(session, serial) if done else None
        taken, failed = False, None
        try:
            for word in given.words if given is not None else ():
                # (Nobody waits for it any more, having been told that it is said after all; or nobody did.)
                if whether is not None and await self._ledger.take_back_said(word.commission_id, word.event_seq):
                    taken = True
                    self._untold.nowhere_else(word)
                    self._untold.drop([each for each in self._untold.of(word.commission_id) if each.event_seq == word.event_seq])
        except Exception as exc:  # noqa: BLE001 - whoever wants it back is told
            failed = exc
        finally:
            for word in given.words if given is not None and not taken else ():
                if word.given_to is session:
                    word.given_to = None
                    self._say_soon(word.commission_id)
            if whether is not None and not whether.done():
                if failed is None:
                    whether.set_result(taken)
                else:
                    whether.set_exception(failed)
        if given is not None and given.wakes and not self._closed:
            # (Shutting down, they stay on record as on their way, which the next process puts right.)
            await self._put_back(given.wakes)

    def _up_no_more(self, commission_id: str) -> None:
        """Take a commission that was taken up again out of the queue: it stands as it did before."""
        if commission_id in self._queue:
            self._queue.remove(commission_id)
        self._again.discard(commission_id)
        self._queued_wanted.pop(commission_id, None)
        self._queued_ready.pop(commission_id, None)
        self._deferred_queued.discard(commission_id)
        self._excerpts.pop(commission_id, None)
        # (What a wake request brought it meanwhile is for whatever its session is at next.)
        self._give_back_woken(commission_id)
        self._settle_hold_of(commission_id)

    async def tell(
        self,
        commission_id: str,
        text: str,
        *,
        still_wanted: Callable[[], bool] | None = None,
        human: bool = True,
        kind: str | None = None,
        allow_queue: bool = True,
        seen_question: Any = _NOT_SAID,
        request: str = "",
    ) -> bool:
        """Say a sentence to a commission's task agent. Returns whether it is said, or will be.

        It is on record as to be said before anything is promised, and is
        said as soon as it can be (``_say``): False says that it is not on
        record any more, or never was.

        ``human`` False is for what the user did not say; ``kind`` says who
        did, where that is not another session or a notice of the host's
        (``TO_TELL_KINDS``).

        ``seen_question``, where given, is the question the user saw as they
        said it (its id; None for none): the sentence is not taken where the
        commission waits on another one, for it would be taken for the answer
        to that. Not given, a sentence said while it waits is its answer.

        ``still_wanted``, when given, is asked before a commission that is
        blocked or failed is taken up again, after whatever that had to
        wait for and up to where it is given its work: False (everything
        was stopped meanwhile, or NekoPower switched off) leaves it as it
        is. Where its status was written just then, behind the back of the
        stop, it is stopped instead. With ``allow_queue=False``, a wake that
        cannot take up an ended commission immediately is left to its caller to retry.
        ``request``: the number of the page's request, on record with it.
        """
        by = {"_request": request} if request else {}
        kind = kind or ("said" if human else "note")
        while True:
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
            session = self._sessions.get(commission_id)
            handed_over = self._being_handed_over(commission_id)
            # It stands at a question it put to the user with a report, its session open or closed meanwhile
            # (an idle runtime exits). Not where it has not started, the user being asked whether another
            # member is to do it: this is no answer to that (which is a choice), and goes along with
            # the work when it is given.
            waits = session is not None and self._runtime_of(session) is not None and session.awaiting_prompt
            if session is None:
                waits = commission.status == "waiting_user" and commission_id not in self._asking_beside
            if waits and human and not handed_over:
                if session is not None and seen_question is not _NOT_SAID and session.question_id != seen_question:
                    # Asked meanwhile: not what the user answered.
                    return False
                # Taken as an answer, it is the answer to the question the user saw where that is said:
                # to no other that waits by the time it is given (``answer``).
                answers = seen_question if isinstance(seen_question, str) else None
                return await self.answer(commission_id, text, question_id=answers, replied_in_chat=True)
            if commission.status in ("blocked", "failed"):
                if not await self._can_be_taken_up(commission, still_wanted):
                    return False
                called_off = self._called_off(commission_id)
                if called_off is None:
                    # One that ended in a copy it was carried on in is taken up in the session itself, told
                    # what came of it there.
                    await self._back_from_copy(commission)
                    if still_wanted is not None and not still_wanted():
                        return False
                    word = await self._put_down(commission_id, kind, text, noted=("told", self._told_as(kind, text, resumed=True, **by)))
                    return word is not None and await self._or_not_at_all(
                        word, request, await self._take_up_with(commission, word, still_wanted, allow_queue)
                    )
                # A taking up that was called off (everything was stopped after it began) gives up once
                # it gets to look, and what it was to bring goes with it: this is said once that is through.
                await asyncio.wait([called_off])
                continue
            if commission.status in ENDED_STATUSES:
                return False
            if session is None and commission.resting and still_wanted is not None and not still_wanted():
                # It rests, waiting for something it asked to be woken for: the user's words wake it
                # instead. It is under way all along, so a stop of everything finds it; what is asked
                # here is whether that stop came before this sentence did.
                return False
            along = commission.status == "queued" or (session is not None and not session.ready and not session.closing)
            if along and (called_off := self._called_off(commission_id)) is not None:
                # What is queueing it, or setting it up, was called off and ends the commission once
                # it looks: this sentence, said after that, is not added to what goes down with it.
                await asyncio.wait([called_off])
                continue
            if commission_id in self._landing_ends:
                # What it changed is landed (or its run is over, ``_end``'s ``hold``), and it is being
                # put down as done this moment. Said to it as it stands once that is written (done,
                # this is work of its own).
                await self._landing_end_written(commission_id)
                continue
            break
        if along or waits or handed_over or commission_id in self._queue or commission_id in self._requeueing:
            more = {"queued": True}
        else:
            more = {"resumed": True} if session is None else {}
        word = await self._put_down(commission_id, kind, text, noted=("told", self._told_as(kind, text, **more, **by)))
        return word is not None and await self._or_not_at_all(word, request, await self._pass_on(word, still_wanted, allow_queue))

    async def _or_not_at_all(self, word: Word, request: str, taken: bool) -> bool:
        """Have a sentence of a page's request that was not taken told with nothing later either: the page says so, and it is said again there."""
        if request and not taken:
            words = [each for each in self._untold.of(word.commission_id) if each is word or each.again_of == word.id]
            await self._not_told_after_all(words, "it was not taken, and the page was told so")
        return taken

    @staticmethod
    def _told_as(kind: str, text: str, **more: Any) -> dict[str, Any]:
        """Return what is on record, for a page, of a sentence that was said to a commission."""
        return {"text": text, **more, **({} if kind in TO_TELL_BY_THE_USER else {"human": False})}

    async def _pass_on(self, word: Word, still_wanted: Callable[[], bool] | None, allow_queue: bool) -> bool:
        """Say what was just put on record to a commission that was under way; by taking it up again where it got stuck meanwhile."""
        commission_id = word.commission_id
        while True:
            # A landing may be writing how it ends this moment, or it may have come to an end while this was put on record.
            await self._landing_end_written(commission_id)
            said = await self._say(commission_id, reason=_WOKEN_REASON)
            if self._closed:
                # On record: said once the commission is taken up again.
                return True
            if said or not self._untold.holds(word):
                # (Where it was done, or stopped, this moment, nobody is told it.)
                return word.said or self._untold.holds(word)
            commission = await self._ledger.get(commission_id)
            if commission is not None and commission.status not in ENDED_STATUSES and await self._say(commission_id, reason=_WOKEN_REASON):
                # Taken up again since that was looked at, by whoever else says this (or something else): it comes along
                # with that, and is not given up under it.
                return word.said or self._untold.holds(word)
            stuck = commission is not None and commission.status in ("blocked", "failed")
            up_again = stuck and await self._can_be_taken_up(commission, still_wanted)
            if word.said or word.given_to is not None:
                # Whoever came by meanwhile said it. (Nothing is awaited between this look and its being given up below.)
                return True
            if not up_again:
                await self._not_told_after_all([word], "it is not taken up again" if stuck else "it could not be passed on")
                return False
            called_off = self._called_off(commission_id)
            if called_off is None:
                await self._back_from_copy(commission)
                word = next((each for each in self._untold.of(commission_id) if each.again_of == word.id), word)
                return await self._take_up_with(commission, word, still_wanted, allow_queue)
            await asyncio.wait([called_off])

    async def _can_be_taken_up(self, commission: Commission, still_wanted: Callable[[], bool] | None) -> bool:
        """Whether a commission that is stuck can be taken up again where its transcript ends.

        Not where its session has ended (a session of one commission, over
        for long), which nothing is given to any more. What was said is then
        work of its own, as for a commission that was done. (Asked of the
        session it would be taken up in, which for one that ended in a copy
        it was carried on in is the session the copy was made of,
        ``_back_from_copy``; and of that one's task agent, which may have been
        dismissed: ``Ledger.goes_on_in``.)
        """
        if await self._ledger.awaits_project_pr(commission.id):
            return False
        if commission.session_id and not await self._ledger.goes_on_in(
            commission.session_id, out_of_copy=_carried_on(commission)
        ):
            return False
        return still_wanted is None or still_wanted()

    async def _take_up_with(
        self, commission: Commission, word: Word, still_wanted: Callable[[], bool] | None, allow_queue: bool
    ) -> bool:
        """Take a stuck commission up again for a sentence that is on record. Returns whether it is said, or will be."""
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
            commission.id, still_wanted=still_wanted, excerpt=fresh, allow_queue=allow_queue, said=word.event_seq,
        )
        if taken or self._closed:
            # (Closed, it is on record, and said once the commission is taken up again.)
            return bool(taken) or self._untold.holds(word)
        if fresh and self._excerpts.get(commission.id) is fresh:
            del self._excerpts[commission.id]
        if still_wanted is not None and not still_wanted():
            # Everything was stopped: what was said for this round goes with the stop, and what had waited stays.
            await self._not_told_after_all(
                [each for each in self._untold.of(commission.id) if each.order >= word.order], "everything was stopped",
            )
        elif taken is None:
            # Nothing was started with it.
            await self._not_told_after_all([word], "it was not taken up again")
        # (Else its start failed: it is told with the next.)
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
            commission_id, begun=False, excerpt=self._said_before(commission, upto=commission.created_at)
        )
        return True

    async def _back_from_copy(self, commission: Commission) -> None:
        """Put a commission that ended stuck in a copy it was carried on in on record as the session itself's.

        A copy is not gone on in once its commission ended
        (``_carry_on_in_copy``): taken up again, the commission is the
        session's. That one is told what came of it in the copy, then
        whatever was said to it so far, none of which is above in the session
        (``Ledger.to_tell_move``), and then the words that take it up. Once:
        moved, it is the session's, and what it is to be told waits like
        anything else should that taking up come to nothing.
        """
        import secrets

        from config.nekopower_settings import TASK_AGENT_FORK_FINDINGS_MAX_TOKENS
        from config.prompts import prompts_nekopower_brain as texts
        from config.prompts.prompts_nekopower_sessions import frame
        from utils.tokenize import truncate_to_tokens

        if not commission.session_id or not _carried_on(commission):
            return
        place = await self._ledger.get_session(commission.session_id)
        if (
            place is None or place.kind != "fork" or not place.forked_from
            or not await self._ledger.carried_on_in(place.id)
        ):
            return
        copy_id, main, nonce = place.id, str(place.forked_from), secrets.token_hex(8)
        found = frame(
            texts.TASK_AGENT_TAKEN_UP_FROM_COPY.format(status=commission.status, session=copy_id[:8], nonce=nonce),
            truncate_to_tokens(
                " ".join((commission.result_summary or commission.status_reason or "").split()),
                TASK_AGENT_FORK_FINDINGS_MAX_TOKENS,
            )
            or texts.TASK_AGENT_FORK_FOUND_NOTHING,
            nonce,
        )
        await self._moved_to(
            commission.id, main, found, out_of=copy_id, tainted=self._holds_outside(commission.id, copy_id), taken_too=True,
            noted=("back_from_copy", {"copy": copy_id, "to": main}),
        )

    def _holds_outside(self, commission_id: str, session_id: str) -> bool:
        """Whether what was read outside is known to be in a session, or with the commission in it."""
        return session_id in self._tainted_sessions or commission_id in self._tainted_commissions

    async def _moved_to(self, commission_id: str, session_id: str, first: str, *, out_of: str, tainted: bool, **more: Any) -> bool:
        """Give a commission to another session, and have what that one is to be told wait for it (``Ledger.to_tell_move``).

        False, with nothing changed, where it is over by now, or not in the
        session ``out_of`` any more. Raises where what became of what was
        said cannot be written: by the ledger it would all be said again,
        what the user took back as well.
        """
        if not await self._write_settled():
            raise RuntimeError("what became of what was said to it could not be put on record")
        moved = await self._ledger.to_tell_move(commission_id, session_id, first, out_of=out_of, tainted=tainted, **more)
        if moved is None:
            return False
        self._untold.forget(commission_id)
        for row in self._but_what_is_taken_back(commission_id, moved):
            self._untold.add(Word.of(row))
        # That session's here too, now that the ledger has it so.
        self._session_of[commission_id] = session_id
        if tainted:
            self._mark_tainted(commission_id, session_id=session_id)
        return True

    async def _say_anew(self, commission_id: str, session_id: str) -> list[Word]:
        """Have what a commission's session was told of it wait once more: its runtime could not take that up, and none of it is in the one it began instead.

        Returns what is said again, which has its place among what waits.
        What the user and others said, that is: of what a task agent of its
        handed back, and of what the host passed on, the words are not kept
        once they were taken. Raises as ``_moved_to`` does.
        """
        if not await self._write_settled():
            raise RuntimeError("what became of what was said to it could not be put on record")
        rows = await self._ledger.to_tell_move(commission_id, session_id, None, out_of=session_id, taken_too=True)
        rows = self._but_what_is_taken_back(commission_id, rows or ())
        return self._untold.stand_anew(commission_id, rows) if rows else []

    def _being_taken_back(self, commission_id: str) -> dict[int | None, Word]:
        """Return what the user is taking back of a commission this moment, by the event that shows it: that stays the same whatever row says it."""
        return {word.event_seq: word for word in self._taking_back if word.commission_id == commission_id}

    def _but_what_is_taken_back(self, commission_id: str, rows: Iterable[ToTell]) -> list[ToTell]:
        """Return the rows that were just put down anew, less what the user is taking back this moment: it waits in the ledger until that is written.

        It is known by its new row from here on: where that cannot be written, it is said, and that row is the one that says so.
        """
        left, taking_back = [], self._being_taken_back(commission_id)
        for row in rows:
            word = taking_back.get(row.event_seq)
            if word is None:
                left.append(row)
            else:
                word.id, word.order, word.again_of = row.id, (row.id, 0), row.again_of
        return left

    async def _take_up_again(
        self,
        commission_id: str,
        *,
        begun: bool = True,
        still_wanted: Callable[[], bool] | None = None,
        same_round: bool = False,
        excerpt: list[Any] | None = None,
        allow_queue: bool = True,
        said: int | None = None,
    ) -> bool | None:
        """Start a commission's task agent again where its transcript ends, what waits to be said to it its next work.

        ``begun`` False is for one that never began, and starts with what it is.

        Its old session is gone or on its way out. Without a free place it is
        queued, which a stop can still end. Returns whether it was started or
        queued, and None where neither was tried. A caller with ``allow_queue=False`` retries when there is a free place.

        ``same_round`` is for the answer to a question its task agent
        asked: more of the round it was at, not a new one (what was
        refused for the round, and what it has left to hand over, stand).
        ``excerpt`` is what was said in the main dialogue just before,
        for one that is taken up as a new round: kept for it when this
        call is the one that starts or queues it, and not when it only
        joins one that is doing so already. ``said`` is the row of the
        sentence it is taken up for, where it is for one.
        """
        if self._closed:
            return None
        held = self._held.get(commission_id)
        if held is not None:
            # Its review is being written down, or its old session files are
            # being removed, this moment. Queueing it changes its status as
            # starting it does, so both wait: what is written is about the
            # commission as it was, and is finished before it goes on.
            await held.wait()
            if self._closed:
                return None
        if still_wanted is not None and not still_wanted():
            # Everything was stopped while this waited. A stop does not end
            # a commission that is over; taken up now, it would start its
            # work after the stop.
            return None
        if await self._ledger.awaits_project_pr(commission_id):
            return None
        # Which session it goes on in is read from the ledger when this
        # process has not had the commission in hand before.
        if not await self._know_session(commission_id) or self._closed:
            return None
        # Before the looks below, which nothing awaited may come between.
        await self._read_limit()
        if still_wanted is not None and not still_wanted():
            # Stopped while the ledger was read.
            return None
        if not allow_queue and (
            commission_id in self._queue or commission_id in self._taking_up or commission_id in self._requeueing
        ):
            return None
        if commission_id in self._queue:
            # An earlier sentence took it up again, and it waits for a place
            # by now (this one read the commission before that was
            # written): it goes along with that one.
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
                    begun=begun,
                    still_wanted=still_wanted,
                    same_round=same_round,
                    excerpt=excerpt,
                    allow_queue=allow_queue,
                    said=said,
                )
            # An earlier sentence is taking it up again or queueing it right
            # now: this one goes along with that rather than starting or
            # queueing a second time, which would then be refused.
            return True
        if commission_id not in self._sessions and self._take_place(commission_id):
            # As in ``submit``: a task of its own that shutting down waits for,
            # so a caller cancelled meanwhile does not leave a half set-up
            # session behind a commission that says it is working.
            self._taking_up.add(commission_id)
            self._new_round_of(commission_id, same_round=same_round, excerpt=excerpt)
            launch = self._spawn(self._launch(commission_id, begun=begun, still_wanted=still_wanted))
            self._note_under_way(commission_id, still_wanted, launch)

            def taken_up(_done: Any) -> None:
                self._taking_up.discard(commission_id)
                # A start that failed left the commission over while it was
                # still on its way here: its session is let go now.
                self._settle_hold_of(commission_id)

            launch.add_done_callback(taken_up)
            return await asyncio.shield(launch)
        if not allow_queue:
            return None
        # Its old session is still on its way out, or no place is free: it is
        # queued. That runs as a task shutting down waits for, so a shutdown
        # while the status is written still finds the commission afterwards.
        # Marked at once, before anything is awaited, so a sentence arriving
        # meanwhile joins this one.
        release_requeue = ActiveSetFence(self._requeueing).claim(commission_id)
        try:
            self._new_round_of(commission_id, same_round=same_round, excerpt=excerpt)
            queueing = self._spawn(
                self._requeue(
                    commission_id,
                    begun,
                    still_wanted=still_wanted,
                    release_requeue=release_requeue,
                    said=said,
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
        begun: bool,
        *,
        still_wanted: Callable[[], bool] | None = None,
        release_requeue: Callable[[], None] | None = None,
        said: int | None = None,
    ) -> bool:
        # Marked (by the caller) while the status is written: the old
        # session's end meanwhile then keeps the candidate plugins for the retry.
        self._requeueing.add(commission_id)
        try:
            moved = await self._ledger.transition(
                commission_id, "queued", reason="taken up again; waiting for a place", taken_up_for=said,
            )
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
            # (Over for good, as after any stop: nothing said is kept for it.)
            stopped = True
        if not moved.applied or self._closed or stopped:
            if commission_id not in self._sessions:
                self._candidates.pop(commission_id, None)
                # Not queued after all (it was stopped meanwhile, say).
                self._settle_hold_of(commission_id)
            return False
        if begun:
            self._again.add(commission_id)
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
            # Its session is on its way out: one matching answer is put on record, and takes the
            # commission up once ``closed`` releases the slot (``_release``).
            if question_id is not None and question_id != session.unloaded_question_id:
                return False
            return await self._answer_closed(
                commission_id,
                text,
                question_id=session.unloaded_question_id,
                selected=selected,
                replied_in_chat=replied_in_chat,
                closed=False,
            )
        if question_id is not None and question_id != session.question_id:
            return False
        answered: Word | None = None
        if session.question is not None and session.asks.get("kind") in QUESTIONS_ANSWERED_IN_WORDS:
            # On record before the tool that asked is given it, and until that has it (``_ask``): should the session go
            # before then, it is told with the next start.
            asked, (words, shown) = session.question_id, self._in_words(session.asks, text, selected, replied_in_chat)
            answered = await self._put_down_answer(
                commission_id, asked, words, raw={"text": text, "selected": selected, "replied_in_chat": replied_in_chat, "shown": shown},
            )
            if answered is None:
                return False
            if (
                session.question is None or session.question.done() or session.question_id != asked
                or session.unloaded_for_wait or session.closing
            ):
                # Its session went meanwhile, or is on its way out: that one's tool is not to have it any more.
                return await self._answer_said(answered)
            answered.give_to(session)
            session.answered = answered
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
            # On record in the place it has had since the question was asked. (One answer: a second
            # finds that place taken.) Given to the session at once, or the moment the run that
            # asked has ended.
            answered = await self._put_down_answer(commission_id, session.question_id, text)
            return answered is not None and await self._answer_said(answered)
        return False

    async def _put_down_answer(self, commission_id: str, question_id: str, text: str, *, raw: dict[str, Any] | None = None, **more: Any) -> Word | None:
        """Put the user's answer on record (``Ledger.to_tell_answer``); None where the question took one already, or is gone."""
        with self._putting_down(commission_id):
            row = await self._ledger.to_tell_answer(commission_id, question_id, text, more={"raw": raw} if raw else None, **more)
            return self._untold.add(Word.of(row)) if row is not None else None

    @staticmethod
    def _in_words(question: dict[str, Any], text: str, selected: Any, replied_in_chat: bool) -> tuple[str, dict[str, Any]]:
        """Return the user's answer as a task agent is told it that asked with a tool and did not get it from that, and what a page shows of it."""
        from nekopower.runtime.tools.host_tools import render_answers

        built = build_answers(list(question.get("questions") or []), text, selected)
        if replied_in_chat:
            built["replied_in_chat"] = True
        # What the user said, for the journal (the text is what its runtime is given).
        return render_answers(built), {"resumed": True, "said": answered_words(built, text, selected)}

    async def _answer_said(self, answer: Word) -> bool:
        """Say the user's answer, which is on record. Returns whether it is said, or will be: not to one that was stopped this moment."""
        await self._say(answer.commission_id)
        return self._closed or answer.said or self._untold.holds(answer)

    async def _answer_closed(
        self,
        commission_id: str,
        text: str,
        *,
        question_id: str | None = None,
        selected: dict[str, list[str]] | None = None,
        replied_in_chat: bool = False,
        closed: bool = True,
    ) -> bool:
        """Answer a ``waiting`` report or unloaded ``questions`` prompt whose session closed meanwhile, or is on its way out (``closed`` False).

        A runtime with nothing to do exits after a while and closes its idle
        sessions, those waiting for an answer included (MULTI-09). The answer
        then takes the commission up again where its transcript ends.
        """
        if self._closed:
            return False
        commission = await self._ledger.get(commission_id)
        if commission is None or commission.route != "task_agent" or commission.status != "waiting_user":
            return False
        question = commission.question() or {}
        qkind = question.get("kind")
        if qkind not in QUESTIONS_ANSWERED_IN_WORDS:
            return False
        if question_id is not None and question_id != question.get("id"):
            # Read against another question than the one it waits with now.
            return False
        resumed_text = text
        shown: dict[str, Any] = {"resumed": True}
        if qkind == "questions":
            resumed_text, shown = self._in_words(question, text, selected, replied_in_chat)
        answered = await self._put_down_answer(
            commission_id, str(question.get("id") or ""), resumed_text,
            # Its session not gone yet, it may be the tool that asked which takes the answer after all: as that
            # reads it, and shown as answered once it takes the commission up.
            noted=("answered", {"text": resumed_text, **shown}) if closed else None,
            raw=None if closed else {"text": text, "selected": selected, "replied_in_chat": replied_in_chat, "shown": shown},
        )
        # (None: another answer is taking it up again. That one is its next work.)
        return answered is not None and await self._answer_said(answered)


    async def _still_at_work(self, commission_id: str) -> bool:
        """Whether a commission is at work; one whose end is being written this moment, by how it stands once that is through."""
        while not self._closed:
            await self._landing_end_written(commission_id)
            stands = await self._ledger.get(commission_id)
            if commission_id not in self._landing_ends:
                return not self._closed and stands is not None and stands.status == "working"
        return False

    async def redirect(
        self,
        commission_id: str,
        text: str,
        *,
        spare_background_jobs: bool = True,
        request: str = "",
    ) -> bool:
        """Soft-interrupt a working task agent and redirect it in the same hot session (LOOP-16). ``request``: as for ``tell``."""
        if self._closed or not text.strip():
            return False
        session = self._sessions.get(commission_id)
        if session is None or session.closing or not self._runtimes.live_capabilities(session.runtime_name).redirect:
            return False
        runtime = self._runtime_of(session)
        if runtime is None:
            return False
        if not await self._still_at_work(commission_id) or self._sessions.get(commission_id) is not session or session.closing:
            return False
        # Before it is put on record: a refusal names the text by this (``error``), and another may be
        # on its way by then. (One that is not sent after all leaves its number unused.)
        session.serial += 1
        serial = session.serial
        with self._putting_down(commission_id):
            try:
                row = await self._ledger.to_tell_add(
                    commission_id,
                    "redirect",
                    text,
                    noted=("redirected", {
                        "text": text, "spare_background_jobs": spare_background_jobs, "serial": serial, **({"_request": request} if request else {}),
                    }),
                )
            except Exception:  # noqa: BLE001 - what cannot be put on record is not said
                logger.warning("recording soft redirect for commission %s failed", commission_id, exc_info=True)
                return False
            if row is None:
                return False
            word = Word.of(row)
            if (
                commission_id in self._landing_ends and not await self._still_at_work(commission_id)
                or session.stands is not None and session.stands.status in ENDED_STATUSES
            ):
                # Put down as done, as failed or as stuck just as this was put on record.
                await self._not_told_after_all([word], "the commission is not at work")
                return False
            if self._closed or self._sessions.get(commission_id) is not session or session.closing:
                await self._not_told_after_all([word], "its session was gone")
                return False
            self._untold.add(word).give_to(session)
            word.sent(session)
            session.given.append(Given(serial, words=(word,)))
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
            turned_away(session, serial)
            self._settled([word], "void", reason="it could not be sent")
            raise
        except Exception:  # noqa: BLE001 - withdraw unsent input so earlier run ends are not stalled
            turned_away(session, serial)
            logger.warning("soft redirect for commission %s failed", commission_id, exc_info=True)
            await self._not_told_after_all([word], "it could not be sent")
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

    # -- what is to be said to a task agent -------------------------------
    #
    # Whatever is said to a commission is a row of the ledger first
    # (``_put_down``), and waits in the index of those (``_untold``) until
    # its task agent has it. Two things take it from there: a start, which
    # opens the session with all that waits, and ``_say``, which sends it
    # into an open one. Nothing is moved from one place to another as a
    # session goes, fails, or is another's: what was not taken waits.

    async def _put_down(self, commission_id: str, kind: str, text: str, **more: Any) -> Word | None:
        """Put on record what is to be said to a commission (``Ledger.to_tell_add``); None for one that is done or stopped."""
        with self._putting_down(commission_id):
            row = await self._ledger.to_tell_add(commission_id, kind, text, **more)
            return self._untold.add(Word.of(row)) if row is not None else None

    @contextlib.contextmanager
    def _putting_down(self, commission_id: str) -> Iterator[None]:
        """What is to be said to a commission is being put on record, and is not among what waits (``_untold``) yet: known for as long as that takes (``_all_put_down``)."""
        through = asyncio.get_running_loop().create_future()
        self._being_put_down.setdefault(commission_id, set()).add(through)
        try:
            yield
        finally:
            left = self._being_put_down[commission_id]
            left.discard(through)
            if not left:
                del self._being_put_down[commission_id]
            through.set_result(None)

    async def _all_put_down(self, commission_id: str, enough: Callable[[], bool]) -> None:
        """Wait until nothing that is to be said to a commission is being put on record, or what is by then is ``enough`` for whoever asks.

        So that no more is waited for than it takes to tell, however much
        is said meanwhile: each is a write that is before the next one of
        whoever waits here in the ledger's queue.
        """
        while (writing := self._being_put_down.get(commission_id)) and not enough():
            await asyncio.wait(writing, return_when=asyncio.FIRST_COMPLETED)

    async def _read_untold(self, commission_id: str) -> None:
        """Have the index hold all that waits to be said to a commission, and no more, by the ledger: another process may have left some, and what waits with others as well may be over with one of those (``Ledger.to_tell_carry``)."""
        await self._write_settled()
        held = self._untold.of(commission_id)
        rows = await self._looked(lambda: self._ledger.to_tell_waiting(commission_id), what="for what is to be said to a commission")
        taking_back = self._being_taken_back(commission_id)
        for row in rows:
            if row.text is not None and row.id not in self._settles and row.event_seq not in taking_back:
                self._untold.add(Word.of(row))
        wait = {row.id for row in rows}
        self._untold.drop([word for word in held if word.id is not None and word.id not in wait])

    def _settled(self, words: Iterable[Word], state: str, *, reason: str = "", session_id: str | None = None) -> None:
        """Note that nobody is to be told these any more, or that a session has them; nothing is awaited (``_write_settled``)."""
        words = [word for word in words if self._untold.holds(word)]
        for word in words:
            word.said = state != "void"
            if word.id is not None:
                self._settles[word.id] = (state, reason, session_id)
            if word.said:
                self._untold.nowhere_else(word)
        self._untold.drop(words)

    async def _write_settled(self) -> bool:
        """Write what was settled; returns whether nothing is left to write.

        What cannot be written this moment is tried again with what else is
        (``_return_later``), and before any of a commission is read again. A
        process that ends before that says it once more, at worst.
        """
        # (Again for what came to be settled, or was turned away once more, while the rest was written.)
        while self._settles or self._refusals:
            settles, refused = dict(self._settles), dict(self._refusals)
            try:
                await self._ledger.to_tell_settle(settles, refused)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - kept, and tried again
                logger.warning("putting on record what became of what was said failed; it is tried again", exc_info=True)
                if self._returning is None or self._returning.done():
                    self._returning = self._spawn(self._return_later())
                return False
            for row_id in settles:
                self._settles.pop(row_id, None)
            for row_id, times in refused.items():
                if self._refusals.get(row_id) == times:
                    del self._refusals[row_id]
        return True

    async def _not_told_after_all(self, words: list[Word], reason: str) -> None:
        """Have something that is on record not said: whoever said it is told that it was not passed on."""
        for word in words:
            # (Also one that is not in the index: read, it would come up.)
            if word.id is not None and not word.said:
                self._settles[word.id] = ("void", reason, None)
        self._untold.drop(words)
        await self._write_settled()

    def _being_handed_over(self, commission_id: str) -> bool:
        """Whether its leader is handing a commission over: what is said to it waits for the task agent it goes to."""
        session = self._sessions.get(commission_id)
        return commission_id in self._handing_to or (session is not None and session.handing_over is not None)

    def _comes_along(self, commission_id: str) -> bool:
        """Whether what waits to be said to a commission is said by what is under way already, and not to be sent now.

        It is on its way to a place, being started, or being handed on; or
        its session is on its way out, or the end of its run being looked at:
        whoever sees to that comes back to what waits (``_start``,
        ``_on_ended``, ``_release``). Not where the commission is over on
        record by then: nobody comes back for that, and whoever says it has
        it taken up again.
        """
        if commission_id in self._queue or commission_id in self._requeueing or self._being_handed_over(commission_id):
            return True
        session = self._sessions.get(commission_id)
        if session is None:
            return commission_id in self._taking_up
        if session.stands is not None and session.stands.status in ENDED_STATUSES:
            return False
        return (
            not session.ready or session.closing or session.settling > 0 or session.ending is not None
            or session.handing_back is not None or self._runtime_of(session) is None
        )

    async def _say(self, commission_id: str, *, reason: str = _WOKEN_REASON) -> bool:
        """Say to a commission's task agent what waits for it, in the order it was said, where that can be done now.

        Into its open session; where it has none and is at work all the same
        (it rests, or waits for task agents, and its idle session was
        closed), by having it queued to be taken up again (``reason``), as the
        answer to what it asked does. Otherwise nothing is done: it comes
        along with what is under way (``_comes_along``), or, a notice for one
        that waits for its user, after the answer. Returns whether that is so; False where
        nothing comes by to say it: the commission is over, or stuck.

        Nothing that is on record is lost for not getting through this
        moment: it is tried again (``_say_at_last``), and that is no failure
        of whoever said it.

        Any number of these may be under way for a commission at once, and
        none sends what another does, or before what comes earlier: which is
        next is looked at anew for each thing sent, with nothing awaited from
        that look until it is marked as with the session (``Word.give_to``) and
        handed to its runtime, which takes texts in the order they are handed to
        it. One that cannot be sent waits again, first in line, and this sends
        nothing after it. So the order is that of the rows, with two exceptions.
        One that is turned away after a later one got through comes after that.
        And the answer of another session (``asked``) is authorized first, which
        may be for the user to do: what else is said meanwhile, by the user above
        all, does not wait for that.
        """
        try:
            return await self._say_what_waits(commission_id, reason)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - tried again, see above
            logger.warning("saying what waits for commission %s failed; it is tried again", commission_id, exc_info=True)
        self._spawn(self._say_at_last(commission_id))
        return True

    async def _say_what_waits(self, commission_id: str, reason: str = _WOKEN_REASON) -> bool:
        while not self._closed:
            session = self._sessions.get(commission_id)
            waiting = self._untold.waiting(commission_id, session)
            if not waiting or self._comes_along(commission_id):
                return True
            if session is not None:
                if session.stands is not None and session.stands.status in ENDED_STATUSES:
                    return False
                sayable = self._untold.sayable(session)
                if session.awaiting_prompt:
                    answer = next((word for word in sayable if word.answers(session.question_id)), None)
                    if answer is not None and session.run_ended:
                        await self._deliver_answer(session, answer)
                        continue
                    # A notice waits until the user answered, and so does what they said before they were asked. What it
                    # had asked others for does not: it gets a turn by that all the same, and may find in it that it needs
                    # no answer any more (``_takes_its_question_back``).
                    sayable = [word for word in sayable if word.kind in HEARD_BEFORE_THE_ANSWER]
                asks = session.awaiting_prompt or (session.question is not None and not session.question.done())
                if asks and any(word.wakes for word in sayable[:1] or waiting):
                    # What a wake brings does not set it to work with its question open.
                    return False
                if not sayable:
                    return True
                if sayable[0].kind == "answer" and not sayable[0].noted:
                    # It did not get to the session as an answer does (``_deliver_answer``, or the tool that asked). Where
                    # that could not be put on record, the commission waits for it still.
                    stands = await self._ledger.get(commission_id)
                    asked = stands.question() if stands is not None and stands.status == "waiting_user" else None
                    if asked is not None and sayable[0].answers(asked.get("id")):
                        await self._ledger.transition(
                            commission_id, "working", reason="the user answered", only_from=("waiting_user",)
                        )
                    await self._note_answered(sayable[0], **sayable[0].raw.get("shown", {}))
                    continue
                # (Not sent, its run or its session changed meanwhile: looked at anew.)
                await self._send_word(session, sayable[0])
                continue
            commission = await self._ledger.get(commission_id)
            if commission is None or commission.route != "task_agent" or commission.status in ENDED_STATUSES:
                return False
            if self._sessions.get(commission_id) is not None or self._comes_along(commission_id):
                continue
            if commission.status == "waiting_user":
                asked = commission.question() or {}
                answer = next((word for word in waiting if word.answers(asked.get("id"))), None)
                if answer is not None:
                    await self._take_up_answered(answer)
                return True
            if commission.status != "working":
                # Queued in the ledger, and on its way to whoever starts it: it comes along with its work.
                return not any(word.wakes for word in waiting)
            if not await self._know_session(commission_id):
                return False
            if all(word.wakes for word in waiting) and not self._is_switched_on():
                # What a wake brings starts no work with NekoPower switched off
                # (switched off while this was awaited): it waits (``hand_over``).
                return False
            if self._sessions.get(commission_id) is not None or self._comes_along(commission_id):
                continue
            return await self._queue_again(commission_id, reason)
        return False

    def _say_soon(self, commission_id: str) -> None:
        """``_say``, by a task of its own, where something waits: for whoever handles the events, which this may keep waiting."""
        if not self._closed and self._untold.waiting(commission_id, self._sessions.get(commission_id)):
            self._spawn(self._say_at_last(commission_id))

    async def _say_at_last(self, commission_id: str) -> None:
        """``_say``, asked again where it cannot be sent, and with another start where its session takes nothing any more."""
        from config.nekopower_settings import REST_LOOK_RETRY_DELAYS
        from nekopower.host.outbox import retry_delay

        failures = 0
        while True:
            session = self._sessions.get(commission_id)
            try:
                await self._say_what_waits(commission_id)
                return
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - asked again; nothing of it is lost meanwhile
                logger.warning("saying what waits for commission %s failed", commission_id, exc_info=True)
            if failures < len(REST_LOOK_RETRY_DELAYS):
                await asyncio.sleep(REST_LOOK_RETRY_DELAYS[failures])
            elif self._closed:
                return
            elif session is not None:
                break
            else:
                # With no session to blame it is the ledger: whoever said it was told that it is passed on, and
                # nobody else comes by.
                await asyncio.sleep(retry_delay(failures))
            failures += 1
        if self._sessions.get(commission_id) is not session or session.closing:
            return
        try:
            await self._close_session(session)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - let go of all the same: what waits takes the commission up again
            logger.warning("closing session %s that takes nothing any more failed", session.session_id, exc_info=True)
            await self._release(commission_id)

    async def _queue_again(self, commission_id: str, reason: str) -> bool:
        """Queue a commission that is at work with no session open, to be started where its transcript ends as soon as a place and its session are free."""
        with ActiveSetFence(self._requeueing).hold(commission_id):
            moved = await self._ledger.transition(commission_id, "queued", reason=reason)
        if not moved.applied:
            # Not queued after all (it was stopped meanwhile, say).
            self._settle_hold_of(commission_id)
            return False
        if self._closed:
            await self._ledger.transition(commission_id, "failed", reason=_SHUT_DOWN_REASON)
            return False
        self._again.add(commission_id)
        if commission_id not in self._queue:
            self._queue.append(commission_id)
        if len(self._sessions) < self.limit:
            self._spawn(self._start_next())
        return True

    async def _take_up_answered(self, answer: Word) -> None:
        """Take a commission up again with the answer to what it asked, its session gone; more of the round it was at."""
        await self._note_answered(answer, **answer.raw.get("shown", {"resumed": True}))
        await self._take_up_again(answer.commission_id, same_round=True)

    async def _note_answered(self, answer: Word, **shown: Any) -> None:
        """Put on record that the user's answer is given, once."""
        if answer.noted:
            return
        # (Two may come by with it at once: the ledger has it once, and neither takes it for written before it is.)
        await self._ledger.to_tell_noted(answer.commission_id, answer.id, "answered", {"text": answer.text, **shown, "_question": answer.question_id})
        answer.noted = True

    async def _deliver_answer(self, session: _Session, answer: Word) -> None:
        """Give an idle session the answer to its ``waiting`` report as its next work, with what else the user said that waited for it, in one message."""
        commission_id = session.commission_id
        # Before anything is awaited: it is given once. (A session that closes meanwhile leaves it waiting.)
        answer.give_to(session)
        # Nor does anybody else begin a run in it with something of what waits, which would have this refused.
        session.settling += 1
        try:
            moved = await self._ledger.transition(commission_id, "working", reason="the user answered")
            session.awaiting_prompt = False
            if moved.applied:
                await self._note_answered(answer)
        except BaseException:
            answer.given_to = None
            raise
        finally:
            session.settling -= 1
        if not moved.applied:
            # It waits for no answer any more: over, or stuck, and told it as it is taken up again.
            answer.given_to = None
        elif self._sessions.get(commission_id) is session and not session.closing:
            # (An answer that is not on record as given yet goes by itself, ``_say_what_waits``.)
            along = [word for word in self._untold.sayable(session) if word.by_the_user and (word.kind != "answer" or word.noted)]
            await self._send_word(session, answer, command="prompt", along=along)

    def _answer_waits(self, commission_id: str, question_id: str) -> bool:
        """Whether the user answered this question of a commission, and it is not known to have that yet."""
        return any(word.answers(question_id) for word in self._untold.of(commission_id))