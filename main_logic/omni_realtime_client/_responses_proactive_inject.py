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
"""Proactive text injection and server-rejection routing across transports.

Internal mixin composed by ``main_logic.omni_realtime_client._responses``.
Patchable symbols on ``_responses`` (including ``asyncio``, ``logger``,
``uuid``, ``new_client_item_id``, ``_GEMINI_PROACTIVE_SESSION_CLOSE_CANCEL``,
and ``_PROACTIVE_TICKET_CANCEL_OBSERVE_TIMEOUT_SECONDS``) are resolved lazily
via function-local ``from . import _responses as _responses_facade`` imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Dict, Optional

if TYPE_CHECKING:
    from ._response_arbiter import ResponseTicket


class _ResponseProactiveInjectMixin:
    async def inject_text_and_request_response(
        self,
        text: str,
        *,
        events_before_text: tuple[Dict[str, Any], ...] = (),
        on_rejected: Optional[Callable[[str], None]] = None,
        on_completed: Optional[Callable[[], None]] = None,
        admission_check: Optional[Callable[[], bool]] = None,
    ) -> Optional[ResponseTicket]:
        """Inject a user-role text item and explicitly trigger a response.

        ``admission_check`` is evaluated again before each queued event is
        handed to the transport (Gemini: before the tool wait and before the
        SDK send). Refused before the first event, nothing is sent and the
        call fails. Refused after an earlier event of the batch was already
        written, the arbiter stops the batch and attempts a compensating
        delete of the committed item; that item did reach the provider.

        Used by the voice-mode proactive path (agent task callbacks /
        plugin push_message ai_behavior="respond") to surface a rendered
        instruction to the realtime model and have it speak the result
        immediately — without waiting for the next user turn (which is what
        the hot-swap pending_extra_replies channel does).

        Caller is responsible for gating against active-response races
        (see ``is_active_response``) — the realtime API only allows one
        in-flight response at a time and will reject a second
        ``response.create`` with ``response_already_active``.

        Server-side rejection (e.g. VAD races in between the caller's gate
        check and our ``response.create``) does not raise here because the
        server delivers it asynchronously via an ``error`` event. Pass
        ``on_rejected=cb(error_msg)`` to receive that rejection — the
        message loop will invoke it when ``error.event_id`` matches the
        client-side id we stamp on ``response.create``. The caller can use
        it to put the optimistically-pruned cb back in the queue.
        ``on_completed`` is fired only when this request's arbiter ticket
        reaches ``response.done``. It is deliberately not tied to the next
        global terminal event: another queued or active response may finish
        before this request is even dispatched.

        Returns the exact arbiter ticket for WebSocket providers so callers
        can target cancellation to this request. Gemini and empty-text paths
        return ``None``.

        Provider dispatch (all realtime providers supported — symmetric with
        ``create_response``):
          - **OpenAI / GLM / Step / free / GPT / Qwen / Grok**:
            ``conversation.item.create`` (role=user, input_text) +
            ``response.create``. Uses user role rather than system to avoid
            permanent drift of session instruction context — the rendered
            body already self-identifies as a system notification via its
            localized header wrapper. (Qwen included: the
            Aliyun doc claiming function_call_output-only is stale for
            qwen3.5-omni-flash-realtime; verified live.)
          - **Gemini Live**: ``send_client_content(turn_complete=True)`` via
            the shared ``_gemini_send_user_turn`` helper — Gemini's idiomatic
            inject+trigger. Synchronous send failures raise; successful sends
            remain pending until ``turn_complete`` or ``interrupted``.
        """
        from . import _responses as _responses_facade
        if self._fatal_error_occurred:
            raise RuntimeError("realtime session has fatal_error_occurred set")
        if not text or not text.strip():
            return None

        if getattr(self, "_is_gemini_duplex", False) is True:
            raise NotImplementedError("Gemini Duplex does not accept proactive text")
        if getattr(self, "_is_openai_live", False) is True:
            if on_completed is not None:
                raise NotImplementedError("Live does not provide per-response completion")
            connection = self.ws

            def still_owned():
                return self.ws is connection and (
                    admission_check is None or admission_check()
                )

            # RuntimeError keeps both queue entries for the host's retry.
            # Live has no response.done. Require actual output after acceptance.
            if (events_before_text or connection is None or self.is_active_response()
                    or not await connection.updates.announce(text, still_owned)):
                raise RuntimeError("Live notification has no confirmed output")
            return None

        if self._is_gemini:
            # Symmetric with create_response → _create_response_gemini.
            # send_client_content(turn_complete=True) injects a user turn and
            # triggers a response. Delivery remains pending until Gemini's
            # turn_complete/interrupted lifecycle settles this exact inject;
            # SDK-send success alone is not response completion.
            if self._gemini_session is None:
                raise RuntimeError("Gemini session not available for proactive inject")
            gemini_text_parts: list[str] = []
            for event in events_before_text:
                if event.get("type") != "conversation.item.create":
                    raise ValueError("Gemini proactive prefix must be a text item")
                item = event.get("item")
                if not isinstance(item, dict) or item.get("role") != "user":
                    raise ValueError("Gemini proactive prefix must use user role")
                content = item.get("content")
                if not isinstance(content, list):
                    raise ValueError("Gemini proactive prefix content must be a list")
                for part in content:
                    if not isinstance(part, dict) or part.get("type") != "input_text":
                        raise ValueError("Gemini proactive prefix must contain input_text")
                    prefix_text = str(part.get("text") or "").strip()
                    if prefix_text:
                        gemini_text_parts.append(prefix_text)
            gemini_text_parts.append(text.strip())
            gemini_text = "\n".join(gemini_text_parts)
            proactive_session = self._gemini_session
            proactive_scope = getattr(self, "_tool_scope_generation", 0)
            if admission_check is not None and not admission_check():
                # Checked before the tool wait too: settling may give up on a
                # running tool, which is wasted if this inject is then refused.
                raise RuntimeError("Gemini proactive inject admission rejected")
            await self._settle_tools_before_gemini_proactive()
            if self._gemini_session is not proactive_session:
                # The settle is an await: a teardown OR a replacement session
                # can land inside it, and this inject belongs to neither.
                raise RuntimeError("Gemini session not available for proactive inject")
            if admission_check is not None and not admission_check():
                raise RuntimeError("Gemini proactive inject admission rejected")
            if proactive_scope != getattr(self, "_tool_scope_generation", 0):
                # A real user turn began while we waited. Sending now would put
                # this notification inside their turn, and Gemini treats client
                # content as an interruption of the current generation -- the
                # exact failure the wait exists to avoid, just aimed at the user
                # instead of at a tool. The caller keeps the callback queued and
                # retries it on the next idle hook, so nothing is lost.
                #
                # Deliberately NOT also gated on is_active_response(): waiting
                # for tools makes a model response DURING the wait the normal
                # case (the tool returned and generation continued), and
                # rejecting on that would silently drop proactive messages on
                # the healthy path. Guarding an active response is documented
                # as the caller's job.
                raise RuntimeError(
                    "Gemini proactive inject was superseded by a new user turn"
                )
            outcome_token = f"gemini_inject_{_responses_facade.uuid.uuid4().hex}"
            # getattr, not attribute access: several focused tests build the
            # client via __new__ and this read is now unconditional, where the
            # owner tuple below only ran when a callback was supplied.
            proactive_generation = getattr(self, "_connection_generation", 0)
            if on_rejected is not None or on_completed is not None:
                if getattr(self, "_gemini_proactive_outcome", None) is not None:
                    raise RuntimeError("another Gemini proactive inject is pending")
                self._gemini_proactive_outcome = (
                    outcome_token,
                    on_rejected,
                    on_completed,
                )
                self._gemini_proactive_outcome_owner = (
                    proactive_generation,
                    proactive_session,
                    outcome_token,
                    self._gemini_context_manager,
                    # The connection and the session both survive a new user
                    # turn, so neither can tell one apart. Only the tool scope
                    # moves -- and this inject stops owning the Gemini
                    # generation the moment it does.
                    proactive_scope,
                )
                self._proactive_inject_outcome_token = outcome_token
                self._proactive_inject_awaiting_outcome = True
                # The id this inject speaks under: the toolkit refuses calls of it,
                # and of its continuations, after the outcome window closes too.
                self._proactive_inject_turn_id = self._read_host_turn_id()
            submit_task = _responses_facade.asyncio.current_task()
            existing_submit_task = getattr(
                self,
                "_gemini_proactive_submit_task",
                None,
            )
            existing_submit_session = getattr(
                self,
                "_gemini_proactive_submit_session",
                None,
            )
            if (
                existing_submit_task is not None
                and existing_submit_task is not submit_task
                and not existing_submit_task.done()
                # Narrow by session, same criterion as outcome owner above. Sends interleave only on
                # **the same** SDK session; one stuck on a retired session must not block
                # replacement connection's injection. _on_connection_attached retires its earlier
                # outcome for exactly this reason; blocking here still forces replacement to wait for 60s
                # expiry or quarantine completion before proactive speech. Teardown
                # (_cancel_gemini_submit_tasks) cancels the retired send without leaks.
                and existing_submit_session is proactive_session
            ):
                outcome = getattr(self, "_gemini_proactive_outcome", None)
                if outcome is not None and outcome[0] == outcome_token:
                    self._settle_gemini_proactive_inject(notify=False)
                raise RuntimeError("another Gemini proactive SDK send is pending")
            self._gemini_proactive_submit_task = submit_task
            self._gemini_proactive_submit_session = proactive_session
            try:
                await self._gemini_send_user_turn(
                    gemini_text,
                    starts_user_turn=False,
                )
            except _responses_facade.asyncio.CancelledError as exc:
                outcome = getattr(self, "_gemini_proactive_outcome", None)
                if outcome is not None and outcome[0] == outcome_token:
                    if (
                        exc.args
                        and exc.args[0]
                        == _responses_facade._GEMINI_PROACTIVE_SESSION_CLOSE_CANCEL
                    ):
                        # The owning SDK session is being retired immediately;
                        # no delayed quarantine may survive this close and later
                        # seize a replacement connection.
                        self._settle_gemini_proactive_inject(notify=False)
                    else:
                        # Cancellation can arrive after the SDK accepted the
                        # unscoped turn but before its await resumes. Suppress
                        # callbacks and quarantine until a terminal (or session
                        # retirement) makes retry correlation safe again.
                        self._gemini_proactive_outcome = (
                            outcome_token,
                            None,
                            None,
                        )
                        quarantine_task = self._fire_task(
                            self._interrupt_and_quarantine_gemini_proactive_outcome(
                                outcome_token,
                                error_msg="Gemini proactive SDK send was cancelled",
                            )
                        )
                        self._gemini_proactive_quarantine_task = quarantine_task
                raise
            except Exception:
                # Owner-scoped, like the CancelledError branch above. This send
                # can fail AFTER a replacement attached and registered its own
                # outcome, and an unconditional settle would clear the
                # SUCCESSOR's -- its caller would then never see a completion
                # or rejection and would wait out its full timeout.
                self._settle_gemini_proactive_inject(
                    notify=False,
                    expected_connection_generation=proactive_generation,
                    expected_provider_session=proactive_session,
                    expected_outcome_token=outcome_token,
                )
                raise
            finally:
                if (
                    getattr(self, "_gemini_proactive_submit_task", None)
                    is submit_task
                ):
                    self._gemini_proactive_submit_task = None
                    self._gemini_proactive_submit_session = None
            if on_rejected is not None or on_completed is not None:
                self._fire_task(
                    self._expire_gemini_proactive_outcome(outcome_token, 60.0)
                )
            return None
        # Qwen follows the WebSocket path documented above. Its older
        # function_call_output-only documentation is stale; do not restore a
        # Qwen exclusion without rechecking the live API.
        if self.ws is None:
            raise RuntimeError("realtime websocket is not connected")

        # Role choice: ``user`` (not ``system``).
        # OpenAI Realtime persists conversation items as part of session
        # history. ``role="system"`` items are treated as high-priority
        # instructions that influence every subsequent turn — accumulating
        # several proactive callbacks under system role causes prompt
        # drift (model starts repeating meta-behavior or interpreting
        # stale callback text as standing orders for unrelated turns).
        # ``role="user"`` keeps the inject in dialog-weight context, and
        # ``_build_callback_instruction`` already wraps the body in a
        # ``======[系统通知] ...======`` header that makes the model
        # treat it as a one-shot system notification rather than user
        # speech. Matches the existing ``create_response`` precedent.
        # Stamp stable client event_ids on BOTH events so the server's
        # ``error.event_id`` can be matched back to this specific request
        # whichever event it rejects (the item itself, or the
        # ``response.create`` — e.g. ``response_already_active`` from a VAD
        # race). ``send_event()`` would otherwise overwrite a missing
        # event_id with its own timestamp-based string — fine for routing but
        # useless for rejection matching since the caller has no view of it.
        # A single ``_reject_once`` wrapper fires ``on_rejected`` at most once
        # even if both event_ids somehow error, and unregisters both handlers.
        item_event_id = f"event_inject_item_{_responses_facade.uuid.uuid4().hex}"
        create_event_id = f"event_inject_resp_{_responses_facade.uuid.uuid4().hex}"
        outcome_token = create_event_id
        item_id = _responses_facade.new_client_item_id()
        expected_item_id = item_id

        def _close_outcome_window() -> None:
            if (
                getattr(self, "_proactive_inject_outcome_token", None)
                == outcome_token
            ):
                self._proactive_inject_outcome_token = None
                self._proactive_inject_awaiting_outcome = False

        if on_rejected is not None or on_completed is not None:
            _fired = False

            def _remove_outcome_handlers() -> None:
                self._inject_rejection_handlers.pop(item_event_id, None)
                self._inject_rejection_handlers.pop(create_event_id, None)

            def _reject_once(error_msg: str) -> None:
                nonlocal _fired
                # Unregister both regardless so neither lingers.
                _remove_outcome_handlers()
                if _fired:
                    return
                _fired = True
                _close_outcome_window()
                if on_rejected is not None:
                    on_rejected(error_msg)

            def _complete_once() -> None:
                nonlocal _fired
                _remove_outcome_handlers()
                if _fired:
                    return
                _fired = True
                _close_outcome_window()
                if on_completed is not None:
                    on_completed()

            if on_rejected is not None:
                self._inject_rejection_handlers[item_event_id] = _reject_once
                self._inject_rejection_handlers[create_event_id] = _reject_once
            # The realtime API echoes our event_id on ``error`` but not on
            # ``response.created``. Completion is therefore observed from the
            # exact arbiter ticket below, never by sweeping callbacks on an
            # unrelated global ``response.done``.
            self._fire_task(
                self._expire_inject_rejection_handler(
                    item_event_id,
                    60.0,
                    outcome_token,
                )
            )
            self._fire_task(
                self._expire_inject_rejection_handler(
                    create_event_id,
                    60.0,
                    outcome_token,
                )
            )
            # Open the no-id content-fallback window for THIS inject. Closed
            # when its own arbiter ticket completes or is rejected.
            self._proactive_inject_outcome_token = outcome_token
            self._proactive_inject_awaiting_outcome = True
            # The id this inject speaks under: the toolkit refuses calls of it,
            # and of its continuations, after the outcome window closes too.
            self._proactive_inject_turn_id = self._read_host_turn_id()

        item_event: Dict[str, Any] = {
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": text,
                    }
                ],
            },
        }
        if expected_item_id is not None:
            item_event["item"]["id"] = item_id
        item_event["event_id"] = item_event_id

        # send_event() silently returns when ws drops to None or fatal flag
        # flips mid-flight (it does not raise). Without the post-send checks,
        # a connection lost in the brief await window between the entry guard
        # and the actual send would look like a successful inject — caller
        # would prune the cb but nothing reached the model. Re-check after
        # each send and raise so the caller's exception branch keeps the cb
        # for retry. On any synchronous send failure, drop both rejection
        # handlers so the caller's ``except`` path is the single source of
        # truth and a late error event can't double-fire the re-queue.
        arbiter = self._ensure_response_arbiter()
        ticket: Optional[ResponseTicket] = None
        try:
            create_event: Dict[str, Any] = {"type": "response.create"}
            create_event["event_id"] = create_event_id
            ticket = await arbiter.enqueue(
                source="proactive",
                events_before_response=(*events_before_text, item_event),
                response_event=create_event,
                ack_expected=True,
                expected_item_id=expected_item_id,
                expected_item_role="user",
                priority=20,
                admission_check=admission_check,
            )
            await _responses_facade.asyncio.shield(ticket.sent)
            if self._fatal_error_occurred or self.ws is None:
                raise RuntimeError(
                    "realtime connection lost after proactive response.create"
                )

            if on_rejected is not None or on_completed is not None:
                async def _observe_ticket_outcome() -> None:
                    try:
                        await _responses_facade.asyncio.shield(ticket.done)
                    except Exception as exc:
                        _reject_once(str(exc))
                    else:
                        _complete_once()

                self._fire_task(_observe_ticket_outcome())
        except _responses_facade.asyncio.CancelledError:
            ticket_completed = False
            if ticket is not None:
                try:
                    cancellation_requested = await _responses_facade.asyncio.shield(
                        arbiter.cancel_ticket(ticket)
                    )
                except Exception as cancel_exc:
                    _responses_facade.logger.warning(
                        "proactive inject cancellation cleanup failed: %s",
                        cancel_exc,
                    )
                else:
                    if not cancellation_requested:
                        try:
                            await _responses_facade.asyncio.wait_for(
                                _responses_facade.asyncio.shield(ticket.done),
                                timeout=(
                                    _responses_facade._PROACTIVE_TICKET_CANCEL_OBSERVE_TIMEOUT_SECONDS
                                ),
                            )
                        except (_responses_facade.asyncio.CancelledError, _responses_facade.asyncio.TimeoutError):
                            pass
                        except Exception:
                            pass
                        else:
                            ticket_completed = True
                            if (
                                on_rejected is not None
                                or on_completed is not None
                            ):
                                _complete_once()
            if not ticket_completed:
                self._inject_rejection_handlers.pop(item_event_id, None)
                self._inject_rejection_handlers.pop(create_event_id, None)
                _close_outcome_window()
            raise
        except Exception:
            self._inject_rejection_handlers.pop(item_event_id, None)
            self._inject_rejection_handlers.pop(create_event_id, None)
            _close_outcome_window()
            raise
        return ticket

    async def _expire_inject_rejection_handler(
        self,
        event_id: str,
        ttl: float,
        token: Optional[str] = None,
    ) -> None:
        """TTL backstop for a ticket whose terminal lifecycle never arrives."""
        from . import _responses as _responses_facade
        try:
            await _responses_facade.asyncio.sleep(ttl)
        except _responses_facade.asyncio.CancelledError:
            return
        if token is None:
            # Standalone image rejection handlers share this TTL helper but
            # do not own the proactive response-outcome gate.
            self._inject_rejection_handlers.pop(event_id, None)
            return
        if self._proactive_inject_outcome_token != token:
            return
        self._inject_rejection_handlers.pop(event_id, None)
        if not self._inject_rejection_handlers:
            self._proactive_inject_awaiting_outcome = False
            self._proactive_inject_outcome_token = None

    @staticmethod
    def _looks_like_response_conflict(error_msg: str) -> bool:
        """Heuristic: does this ``error`` message look like the server
        rejecting a ``response.create`` because a response is already active?

        That ``response_already_active`` class is the ONLY async rejection a
        proactive inject can provoke (our inject is the only client-issued
        ``response.create`` on the voice path). Matching its content lets us
        route the rejection even when the provider's error doesn't echo our
        client ``event_id``. Kept deliberately broad across phrasings /
        providers but still scoped to response-conflict wording so unrelated
        errors (auth / quota / 503 / idle-timeout) don't trip it."""
        low = error_msg.lower()
        if "response_already_active" in low:
            return True
        return "response" in low and any(
            k in low for k in ("already", "active", "in progress", "in_progress", "exists", "ongoing")
        )

    def _route_inject_rejection(self, err_event_id, error_msg: str) -> None:
        """Deliver a server rejection to the matching proactive-inject
        ``on_rejected`` handler so the caller re-enqueues the cb.

        Two correlation paths:
          1. **By id (precise)** — OpenAI Realtime (and any provider that
             echoes the offending client ``event_id``): pop and fire the exact
             handler.
          2. **By content (fallback)** — ONLY when the provider omits a
             client-correlation id entirely (``err_event_id`` falsy): if the
             error looks like a response-conflict
             (``_looks_like_response_conflict``), fire only the handler keyed
             by the current proactive outcome token. Standalone callback-image
             handlers may remain in the shared map after an earlier successful
             text turn and must never be swept by a later no-id conflict.

        Critically, the content fallback is gated on ``err_event_id`` being
        absent. If the error DOES carry a client event_id that simply isn't
        ours, the rejection belongs to a different ``response.create`` (e.g.
        ``create_response`` hot-swap priming / tool-result continuation /
        ``signal_user_activity_end`` — all of which get a timestamp event_id
        from ``send_event``'s setdefault), NOT our inject. Firing our handlers
        on those would re-enqueue callbacks the model actually accepted →
        duplicate announcements. So a present-but-non-matching id means "not
        ours; do nothing"."""
        from . import _responses as _responses_facade
        if not self._inject_rejection_handlers:
            return

        def _fire(handler) -> None:
            try:
                handler(error_msg)
            except Exception as cb_exc:
                _responses_facade.logger.warning("proactive inject rejection handler raised: %s", cb_exc)

        if err_event_id:
            # Id present: fire ONLY on an exact match. A non-matching id
            # belongs to some other request's rejection — not ours.
            handler = self._inject_rejection_handlers.pop(err_event_id, None)
            if handler is not None:
                # Outcome-bound handlers close their own token window.
                # Standalone image handlers do not own that shared gate and
                # must not clear a newer text inject's state.
                _fire(handler)
            return

        # No client-correlation id at all — fall back to content matching,
        # but ONLY while a proactive inject is genuinely awaiting its outcome
        # (one-shot window). This excludes a no-id response-conflict raised by
        # a DIFFERENT response.create sender (create_response / tool-result /
        # signal_user_activity_end) from hitting a lingering, already-succeeded
        # proactive handler.
        if (
            self._proactive_inject_awaiting_outcome
            and self._looks_like_response_conflict(error_msg)
        ):
            outcome_event_id = getattr(
                self,
                "_proactive_inject_outcome_token",
                None,
            )
            handler = (
                self._inject_rejection_handlers.pop(outcome_event_id, None)
                if outcome_event_id
                else None
            )
            if handler is not None:
                self._proactive_inject_awaiting_outcome = False
                _fire(handler)
