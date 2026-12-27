# -- coding: utf-8 --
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
"""Gemini Live unscoped-session quarantine, terminal debt, and tool settling.

Internal mixin composed by ``main_logic.omni_realtime_client._responses``.
Patchable symbols on ``_responses`` (including ``asyncio``, ``logger``,
``time``, ``_GEMINI_PROACTIVE_SESSION_CLOSE_CANCEL``,
``_GEMINI_PROACTIVE_TOOL_SETTLE_SECONDS``, and
``_GEMINI_PROACTIVE_CANCEL_GRACE_SECONDS``) are resolved lazily via
function-local ``from . import _responses as _responses_facade`` imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    import asyncio

_GEMINI_PROACTIVE_TASK_UNSET = object()


class _ResponseGeminiQuarantineMixin:
    def _consume_cancelled_terminal(self) -> bool:
        """Take the terminal owed to a response ``handle_interruption`` cancelled.

        One-shot: the first terminal after the cancellation is that response's,
        no matter what has been minted since. Returns whether this terminal was
        the owed one.

        Bounded: a debt past its deadline is spent but not honoured. The
        cancelled response owes its terminal within one provider round trip, so
        a debt that outlives that window is stale -- and honouring it would skip
        the settlement of a turn that is not the cancelled one, leaving an
        external token nobody settles and a session that reads busy.

        The clock does not run until the interrupt reaches the provider. Gemini
        is interrupted by the successor's content, so until that send lands
        nothing else has been submitted and the first terminal can only be the
        cancelled turn's -- expiring in that window would hand its terminal to a
        successor that does not exist yet. The send both re-stamps the deadline
        and lowers the flag, but it does so after its await returns, and the
        receive loop can deliver that terminal inside the gap.
        """
        from . import _responses as _responses_facade
        if not getattr(self, "_gemini_cancelled_terminal_pending", False):
            return False
        self._gemini_cancelled_terminal_pending = False
        deadline = getattr(self, "_gemini_cancelled_terminal_deadline", None)
        awaiting_delivery = getattr(
            self, "_gemini_cancelled_terminal_awaiting_delivery", False
        )
        self._gemini_cancelled_terminal_deadline = None
        self._gemini_cancelled_terminal_awaiting_delivery = False
        self._gemini_cancelled_terminal_id = None
        if (
            deadline is not None
            and not awaiting_delivery
            and _responses_facade.time.monotonic() >= deadline
        ):
            _responses_facade.logger.debug(
                "Gemini: cancelled-terminal debt expired unconsumed; this "
                "terminal settles the current turn instead"
            )
            return False
        return True

    def _settle_gemini_external_turn(self, token: object | None = None) -> None:
        """Release accepted external-ASR ownership at its terminal edge."""

        current = getattr(self, "_gemini_external_outcome_token", None)
        if token is not None and current is not token:
            return
        self._gemini_external_outcome_token = None

    def _start_gemini_external_submit_quarantine(
        self,
        submit_task: Optional[asyncio.Task] = None,
    ) -> None:
        """Retire a Gemini session whose external turn send was cancelled."""
        from . import _responses as _responses_facade

        if submit_task is None:
            submit_task = getattr(self, "_gemini_external_submit_task", None)
        outcome_token = getattr(self, "_gemini_external_outcome_token", None)
        if (
            (submit_task is None or submit_task.done())
            and outcome_token is None
        ):
            return
        if submit_task is _responses_facade.asyncio.current_task():
            return
        quarantine_task = getattr(
            self,
            "_gemini_external_quarantine_task",
            None,
        )
        if quarantine_task is not None and not quarantine_task.done():
            return
        self._gemini_external_quarantine_task = self._fire_task(
            self._quarantine_gemini_external_submit(submit_task, outcome_token)
        )

    async def _quarantine_gemini_external_submit(
        self,
        submit_task: Optional[asyncio.Task],
        outcome_token: object | None,
    ) -> None:
        """Join a cancelled SDK send, then close the ambiguous connection."""
        from . import _responses as _responses_facade

        submit_was_inflight = submit_task is not None and not submit_task.done()
        if submit_was_inflight:
            submit_task.cancel()
            await _responses_facade.asyncio.gather(submit_task, return_exceptions=True)
        if (
            submit_task is not None
            and getattr(self, "_gemini_external_submit_task", None) is submit_task
        ):
            self._gemini_external_submit_task = None
        if (
            not submit_was_inflight
            and outcome_token is not None
            and getattr(self, "_gemini_external_outcome_token", None)
            is not outcome_token
        ):
            # Its terminal event won the race with quarantine startup, so the
            # session no longer contains an ambiguous accepted turn.
            return
        self._settle_gemini_external_turn(outcome_token)
        # Cancellation only ends our await; Gemini may already have accepted
        # the turn. The connection is the smallest scope that can prove no late
        # transcript/response from that turn can cross into its successor.
        self._fatal_error_occurred = True
        await self._close_gemini()

    async def _await_gemini_external_quarantine(self) -> None:
        """Join external-submit quarantine and reconnect before a new turn."""
        from . import _responses as _responses_facade

        quarantine_task = getattr(
            self,
            "_gemini_external_quarantine_task",
            None,
        )
        if quarantine_task is not None and quarantine_task is not _responses_facade.asyncio.current_task():
            try:
                await _responses_facade.asyncio.shield(quarantine_task)
            except Exception:
                # The retained SDK owner must close successfully before we
                # reconnect; retry it rather than replaying the old exception.
                await self._close_gemini()
            finally:
                if (quarantine_task.done() and getattr(self, "_gemini_external_quarantine_task", None) is quarantine_task):
                    self._gemini_external_quarantine_task = None
        if getattr(self, "_fatal_error_occurred", False) and getattr(self, "_gemini_session", None) is not None:
            await self._close_gemini()
        if getattr(self, "_gemini_session", None) is None:
            instructions = str(getattr(self, "instructions", "") or "")
            if instructions:
                await self.connect(
                    instructions,
                    native_audio=getattr(self, "_native_audio", True),
                )

    async def _cancel_gemini_proactive_submit(
        self,
        *,
        session_closing: bool = False,
        submit_task: Any = _GEMINI_PROACTIVE_TASK_UNSET,
    ) -> None:
        """Cancel and join the task parked in Gemini's proactive SDK send."""
        from . import _responses as _responses_facade

        if submit_task is _GEMINI_PROACTIVE_TASK_UNSET:
            submit_task = getattr(self, "_gemini_proactive_submit_task", None)
        if submit_task is None:
            return
        if submit_task is _responses_facade.asyncio.current_task():
            return
        if not submit_task.done():
            if session_closing:
                submit_task.cancel(_responses_facade._GEMINI_PROACTIVE_SESSION_CLOSE_CANCEL)
            else:
                submit_task.cancel()
            await _responses_facade.asyncio.gather(submit_task, return_exceptions=True)
        if getattr(self, "_gemini_proactive_submit_task", None) is submit_task:
            self._gemini_proactive_submit_task = None

    async def _await_gemini_proactive_quarantine(self) -> None:
        """Join stale Gemini proactive quarantine before opening a user turn."""
        from . import _responses as _responses_facade

        quarantine_task = getattr(self, "_gemini_proactive_quarantine_task", None)
        if (
            quarantine_task is None
            or quarantine_task is _responses_facade.asyncio.current_task()
        ):
            return
        current_task = _responses_facade.asyncio.current_task()
        cancelling_before = (
            current_task.cancelling() if current_task is not None else 0
        )
        try:
            await _responses_facade.asyncio.shield(quarantine_task)
        except _responses_facade.asyncio.CancelledError:
            if (
                current_task is None
                or current_task.cancelling() > cancelling_before
                or not quarantine_task.cancelled()
            ):
                raise
        finally:
            if (
                quarantine_task.done()
                and getattr(self, "_gemini_proactive_quarantine_task", None)
                is quarantine_task
            ):
                self._gemini_proactive_quarantine_task = None

        # A quarantine with no terminal lifecycle retires the old Gemini
        # session. Reconnect before admitting the user's turn so its transcript
        # cannot race the retired SDK context.
        if getattr(self, "_gemini_session", None) is None:
            instructions = str(getattr(self, "instructions", "") or "")
            if instructions:
                await self.connect(
                    instructions,
                    native_audio=getattr(self, "_native_audio", True),
                )

    async def _settle_tools_before_gemini_proactive(self) -> bool:
        """Let in-flight tool work finish first, within a bounded budget.

        The raw providers get this ordering for free: their proactive inject
        enqueues at priority 20 and a tool result at priority 5, so the
        arbiter always sends the result first and the two never race. Gemini
        has no arbiter on this path -- the inject is a direct
        ``send_client_content`` -- and Gemini treats client content as an
        interruption of the current generation, which is exactly how
        ``cancel_response`` implements barge-in for it. An unhindered inject
        can therefore abandon a function call whose side effect has already
        run, leaving the provider without its output.

        ``starts_user_turn=False`` does not cover this. That keeps the LOCAL
        tool scope alive so a result is not discarded on arrival; it cannot
        stop the provider from dropping the call.

        Bounded, and that is the whole design. The tool-turn gate this branch
        removed had no TTL and could block proactive messages forever; here a
        tool that outlives the budget loses its ordering guarantee, never the
        message. Returns whether everything settled -- for the log only.

        What happens to a call that outlives the budget is
        ``_abandon_tool_calls_for_gemini_proactive``: it is answered with an
        abandoned ``function_call_output`` and retired, so the conversation
        never keeps a ``function_call`` nobody replied to and a result landing
        afterwards is dropped instead of being injected into the proactive
        turn.
        """
        from . import _responses as _responses_facade

        interruption = getattr(self, "_gemini_tool_wait_interruption", None)

        def check_interruption():
            if interruption is not getattr(self, "_gemini_tool_wait_interruption", None):
                raise RuntimeError("Gemini proactive inject was superseded by an interruption")

        current = _responses_facade.asyncio.current_task()
        loop = _responses_facade.asyncio.get_running_loop()
        deadline = loop.time() + _responses_facade._GEMINI_PROACTIVE_TOOL_SETTLE_SECONDS
        poll_interval = self._TOOL_TASK_CANCEL_TIMEOUT_S
        while True:
            # Recomputed every round, not snapshotted once -- same shape as
            # the batch collector's own wait loop, and for the same reason. A
            # call the provider cancelled cannot answer any more: its result
            # is filtered out on arrival and the collector has already stopped
            # waiting for it. But the task object survives until the handler
            # exits, which a handler that swallows CancelledError never does,
            # so waiting for one spends this budget on nothing. Cancellations
            # arrive asynchronously, so a snapshot taken before the wait goes
            # stale the moment one lands inside it.
            retired = self._retired_tool_tasks()
            pending = tuple(
                task
                for task in getattr(self, "_tool_tasks", ())
                if not task.done() and task is not current and task not in retired
            )
            if not pending:
                return True
            remaining = deadline - loop.time()
            if remaining <= 0:
                _responses_facade.logger.warning(
                    "Gemini proactive inject proceeding with %d tool call(s) "
                    "still running after %.1fs; answering them as abandoned",
                    len(pending),
                    _responses_facade._GEMINI_PROACTIVE_TOOL_SETTLE_SECONDS,
                )
                await self._abandon_tool_calls_for_gemini_proactive(pending)
                check_interruption()
                return False
            await _responses_facade.asyncio.wait(
                pending,
                timeout=min(poll_interval, remaining),
                return_when=_responses_facade.asyncio.FIRST_COMPLETED,
            )
            check_interruption()
            poll_interval = min(
                poll_interval * 2, self._TOOL_BATCH_POLL_CEILING_S
            )

    async def _abandon_tool_calls_for_gemini_proactive(self, tasks) -> None:
        """Answer the calls the settle budget gave up on, before injecting.

        The inject that follows is an interruption -- that is how
        ``cancel_response`` implements Gemini barge-in -- so the generation
        that issued these calls is about to be discarded. Sent BEFORE the
        inject, while that generation is still the current one, so the
        outputs bind to the calls they answer rather than arriving inside the
        proactive turn.

        Owner-scoped end to end: ``_retire_tool_tasks_as_abandoned`` groups
        the replies by the owner each call was captured with, and
        ``_send_tool_result_gemini`` re-checks
        ``_tool_task_owner_is_current`` before it writes -- an abandoned-call
        reply must not be the one thing that crosses into a replacement
        connection.
        """
        from . import _responses as _responses_facade

        for owner, results in self._retire_tool_tasks_as_abandoned(tasks):
            if not results:
                continue
            # BOUNDED, and shielded so the bound only releases US. The settle
            # budget promises that the proactive message always gets out, and
            # this write goes to the same session that just proved it can be
            # slow: awaiting it outright would let a wedged session restore
            # the unbounded tool-turn gate #2837 removed. Shielded rather than
            # cancelled because the reply is still worth delivering late -- it
            # just no longer gets to hold the notification.
            send = self._create_tool_task(
                self._send_tool_result_gemini(
                    results,
                    provider_session=owner.provider_session,
                    owner=owner,
                )
            )
            try:
                await _responses_facade.asyncio.wait_for(
                    _responses_facade.asyncio.shield(send),
                    timeout=self._TOOL_TASK_CANCEL_TIMEOUT_S,
                )
            except _responses_facade.asyncio.TimeoutError:
                # Tracked as a tool task, so it is still awaited on close and
                # its failure is still logged -- it simply no longer holds the
                # notification.
                _responses_facade.logger.warning(
                    "Gemini abandoned-call reply is still in flight after "
                    "%.1fs; proceeding with the proactive inject",
                    self._TOOL_TASK_CANCEL_TIMEOUT_S,
                )

    def _settle_gemini_proactive_inject(
        self,
        *,
        error_msg: Optional[str] = None,
        notify: bool = True,
        expected_connection_generation: int | None = None,
        expected_provider_session: Any = None,
        expected_outcome_token: str | None = None,
    ) -> None:
        """Settle the one pending Gemini proactive turn at its lifecycle edge."""
        from . import _responses as _responses_facade
        outcome = getattr(self, "_gemini_proactive_outcome", None)
        if outcome is None:
            return
        token, on_rejected, on_completed = outcome
        if expected_connection_generation is not None:
            if token != expected_outcome_token:
                return
            expected_owner = (
                expected_connection_generation,
                expected_provider_session,
                expected_outcome_token,
            )
            owner = getattr(self, "_gemini_proactive_outcome_owner", None)
            if owner is None or owner[:3] != expected_owner:
                return
        self._gemini_proactive_outcome = None
        quarantine_task = getattr(self, "_gemini_proactive_quarantine_task", None)
        if (
            quarantine_task is not None
            and quarantine_task is not _responses_facade.asyncio.current_task()
            and not quarantine_task.done()
        ):
            quarantine_task.cancel()
        if (
            quarantine_task is not None
            and quarantine_task is not _responses_facade.asyncio.current_task()
            and quarantine_task.done()
        ):
            self._gemini_proactive_quarantine_task = None
        self._gemini_proactive_outcome_owner = None
        if getattr(self, "_proactive_inject_outcome_token", None) == token:
            self._proactive_inject_outcome_token = None
            self._proactive_inject_awaiting_outcome = False
        if not notify:
            return
        try:
            if error_msg is not None:
                if on_rejected is not None:
                    on_rejected(error_msg)
            elif on_completed is not None:
                on_completed()
        except Exception as cb_exc:
            _responses_facade.logger.warning("Gemini proactive outcome handler raised: %s", cb_exc)

    async def _expire_gemini_proactive_outcome(
        self,
        token: str,
        ttl: float,
    ) -> None:
        """Fail closed if Gemini never emits turn_complete/interrupted."""
        from . import _responses as _responses_facade
        try:
            await _responses_facade.asyncio.sleep(ttl)
        except _responses_facade.asyncio.CancelledError:
            return
        outcome = getattr(self, "_gemini_proactive_outcome", None)
        if outcome is not None and outcome[0] == token:
            await self._interrupt_and_quarantine_gemini_proactive_outcome(
                token,
                error_msg="Gemini proactive response lifecycle timed out",
            )

    async def _interrupt_and_quarantine_gemini_proactive_outcome(
        self,
        token: str,
        *,
        error_msg: str,
    ) -> None:
        """Interrupt an unscoped Gemini turn and retain its token until safe."""
        from . import _responses as _responses_facade

        outcome = getattr(self, "_gemini_proactive_outcome", None)
        if outcome is None or outcome[0] != token:
            return
        owner = getattr(self, "_gemini_proactive_outcome_owner", None)
        if owner is None or owner[2] != token:
            return
        connection_generation, provider_session, _, context = owner[:4]
        owner_scope = owner[4] if len(owner) > 4 else None
        # Gemini lifecycle events are not tagged with a response id. Do not
        # release this token while the original generation can still emit a
        # late terminal: that terminal could otherwise settle a newer retry.
        def scope_still_ours() -> bool:
            # The connection and the session both survive a new user turn, so
            # neither tells one apart. Only the tool scope moves.
            return owner_scope is None or owner_scope == getattr(
                self, "_tool_scope_generation", 0
            )

        def retire_without_touching_the_live_turn() -> None:
            # BOTH halves of this quarantine act on whatever is generating
            # now: client_content interrupts it, and the retirement below
            # marks the session fatal and closes it. Once a real user turn
            # owns the generation, either one takes THEIR response down, so
            # neither may run -- this inject has no claim left. Settling is
            # still correct and still safe: the outcome fences added for
            # replacement connections already stop a late terminal from the
            # abandoned turn settling anyone else's retry.
            _responses_facade.logger.info(
                "Gemini proactive quarantine retired without interrupting: a "
                "new user turn owns the generation now"
            )
            self._settle_gemini_proactive_inject(
                error_msg=error_msg,
                expected_connection_generation=connection_generation,
                expected_provider_session=provider_session,
                expected_outcome_token=token,
            )

        if not scope_still_ours():
            retire_without_touching_the_live_turn()
            return
        try:
            await provider_session.send_client_content(
                turns=None,
                turn_complete=False,
            )
        except Exception as exc:
            _responses_facade.logger.warning(
                "Gemini proactive interrupt failed while quarantining outcome: %s",
                exc,
            )
        await _responses_facade.asyncio.sleep(_responses_facade._GEMINI_PROACTIVE_CANCEL_GRACE_SECONDS)
        if not scope_still_ours():
            # Re-checked: the grace period is exactly long enough for a user
            # to start talking.
            retire_without_touching_the_live_turn()
            return
        live_owner = getattr(self, "_gemini_proactive_outcome_owner", None)
        still_current_connection = bool(
            connection_generation == self._connection_generation
            and provider_session is self._gemini_session
        )
        if live_owner is None:
            # SETTLED, not merely superseded -- and the two are different
            # owners of the teardown. Every other settler (an ordinary close,
            # the receive-loop teardown, a normal turn_complete) either owns
            # the context it closed or has no context to close, so exiting the
            # captured one here would be a second __aexit__ on a one-shot SDK
            # context that already left the close registry. Deliberately NOT
            # gated on connection currency: an ordinary close finishing during
            # the grace sleep also drops _gemini_session, which makes the
            # connection read false and used to let this fall straight through.
            return
        if still_current_connection and live_owner[:3] != owner[:3]:
            # SUPERSEDED on the live connection: a newer outcome took over and
            # owns what follows. A replacement CONNECTION is the opposite case
            # and must not return -- nobody else will exit the context this
            # quarantine captured.
            return

        # No terminal followed the interrupt. Retire the whole Gemini session
        # before releasing the token so no event from the abandoned turn can
        # cross-talk with a future reconnect/retry.
        if still_current_connection:
            self._fatal_error_occurred = True
        try:
            if still_current_connection:
                await self._close_gemini()
            else:
                await self._close_gemini_context(context, provider_session)
        except Exception as exc:
            _responses_facade.logger.warning(
                "Gemini proactive quarantine close failed: %s",
                exc,
            )
        self._settle_gemini_proactive_inject(
            error_msg=error_msg,
            expected_connection_generation=connection_generation,
            expected_provider_session=provider_session,
            expected_outcome_token=token,
        )
