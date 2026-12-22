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
"""Response lifecycle, turn submission, and proactive orchestration for ``OmniRealtimeClient``.

Domain methods are split across internal mixins
(``_responses_external_turns``, ``_responses_gemini_quarantine``,
``_responses_proactive_inject``, ``_responses_proactive_ephemeral``)
composed into ``_ResponseMixin``. Extracted mixins resolve patchable module
symbols lazily via function-local
``from . import _responses as _responses_facade`` imports (including
``asyncio``, ``base64``, ``json``, ``logger``, ``time``, ``uuid``,
``new_client_item_id``, ``OMNI_WS_FRAME_LIMIT_BYTES``,
``MAX_MULTIMODAL_TURN_IMAGES``, ``TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES``,
``fit_images_to_turn_budget``, ``GEMINI_TURN_IMAGE_MIME``,
``_IMAGE_ANALYSIS_PENDING_DESCRIPTION``,
``_PROACTIVE_INJECT_DELIVERY_TIMEOUT_SECONDS``,
``_PROACTIVE_TICKET_CANCEL_OBSERVE_TIMEOUT_SECONDS``,
``_GEMINI_PROACTIVE_CANCEL_GRACE_SECONDS``,
``_GEMINI_PROACTIVE_TOOL_SETTLE_SECONDS``,
``_GEMINI_PROACTIVE_SESSION_CLOSE_CANCEL``,
``_proactive_text_instruction``, ``MultimodalTurnDelivery``, and
``VisualDeliveryMode``) so monkeypatches and logger handlers attached to
``main_logic.omni_realtime_client._responses`` remain effective without
creating circular top-level imports.
"""

from ._shared import (  # noqa: F401 - facade compatibility exports
    _IMAGE_ANALYSIS_PENDING_DESCRIPTION,
    Any,
    Callable,
    Dict,
    GEMINI_TURN_IMAGE_MIME,
    OMNI_WS_FRAME_LIMIT_BYTES,
    Optional,
    VisualDeliveryMode,
    asyncio,
    base64,
    json,
    logger,
    new_client_item_id,
    response_arbiter_fail_open_enabled,
    time,
    uuid,
)

from typing import Sequence  # noqa: F401 - facade compatibility export

from config import MAX_MULTIMODAL_TURN_IMAGES  # noqa: F401 - facade compatibility export
from main_logic.proactive_delivery import (  # noqa: F401 - facade compatibility exports
    TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES,
    fit_images_to_turn_budget,
)
from config.prompts.prompts_proactive import (
    REALTIME_PROACTIVE_GENERAL_TRIGGER_PROMPTS,
    REALTIME_PROACTIVE_VISION_TRIGGER_PROMPTS,
    normalize_proactive_prompt_locale,
)
from config.prompts.prompts_sys import _loc

from ._response_arbiter import (  # noqa: F401 - facade compatibility exports
    RealtimeResponseArbiter,
    ResponseTicket,
)
from ._protocol_capabilities import (
    MultimodalTurnDelivery,
    STRICT_REALTIME_PROTOCOL_CAPABILITIES,
)
from ._transport_contract import resolve_realtime_transport_adapter
from ._responses_external_turns import _ResponseExternalTurnsMixin
from ._responses_gemini_quarantine import (
    _GEMINI_PROACTIVE_TASK_UNSET as _GEMINI_PROACTIVE_TASK_UNSET,
    _ResponseGeminiQuarantineMixin,
)
from ._responses_proactive_ephemeral import _ResponseProactiveEphemeralMixin
from ._responses_proactive_inject import _ResponseProactiveInjectMixin


# A missing response.done must fail conservatively instead of acknowledging a
# delivery that the provider may still reject. Normal proactive responses
# finish well inside this backstop; it primarily prevents a dead connection
# from leaving the scheduler request open forever.
_PROACTIVE_INJECT_DELIVERY_TIMEOUT_SECONDS = 30.0
_GEMINI_PROACTIVE_CANCEL_GRACE_SECONDS = 3.0
# How long a Gemini proactive inject waits for in-flight tool work to settle.
# BOUNDED on purpose -- see ``_settle_tools_before_gemini_proactive``. Reuses
# the cancel grace budget rather than inventing a second number.
_GEMINI_PROACTIVE_TOOL_SETTLE_SECONDS = 3.0
_PROACTIVE_TICKET_CANCEL_OBSERVE_TIMEOUT_SECONDS = 0.5
_GEMINI_PROACTIVE_SESSION_CLOSE_CANCEL = "Gemini session is closing"


def _proactive_text_instruction(language: str, *, has_vision: bool) -> str:
    lang = normalize_proactive_prompt_locale(language or "en")
    return _loc(
        REALTIME_PROACTIVE_VISION_TRIGGER_PROMPTS if has_vision else REALTIME_PROACTIVE_GENERAL_TRIGGER_PROMPTS, lang,
    )


class _ResponseMixin(
    _ResponseExternalTurnsMixin,
    _ResponseGeminiQuarantineMixin,
    _ResponseProactiveInjectMixin,
    _ResponseProactiveEphemeralMixin,
):
    def get_conversation_turn_type(self) -> str:
        """Classify delivered content by its provider response ownership."""
        if getattr(self, "_is_gemini", False):
            owner = getattr(self, "_gemini_proactive_outcome_owner", None)
            proactive = bool(
                owner is not None
                and len(owner) > 4
                and owner[0] == getattr(self, "_connection_generation", None)
                and owner[1] is getattr(self, "_gemini_session", None)
                and owner[2] == getattr(self, "_proactive_inject_outcome_token", None)
                and owner[4] == getattr(self, "_tool_scope_generation", 0)
            )
        else:
            # Captured when accepted start evidence opens the response. It
            # survives terminal bookkeeping before a final transcript flush.
            proactive = getattr(self, "_current_response_source", None) == "proactive"
        return "proactive_reply" if proactive else "assistant_message"

    def _ensure_response_arbiter(self) -> RealtimeResponseArbiter:
        arbiter = getattr(self, "_response_arbiter", None)
        if arbiter is None:
            from ._transport import _TransportMixin

            trace_enabled = bool(getattr(self, "_wire_trace_enabled", False))
            wire_trace = getattr(self, "_wire_trace", None)
            # Lightweight hosts can inject a single-argument sender.
            guarded = getattr(self.send_event, "__func__", None) is _TransportMixin.send_event
            arbiter = RealtimeResponseArbiter(
                self.send_event,
                guarded_send_event=self.send_event if guarded else None,
                abort_transport=getattr(self, "_abort_failed_transport", None),
                fail_open=response_arbiter_fail_open_enabled(),
                on_stuck_release=getattr(self, "_on_arbiter_stuck_release", None),
                protocol_capabilities=getattr(
                    self,
                    "_realtime_protocol_capabilities",
                    STRICT_REALTIME_PROTOCOL_CAPABILITIES,
                ),
                trace=trace_enabled,
                trace_tag=getattr(wire_trace, "client_tag", None),
                trace_generation=(
                    (lambda: getattr(self, "_connection_generation", None))
                    if trace_enabled
                    else None
                ),
            )
            self._response_arbiter = arbiter
        return arbiter

    def _ensure_prime_context_lock(self) -> asyncio.Lock:
        lock = getattr(self, "_prime_context_lock", None)
        if lock is None:
            self._prime_context_lock = lock = asyncio.Lock()
        return lock

    async def prime_context(
        self, text: str, skipped: bool = False, *, passive_guard=None
    ) -> None:
        """Inject context during hot-swap.

        Behaviour depends on the skipped parameter and the provider:

        - GPT-Live: both silent and spoken primes wait for each server
          receipt. Acceptance does not prove playback. Neither changes instructions.
        - ``skipped=True`` (or Qwen): appended to the system instructions
          via ``session.update``, without triggering a model response.
        - ``skipped=False`` (GPT/GLM/Step): injects a one-shot user message
          via ``create_response`` and triggers a model response (used for
          proactively reporting task results). Note: this path does not
          write to session instructions; the text is transient — do not
          change it to persist into instructions.
        - Gemini Live 1 uses ordered system instruction replacements for
          silent updates when supported. Older Gemini routes keep their
          existing ``send_client_content`` and response skip guard.

        Args:
            text: Context to inject (incremental cache + summary/ready).
            skipped: If True, do not request a spoken reply.
            passive_guard: On a live socket a callback must fit one silent
                update. Recheck the owning session just before the write.
        """
        if not text or not text.strip():
            logger.info("prime_context: skipping empty content")
            return

        if getattr(self, "_is_gemini_duplex", False) is True:
            raise RuntimeError("Gemini Duplex accepts context only at session creation")
        if getattr(self, "_is_openai_live", False) is True:
            connection = self.ws
            if connection is None:
                raise RuntimeError("Live context unavailable")
            if not await connection.updates.prime(
                text, announce=not skipped, passive_guard=passive_guard
            ):
                raise RuntimeError("Live context was not accepted")
            return
        if self._is_gemini:
            if skipped and self._gemini_live_one_model:
                # A passive handoff must not elicit a synthetic user turn on
                # older Bidi SDKs. The host retains the original session on error.
                session = self._gemini_session
                update = getattr(session, "send_context_update", None)
                if not callable(update):
                    raise RuntimeError("Gemini Live 1 passive updates unavailable with this SDK")
                # The SDK replaces the whole system instruction. Serialize
                # read/send/commit so two concurrent updates cannot lose one.
                async with self._ensure_prime_context_lock():
                    if self._gemini_session is not session:
                        raise RuntimeError("Gemini session changed before context update")
                    instructions = f"{self.instructions}\n{text}"
                    await update(system_instruction=instructions)
                    if self._gemini_session is not session:
                        raise RuntimeError("Gemini session changed during context update")
                    self.instructions = instructions
                return
            # Gemini Live API lacks session.update; inject context only via
            # send_client_content (creates a user turn).
            # _handle_messages_gemini naturally triggers on_response_done.
            await self._create_response_gemini_with_skip_guard(
                text,
                skipped=skipped,
                raise_on_error=True,
                starts_user_turn=False,
            )
            return

        if not skipped and self._resolved_realtime_dialect() != "qwen":
            # skipped=False: request active model response (task-result reporting).
            # Inject user message and trigger response through create_response.
            # Qwen lacks conversation.item.create; use update_session below.
            # Transport-only user message: a task-result report is not the
            # real user's turn, so it must not retire in-flight tool calls.
            await self.create_response(text, starts_user_turn=False)
        else:
            # skipped=True or Qwen: append only to session instructions.
            async with self._ensure_prime_context_lock():
                current_instructions = str(self.instructions or "")
                next_instructions = (
                    current_instructions + "\n" + text
                    if current_instructions
                    else text
                )
                await self.update_session({"instructions": next_instructions})
                self.instructions = next_instructions
            logger.info("prime_context: updated session instructions")

    async def create_response(
        self,
        instructions: str,
        skipped: bool = False,
        *,
        starts_user_turn: bool = True,
    ) -> None:
        """Inject a persistent user message and trigger an LLM response.

        ``starts_user_turn=False`` marks an injection that uses a provider
        ``role=user`` message purely as transport and does NOT replace the
        real user's turn (a background task-result report, for instance).
        Only a real user turn may retire in-flight tool calls, so keeping the
        distinction here is what stops a system-initiated report from
        cancelling a running tool and leaving its ``function_call``
        unanswered. Mirrors ``_gemini_send_user_turn``'s keyword of the same
        name.

        Unlike ``prime_context`` (which appends to the system instructions),
        this method creates a user-role conversation message and triggers a
        model response. Suited to mid-conversation scenarios where an
        immediate model reply is needed.

        Note: requires that the session already contains a user message, or
        that the API in use supports ``conversation.item.create``; otherwise
        a 1007 error may be triggered.

        Behaviour varies by provider:
          - **OpenAI / GLM / Step**: ``conversation.item.create(role=user)``
            + ``response.create``
          - **Gemini**: ``send_client_content(role=user)``

        See ``prime_context()`` (session-start priming) and
        ``prompt_ephemeral()`` (guarded proactive text turn) for the other two
        injection channels.
        """
        if getattr(self, "_is_gemini_duplex", False) is True:
            if instructions and instructions.strip():
                raise RuntimeError("Gemini Duplex does not accept mid-session text")
            return
        if getattr(self, "_is_openai_live", False) is True:
            if not instructions or not instructions.strip():
                return
            if starts_user_turn and not skipped:
                if self.ws is None or not await self.ws.typed_input(instructions):
                    raise RuntimeError("Live input unavailable or too long")
                return
            if self.ws is None or not await self.ws.append(instructions, announce=not skipped):
                raise RuntimeError("Live update unavailable or too long")
            return
        # Gemini sends text through send_client_content.
        if self._is_gemini:
            if not instructions or not instructions.strip():
                logger.info("Gemini: skipping empty content in create_response")
                return
            if skipped and self._gemini_live_one_model:
                return await self.prime_context(instructions, skipped=True)
            await self._create_response_gemini_with_skip_guard(
                instructions,
                skipped=skipped,
                raise_on_error=True,
                starts_user_turn=starts_user_turn,
            )
            return

        # Skip empty content to avoid API errors.
        if not instructions or not instructions.strip():
            logger.info("Skipping empty content in create_response")
            return

        if starts_user_turn:
            self.note_user_turn_started()

        if skipped:
            self._skip_until_next_response = True

        item_event_id = f"event_user_item_{uuid.uuid4().hex}"
        response_event_id = f"event_user_response_{uuid.uuid4().hex}"
        item_id = new_client_item_id()
        expected_item_id = item_id
        # Add user message via conversation.item.create, then trigger response. Both steps enter
        # the global arbiter, which releases the next create only at response.done.
        item_event = {
            "type": "conversation.item.create",
            "event_id": item_event_id,
            "item": {
                "type": "message",
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": instructions
                    }
                ]
            }
        }
        if expected_item_id is not None:
            item_event["item"]["id"] = item_id
        logger.info("Creating response with user message")
        ticket = await self._ensure_response_arbiter().enqueue(
            source="create_response",
            events_before_response=(item_event,),
            response_event={
                "type": "response.create",
                "event_id": response_event_id,
            },
            ack_expected=True,
            expected_item_id=expected_item_id,
            expected_item_role="user",
        )
        await ticket.sent

    def get_multimodal_turn_delivery(self) -> MultimodalTurnDelivery:
        """Return the provider adapter's atomic text+image capability."""

        capabilities = getattr(
            self,
            "_realtime_protocol_capabilities",
            STRICT_REALTIME_PROTOCOL_CAPABILITIES,
        )
        if getattr(self, "_continuous_voice", False) is True:
            return MultimodalTurnDelivery.HANDOFF_REQUIRED
        return capabilities.multimodal_turn_delivery

    def supports_separate_passive_swap_prime(self) -> bool:
        """Whether passive hot-swap callbacks can ride in a separate instructions-only prime."""
        return resolve_realtime_transport_adapter(self).capabilities.supports_separate_passive_swap_prime

    def supports_async_native_image_rejection(self) -> bool:
        """Whether native callback images may fail asynchronously after ``stream_image`` returns."""
        return resolve_realtime_transport_adapter(self).capabilities.supports_async_native_image_rejection

    def uses_websocket_native_image_delivery(self) -> bool:
        """Whether ``stream_image`` currently sends native frames over the async WebSocket channel."""
        raw_visual_mode = getattr(self, "_visual_delivery_mode", "native")
        return bool(
            self.supports_async_native_image_rejection()
            and getattr(self, "_supports_native_image", False)
            and getattr(raw_visual_mode, "value", raw_visual_mode) == "native"
        )

    def uses_response_arbiter(self) -> bool:
        """Whether this session coordinates turns through ``RealtimeResponseArbiter``."""
        return bool(
            getattr(self, "_response_arbiter", None) is not None
            and resolve_realtime_transport_adapter(self).capabilities.uses_response_arbiter
        )

    def bind_external_turn_pause_guard(self, probe) -> bool:
        """Install an arbiter pause-owner liveness probe when this session is arbiter-backed."""
        if not self.uses_response_arbiter():
            return False
        self._response_arbiter.pause_owner_alive = probe
        return True

    def clear_external_turn_pause_guard(self, probe) -> None:
        """Clear ``probe`` from the arbiter if it is still the installed guard."""
        arbiter = getattr(self, "_response_arbiter", None)
        if arbiter is not None and getattr(arbiter, "pause_owner_alive", None) is probe:
            arbiter.pause_owner_alive = None

    def is_active_response(self) -> bool:
        """Return True iff the realtime session is currently producing a response.

        Tracks ``response.created`` → ``response.done`` (OpenAI / GLM / Step /
        free / GPT) and Gemini's ``turn_complete`` lifecycle via the shared
        ``_is_responding`` flag, so callers can gate "manual inject + request
        response" against the realtime API's "one active response at a time"
        constraint.
        """
        # Between Gemini external-ASR SDK send return and first model-content event,
        # _is_responding remains False and arbiter idle, but provider already accepted the turn
        # (_gemini_external_outcome_token remains live until turn_complete
        # / interrupted). Ignoring it during this interval lets queued proactive speech pass all busy checks
        # and inject another unmanaged Gemini turn, whose terminal events interfere with this turn's.
        return bool(self._is_responding or self._response_reserved())

    def _response_reserved(self) -> bool:
        return (
            getattr(self, "_gemini_external_outcome_token", None) is not None
            or self._ensure_response_arbiter().is_busy
        )

    def _live_reply_expects_terminal(self) -> bool:
        # Late Gemini output reopens dispatch after turn_complete, but
        # the provider need not send a second terminal for that audio.
        return self._is_responding and getattr(self, "_gemini_continuation", None) != (
            self._connection_generation, self._turn_epoch
        )

    def _note_live_result_sent(self) -> None:
        # The reply may start after the last tool task exits. Reuse the
        # short output grace period only in this connection and turn.
        # GPT-Live settles on a local quiet gap. Current speech may be
        # the preamble, with the answer to this result still outstanding.
        if self._continuous_voice or not self._live_reply_expects_terminal():
            self._live_result_grace = (
                self._connection_generation,
                self._turn_epoch,
                time.monotonic() + self._ai_recent_activity_window,
            )

    def live_reply_pending(self, *, stalled: bool = False) -> bool:
        """Only the remaining grace of a current result can outlast an output stall."""
        grace = getattr(self, "_live_result_grace", None)
        if (
            grace and grace[:2] == (self._connection_generation, self._turn_epoch)
            and time.monotonic() < grace[2]
        ):
            return True
        if stalled:
            return False
        if (
            self._proactive_inject_awaiting_outcome
            or self._live_reply_expects_terminal()
            or self._response_reserved()
        ):
            return True
        if self._is_openai_live:
            connection = self.ws
            if connection is None or not connection.current():
                return False
            # The first output increments the reply epoch. Cancellation,
            # rejection or replacement of an input retires its input epoch.
            if (
                connection.dialogue.external_input is not None
                and getattr(self, "_live_asr_reply", None)
                == (self._connection_generation, self._turn_epoch, connection.dialogue.input_epoch)
            ):
                return True
            notice = connection.updates.notice
            return bool(connection.pending) or (notice is not None and not notice.done())
        # Gemini can emit audio after turn_complete. Use the same bounded
        # continuation interval as its receiver, only for the parking decision.
        if self._is_gemini and self._ai_recent_activity_time > 0:
            if 0 <= time.time() - self._ai_recent_activity_time < self._ai_recent_activity_window:
                return True
        retired = self._retired_tool_tasks()
        return any(
            not task.done() and task not in retired
            for task in getattr(self, "_tool_tasks", ())
        )

    async def cancel_for_audio_takeover(self) -> None:
        """Yield the current playback without treating it as a user stop."""
        if getattr(self, "_is_gemini_duplex", False) is True:
            if self.ws is not None:
                self.ws.interrupt(pause_tools=False)
            return
        await self.cancel_response()

    async def cancel_response(
        self,
        *,
        wait: bool = False,
        timeout: float = 3.0,
        send_guard: Callable[[], bool] | None = None,
    ) -> None:
        """Cancel the current response."""
        await resolve_realtime_transport_adapter(self).cancel_response(
            self,
            wait=wait,
            timeout=timeout,
            send_guard=send_guard,
        )

    async def _cancel_response_gemini(
        self,
        *,
        send_guard: Callable[[], bool] | None = None,
    ) -> None:
        """Interrupt active Gemini Live generation via a non-completing client content frame."""
        if self._gemini_session is None:
            return
        if send_guard is not None and not send_guard():
            return
        # Gemini Live has no response.cancel event. Any client_content
        # interrupts current generation; leaving turn_complete false avoids
        # immediately starting a replacement model turn.
        await self._gemini_session.send_client_content(
            turns=None,
            turn_complete=False,
        )

    async def _cancel_response_websocket(
        self,
        *,
        wait: bool = False,
        timeout: float = 3.0,
        send_guard: Callable[[], bool] | None = None,
    ) -> None:
        """Cancel active WebSocket generation through the arbiter or a raw response.cancel event."""
        if wait:
            await self._ensure_response_arbiter().cancel_current(timeout)
            return
        await self.send_event(
            {"type": "response.cancel"},
            send_guard=send_guard,
        )
