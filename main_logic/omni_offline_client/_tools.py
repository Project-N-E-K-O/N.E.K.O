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

import json
from dataclasses import replace

from utils.llm_client.messages import message_metadata
from utils.llm_client.tool_support import classify_tools_refusal
from utils.screen_comment_guard import project_screen_history, strip_screen_labels

from ._turn_context import (
    CardProjection, ScreenNoticeProjection, TurnContext, _TurnContextMixin, is_turn_context_message,
)
from ._shared import (
    _chat_route_config,
    _clean_safety_reason_token,
    _extract_safety_violation_error_code,
    _is_api_key_rejected_error,
    _is_safety_violation_signal,
    _note_legacy_vision,
    _answered_chunk,
    _generation_check,
    _find_by_identity,
    _same_route,
    HumanMessage,
    LLMStreamChunk,
    List,
    OnToolCallCallback,
    Optional,
    ToolCall,
    ToolDefinition,
    ToolLeakFilter,
    ToolResult,
    asyncio,
    log_tool_leak_filtered,
    logger,
    parse_arguments_json,
    strip_thinking_segments,
)

from utils.llm_client.genai_support import (
    _GenaiToolsUnsupported,
    _should_use_genai_sdk,
)
from ._lifecycle import _suspend_dialog_slop
from main_logic.tool_calling import (
    _TOOL_IMAGE_TURN_MAX_B64_BYTES,
    _TOOL_IMAGE_TURN_MAX_COUNT,
)
from utils.llm_client.generation import GenerationStream
from config.prompts.prompts_screen_inspection import text as screen_text
from config.prompts.prompts_sys import _loc
from config.prompts.prompts_toolkit import TOOLKIT_TOOL_NAME
from config.prompts.prompts_tool import (
    TOOL_IMAGE_CAPTION,
    TOOL_IMAGE_DEFAULT_CAPTION,
    TOOL_IMAGE_HISTORY_PLACEHOLDER,
    TOOL_IMAGE_OMITTED_WARNING,
    TOOL_IMAGE_RECALL_HANDLE,
    TOOL_IMAGE_RECALL_HINT,
    TOOL_ROUND_PROMPT_PLACEHOLDER,
    normalize_tool_image_locale,
)


def _released_slot_message(message, placeholder):
    """Swap a slot's content for its receipt, keeping durable keys only.

    The one-shot cache marker must not outlive the image, or prompt caching
    keeps treating the durable receipt as ephemeral. Pairing keys of screen
    tool results and the screen marker on image turns stay.
    """
    from utils.llm_client import CACHE_EPHEMERAL_KEY

    released = {**message, "content": placeholder}
    metadata = message.get("metadata")
    if isinstance(metadata, dict):
        kept = {k: v for k, v in metadata.items() if k != CACHE_EPHEMERAL_KEY}
        if kept:
            released["metadata"] = kept
        else:
            released.pop("metadata", None)
    return released


def _is_screen_image_message(message):
    return message_metadata(message).get("screen_inspection_image") is True


def _is_screen_bus_frame(frame) -> bool:
    """Whether a staged plugin-bus frame tuple carries built-in screen pixels."""
    return len(frame) >= 4 and bool(frame[3])


def _is_screen_tool_result(result):
    """Whether ``result`` gets the built-in screen reader's handling.

    Built-in screen inspection (``toolkit`` ``screen`` component) marks its
    results with ``screen_evidence=True``. Another source's tool (or another
    toolkit component such as ``music``) stays an ordinary tool result.
    """
    if getattr(result, "not_screen_evidence", False):
        return False
    return bool(getattr(result, "screen_evidence", False))


def _is_screen_result_message(message):
    """A screen reader's ``tool`` message carrying evidence (see ``_is_screen_tool_result``).

    Refusals and errors (marked ``screen_inspection_error``) carry no image or
    window list and remain readable across turns instead of turning into a
    misleading "released" receipt.
    """
    if not (isinstance(message, dict) and message.get("role") == "tool"):
        return False
    meta = message_metadata(message)
    if meta.get("not_screen_evidence") is True or meta.get("screen_inspection_error") is True:
        return False
    return meta.get("screen_inspection_result") is True


class _ToolingMixin(_TurnContextMixin):
    # The request view below splices the session's resident turn context
    # (``_turn_context``), so every client that builds one carries it.
    def _dialog_messages_for_provider(self, messages, *, instruction=None, own_rounds=None, screen_notice=None):
        """Build the request view of ``messages``; the saved history is untouched.

        ``instruction`` is a ``prompt_ephemeral`` turn's message, which the
        request carries but history never saves. It goes right before the
        first of ``own_rounds`` (that turn's tool rounds, by identity) still
        in ``messages``, so each round follows the message it answers, or at
        the end while the turn has none.

        Then tool-call bookkeeping the provider would reject is dropped, on
        a copy: a round that is still executing (or was cancelled mid-batch)
        sits in the shared history while another turn builds its request, and
        an ``assistant(tool_calls)`` without its tool replies is a 400. This
        comes before the screen projection so that it judges the message order
        the provider receives: a dropped tool reply no longer separates the
        assistant messages around it.

        Then screen-comment chains in assistant history are cut back to their
        first comment, without source labels (``utils.screen_comment_guard``).
        No user wording restores the removed comments.

        Only history up to the current turn's user message is projected. What
        this turn added after it (text already streamed to the user with its
        tool calls, tool results, tool images) is not cut, so the model sees
        every comment it really said and does not repeat one; only the source
        labels are removed from it. A retry re-sends those messages too.

        Last, a tool round left with no user turn before it gets a stand-in
        (``_seat_tool_rounds``).

        Before all of this, the session's resident turn context (knowledge
        kept beside the history, ``_turn_context``) goes back right after the
        user messages it answered, so every request of the session carries it
        at the same place. A reply she agreed to something in, and whose
        task was then filed for her, goes out with that call and its receipt.
        """
        if isinstance(instruction, TurnContext):
            instruction = instruction.request_ephemeral()
        context_ids = self._turn_context_message_ids(instruction)
        messages = self._with_filed_tasks(self._with_resident_context(messages))
        if instruction is not None:
            messages = self._with_instruction(messages, instruction, own_rounds)
        # The synthetic context blocks are not the user's turn: the screen
        # projection still cuts its head right after the real user message.
        projected = self._projected_dialog_messages(
            messages, context_ids=context_ids, own_rounds=own_rounds, screen_notice=screen_notice,
        )
        return self._seat_tool_rounds(projected)

    def _turn_request_view(self, overrides):
        """Pop a tool loop's turn parameters from ``overrides``.

        Returns ``(tool_rounds, instruction, request_view, card)``. The turn's rounds
        place its instruction in every request view. Both providers preview
        the same card, including when rebuilding after a tool refusal.
        """
        tool_rounds = overrides.pop("_tool_rounds", None)
        if tool_rounds is None:
            tool_rounds = []
        instruction = overrides.pop("_instruction", None)
        card = instruction.read_card if isinstance(instruction, TurnContext) else None
        if isinstance(card, CardProjection):
            instruction = replace(instruction, read_card=card.preview)
        else:
            card = None

        def request_view(messages, *, images_only=False, with_tools=True, preview=False, pending_notice=None):
            # Role advice is text-only. Image preflight needs the original instruction
            # but must not read live advice or consume a single-use proposal.
            current = instruction.ephemeral if images_only and isinstance(instruction, TurnContext) else instruction
            if not with_tools and isinstance(current, TurnContext):
                # Never ask for a call in a request that carries no tools.
                current = replace(current, task_note=None)
            # Only the first outgoing request after this tool batch gets the
            # explanation. Probes do not spend it. A rebuilt request stays short.
            # OpenAI accepts the view directly. A provider that still needs
            # local conversion commits its projection at dispatch instead.
            notice = None
            if tool_rounds and not images_only and not preview:
                turn = self._current_context_tool_turn()
                if (turn and not turn.screen_notice_used and turn.unconfirmed_screen
                        and turn.unconfirmed_screen[0] is tool_rounds[-1]):
                    notice = pending_notice or ScreenNoticeProjection()
                    notice.turn = turn
            view = self._dialog_messages_for_provider(
                messages, instruction=current, own_rounds=tool_rounds, screen_notice=notice,
            )
            if notice is not None and pending_notice is None:
                notice.commit()
            return view
        return tool_rounds, instruction, request_view, card

    def _proactive_round_generation(self, message):
        """The generation of the ``prompt_ephemeral`` reply that saved the
        tool round ``message``; None when no recent one did.

        The request view rewrites some rounds into copies (screen labels cut
        from their text) that keep the saved round's ``tool_calls`` list, so
        that list identifies a round as well as the round itself.
        """
        calls = message.get("tool_calls") if isinstance(message, dict) else None
        for generation, rounds in getattr(self, "_proactive_turn_rounds", ()):
            if any(
                round_ is message
                or (calls is not None and round_.get("tool_calls") is calls)
                for round_ in rounds
            ):
                return generation
        return None

    @staticmethod
    def _with_instruction(messages, instruction, own_rounds):
        """``messages`` with ``instruction`` before the first of ``own_rounds``
        still in it, or at the end; a new list either way."""
        positions = [
            index for index in (
                _find_by_identity(messages, -1, round_) for round_ in (own_rounds or ())
            ) if index >= 0
        ]
        at = min(positions) if positions else len(messages)
        return [*messages[:at], instruction, *messages[at:]]

    def _seat_tool_rounds(self, messages):
        """Put a stand-in user turn before each tool round that follows
        neither a user turn nor a tool reply.

        A ``prompt_ephemeral`` turn saves its tool rounds but never its
        instruction, so in history the round follows an assistant message, or
        the tool reply of an earlier turn that ended on a round: the first
        round of every such turn gets one (``_proactive_round_generation``)
        unless its own instruction or a user turn is right before it; later
        rounds of the same turn answer its own tool replies.
        Gemini, natively and behind OpenAI-compatible gateways, rejects a
        function call turn that does not come right after a user turn or a
        function response; other providers read the stand-in as one more
        user line. Returns ``messages`` itself when no round needs one.
        """
        seated: list = []
        stand_in = None
        previous_turn = None
        for index, message in enumerate(messages):
            before = messages[index - 1] if index else None
            if (
                isinstance(message, dict)
                and message.get("role") == "assistant"
                and message.get("tool_calls")
            ):
                turn = self._proactive_round_generation(message)
                first_of_turn = turn is not None and turn != previous_turn
                previous_turn = turn
                if first_of_turn:
                    # Only its own (unsaved) instruction, or a real user turn,
                    # prompted it: a tool reply or a tool image placeholder
                    # before it belongs to an earlier turn.
                    prompted = isinstance(before, HumanMessage)
                else:
                    prompted = isinstance(before, HumanMessage) or (
                        isinstance(before, dict) and before.get("role") in ("user", "tool")
                    )
                if not prompted:
                    if stand_in is None:
                        stand_in = _loc(TOOL_ROUND_PROMPT_PLACEHOLDER, self._tool_image_locale())
                    seated.append({"role": "user", "content": stand_in})
            seated.append(message)
        return messages if stand_in is None else seated

    def _projected_dialog_messages(self, messages, *, context_ids=frozenset(), own_rounds=None, screen_notice=None):
        """Pair tool rounds and project screen comments (see
        ``_dialog_messages_for_provider``). ``context_ids`` are synthetic
        turn-context messages, which never count as the turn's user message.
        """
        paired = self._paired_tool_rounds(messages)
        # Also protect a new turn while the preceding provider is still in
        # flight, or when history was produced before release receipts existed.
        last_user = next(
            (index for index in range(len(paired) - 1, -1, -1)
             if getattr(paired[index], "type", None) == "human"
             and id(paired[index]) not in context_ids
             and not is_turn_context_message(paired[index])
             and not _is_screen_image_message(paired[index])),
            0,
        )
        # Pairing may have dropped the call. Do not cross a newer input or
        # change the short receipt in history, even if a provider reuses IDs.
        receipt = screen_notice.receipt if screen_notice is not None else None
        if receipt is not None and (index := _find_by_identity(paired, -1, receipt)) > last_user:
            lang = self._tool_image_locale()
            content = json.dumps({
                "status": "unavailable", "reason": "action_not_confirmed",
                "message": screen_text("action_not_confirmed", lang),
                "guidance": screen_text("unavailable", lang),
            }, ensure_ascii=False, separators=(",", ":"))
            paired = list(paired)
            paired[index] = {**receipt, "content": content}
            screen_notice.projected = True

        def is_screen_evidence(message):
            return _is_screen_image_message(message) or _is_screen_result_message(message)

        released = {
            index for index, message in enumerate(paired[:last_user])
            if is_screen_evidence(message)
        }
        if own_rounds is not None:
            # After the user message, keep only this reply's own screen
            # evidence. Another reply's rounds can land there while this one
            # waits to start; its window list and pixels are not this reply's
            # to send, and its consent is not rechecked by this reply.
            # Match by identity, never by call ID: IDs filled in for a
            # provider that sent none (call_0, ...) repeat across replies.
            # Pairing may copy a partly answered round with a shorter list,
            # but it keeps the call dicts themselves.
            own_calls = [
                round_.get("tool_calls") for round_ in own_rounds
                if isinstance(round_, dict) and round_.get("tool_calls") is not None
            ]
            own_call_ids = {id(call) for calls in own_calls for call in calls}
            own = False
            for index in range(last_user + 1, len(paired)):
                message = paired[index]
                calls = message.get("tool_calls") if isinstance(message, dict) else None
                if calls is not None:
                    own = any(calls is own_call for own_call in own_calls) or any(
                        id(call) in own_call_ids for call in calls
                    )
                elif not own and is_screen_evidence(message):
                    released.add(index)
        if released:
            receipt = self._released_screen_result_content()
            placeholder = screen_text("released", self._tool_image_locale())
            paired = [
                {"role": "user", "content": placeholder,
                 "metadata": {"screen_inspection_image": True}}
                if index in released and _is_screen_image_message(message)
                else
                {**message, "content": receipt}
                if index in released
                else message
                for index, message in enumerate(paired)
            ]
        turn_start = next(
            (index + 1 for index in range(len(paired) - 1, -1, -1)
             if getattr(paired[index], "type", None) == "human"
             and id(paired[index]) not in context_ids
             and not is_turn_context_message(paired[index])
             and not _is_screen_image_message(paired[index])),
            len(paired),
        )
        hits: dict = {}
        if turn_start < len(paired):
            head = paired[:turn_start]
            projected_head = project_screen_history(head, hits=hits)
            tail = paired[turn_start:]
            projected_tail = strip_screen_labels(tail)
            if projected_tail is not tail:
                hits["label"] = hits.get("label", 0) + 1
            projected = (
                paired if projected_head is head and projected_tail is tail
                else list(projected_head) + list(projected_tail)
            )
        else:
            projected = project_screen_history(paired, hits=hits)
        if projected is not paired:
            # The history is re-projected on every provider call; log a
            # rewrite once, not on every later request that repeats it. The
            # signature is taken over the saved messages, whose identities
            # hold across calls (the pairing above builds fresh copies).
            kept = {id(message) for message in projected}
            signature = tuple(id(message) for message in messages if id(message) not in kept)
            log = (
                logger.debug
                if signature == getattr(self, "_screen_quarantine_signature", None)
                else logger.info
            )
            self._screen_quarantine_signature = signature
            log(
                "OmniOfflineClient: screen-chain request view rewrote "
                "%d message(s) with an in-message chain, %d in a cross-message run, "
                "%d more for labels alone",
                hits.get("message", 0),
                hits.get("run", 0),
                hits.get("label", 0),
            )
        return projected

    @staticmethod
    def _paired_tool_rounds(messages):
        """Keep only tool calls that have replies, and replies that have calls.

        A call is answered when a ``role=tool`` message with its id follows
        in the run of tool messages right after its assistant turn. An
        assistant turn left with no answered call keeps its text as a plain
        assistant message, or goes if it has none. Returns ``messages`` itself
        when nothing needs repair.
        """
        repaired = []
        changed = False
        index = 0
        while index < len(messages):
            message = messages[index]
            if isinstance(message, dict) and message.get("role") == "tool":
                # A reply no preceding assistant turn claims.
                changed = True
                index += 1
                continue
            calls = message.get("tool_calls") if isinstance(message, dict) else None
            is_call_turn = (
                isinstance(message, dict)
                and message.get("role") == "assistant"
                and bool(calls)
            )
            if not is_call_turn:
                repaired.append(message)
                index += 1
                continue
            end = index + 1
            while (
                end < len(messages)
                and isinstance(messages[end], dict)
                and messages[end].get("role") == "tool"
            ):
                end += 1
            call_ids = [call.get("id") for call in calls if isinstance(call, dict)]
            replies = [
                reply for reply in messages[index + 1:end]
                if reply.get("tool_call_id") in call_ids
            ]
            answered = {reply.get("tool_call_id") for reply in replies}
            kept_calls = [call for call in calls if isinstance(call, dict) and call.get("id") in answered]
            if len(kept_calls) == len(calls) and len(replies) == end - index - 1:
                repaired.extend(messages[index:end])
            else:
                changed = True
                if kept_calls:
                    repaired.append({**message, "tool_calls": kept_calls})
                    repaired.extend(replies)
                else:
                    plain = {k: v for k, v in message.items() if k != "tool_calls"}
                    if str(plain.get("content") or "").strip():
                        repaired.append(plain)
            index = end
        return repaired if changed else messages

    def set_tools(self, tool_definitions: Optional[List[ToolDefinition]]) -> None:
        """Replace the active tool list. Takes effect on the next
        ``stream_text`` / ``prompt_ephemeral`` call. Pass ``None`` or
        ``[]`` to disable tools entirely.

        ⚠️ Also clears ``_genai_tools_unsupported``: once that flag is
        flipped to ``True`` because the old tool set triggered a
        ``GenerateContentConfig rejected`` / similar unsupported exception,
        the rest of the session would never try the native genai path
        again. Since the caller has swapped the tool list (typical case:
        hot-unloading a tool with a broken schema), the genai path deserves
        a fresh chance — otherwise it could only recover at the next
        ``connect()`` / ``switch_model()`` reset.
        """
        self._tool_definitions = list(tool_definitions or [])
        self._genai_tools_unsupported = False

    def set_tool_call_handler(self, handler: Optional[OnToolCallCallback]) -> None:
        """Plug in (or replace) the callback that executes tool calls."""
        self.on_tool_call = handler

    def set_tool_round_start_callback(self, handler) -> None:
        """Plug in (or clear with ``None``) the tool-round-start callback.

        Fires once per LLM iteration that enters a tool round, before any
        handler runs — including rounds where every collected call is
        dropped (nameless fragments) and no handler ever runs. See the
        ``on_tool_round_start`` note in ``_client``."""
        self.on_tool_round_start = handler

    async def _notify_tool_round_start(self) -> None:
        """Best-effort fire of ``on_tool_round_start``; a callback failure
        must never disturb the stream. getattr default guards ``__new__``
        test stubs that bypass ``__init__``."""
        cb = getattr(self, "on_tool_round_start", None)
        if cb is None:
            return
        try:
            await cb()
        except Exception as e:
            logger.debug("on_tool_round_start callback failed (ignored): %s", e)

    def has_tools(self) -> bool:
        return bool(self._request_tool_definitions())

    def _has_tool_handler(self) -> bool:
        """Some call of this request can be answered: a bound handler."""
        return self.on_tool_call is not None

    def _openai_tools_payload(self) -> Optional[List[dict]]:
        """OpenAI Chat Completions ``tools`` param — nested under
        ``function``. Returns ``None`` when the caller hasn't enabled
        tools, so ``_params`` skips both ``tools`` and ``tool_choice``."""
        if not self.has_tools():
            return None
        if getattr(self, "_openai_tools_unsupported", False):
            return None
        return [t.to_openai_chat() for t in self._request_tool_definitions()]

    @staticmethod
    def _messages_carry_images(messages) -> bool:
        """Whether any message in ``messages`` has an image content part."""
        for msg in messages or []:
            content = msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", None)
            if not isinstance(content, list):
                continue
            for part in content:
                if isinstance(part, dict) and part.get("type") in ("image_url", "image"):
                    return True
        return False

    _classify_openai_tools_refusal = staticmethod(classify_tools_refusal)

    def _resident_permissions_for_request(self, messages):
        """Snapshot checks for the actual payload before another reader can prune entries."""
        entries = getattr(self, "_resident_turn_context", None)
        if not entries:
            return ()
        sent = {id(message) for message in messages}
        return tuple(entry.valid for entry in entries if entry.valid is not None and id(entry.message) in sent)

    async def _astream_declining_tools(
        self,
        build_messages,
        overrides: dict,
        response_generation: Optional[int] = None,
        *,
        before_request=None,
        before_retry=None,
        before_cache_retry=None,
        make_cache_retry_guard=None,
        rounds_spent=None,
        card: CardProjection | None = None,
    ):
        """``self.llm.astream`` that survives an endpoint rejecting ``tools``.

        If the request fails before the first chunk because the endpoint
        refused ``tools``, strip ``tools`` / ``tool_choice`` from ``overrides``
        in place (so later rounds of the caller's loop and its forced-finalize
        call go without them too) and re-issue the same request once. Only a
        model-wide refusal also marks the session, so later turns stop sending
        tools; a refusal tied to this request leaves later turns alone. Any
        other failure, or one after a chunk was already received, propagates
        unchanged.

        ``build_messages(with_tools)`` builds the request view for a request
        that carries tools or not; it is called again for the retry, after
        ``before_retry`` (screen consent revalidation) ran, so a capture
        released while the refused request was pending is not resent.

        ``make_cache_retry_guard`` (preferred, called fresh on every pass right
        before ``build_messages``) or ``before_cache_retry`` guards the client's
        own resend of the built request after a ``cache_control`` rejection. If
        it releases stale captures, that resend is vetoed and the request is
        rebuilt (receipts in place of released captures, and a fresh guard over
        any still-live captures that remain in the rebuilt request).
        """
        generation_is_active = _generation_check(self, response_generation)

        if not generation_is_active() or (before_request is not None and not before_request()):
            return
        active_cache_retry = (
            make_cache_retry_guard() if make_cache_retry_guard is not None else before_cache_retry
        )
        messages = build_messages("tools" in overrides)
        permissions = self._resident_permissions_for_request(messages)
        card_valid = card.cache_guard() if card is not None else None
        if card_valid is not None:
            permissions += (card_valid,)
        received_any = False
        cache_retry_vetoed = False
        withdrawn = False
        cache_retry = {}
        if active_cache_retry is not None or permissions or before_request is not None:
            async def guarded_cache_retry():
                nonlocal cache_retry_vetoed, withdrawn
                # Recheck the captured permissions *after* any asynchronous
                # screen validation. All must still cover this exact payload.
                screen_valid = active_cache_retry is None or await active_cache_retry()
                # A withdrawn opener has no replacement payload. Stop instead
                # of rebuilding and resending its original instruction.
                if before_request is not None and not before_request():
                    withdrawn = True
                    return False
                if screen_valid and all(valid() for valid in permissions):
                    return True
                cache_retry_vetoed = True
                return False

            cache_retry = {"before_cache_retry": guarded_cache_retry}
        try:
            # Preserve the direct call's duplicate-key rejection: an override
            # must never replace the consent guard installed for this request.
            if cache_retry.keys() & overrides.keys():
                raise TypeError("duplicate before_cache_retry override")
            # Share the single-request executor with headless dialogue. Tool
            # fallback, screen consent, budgets and turn ownership stay here.
            async with GenerationStream(  # noqa: LLM_INPUT_BUDGET  # desktop history bounded by SESSION_ARCHIVE_TRIGGER_TOKENS and RECENT_PER_MESSAGE_MAX_TOKENS
                self.llm, messages, overrides={**cache_retry, **overrides},
            ) as stream:
                async for chunk in stream:
                    if card is not None:
                        card.consume()
                        card = None
                    received_any = True
                    # The caller publishes first-chunk receipts before checking
                    # generation ownership, just as for the direct stream.
                    yield chunk
            return
        except Exception as exc:
            if withdrawn:
                return
            if cache_retry_vetoed and not received_any:
                # Released captures are receipts now; pass ``make_cache_retry_guard``
                # so the rebuilt request still guards any remaining live screen
                # captures (and gets None when none remain).
                logger.info(
                    "OmniOfflineClient: request context revoked during cache fallback; "
                    "rebuilding with current permissions"
                )
                retry_overrides = overrides
                if rounds_spent is not None and rounds_spent():
                    # The rebuilt request no longer carries the screen image
                    # that earned this round: past the ordinary budget, it
                    # goes without tools (the caller's overrides untouched).
                    retry_overrides = {
                        k: v for k, v in overrides.items() if k not in ("tools", "tool_choice")
                    }
                if card_valid is not None:
                    # This rebuild replaces the client's one cache-free retry.
                    # Do not probe the rejected markers again or change later turns.
                    retry_overrides = dict(retry_overrides, explicit_cache=False, cache_conversation=False)
                async for chunk in self._astream_declining_tools(
                    build_messages,
                    retry_overrides,
                    response_generation,
                    before_request=before_request,
                    before_retry=before_retry,
                    make_cache_retry_guard=make_cache_retry_guard,
                    rounds_spent=rounds_spent,
                    card=card,
                ):
                    yield chunk
                return
            refusal = None
            if not received_any and "tools" in overrides:
                refusal = self._classify_openai_tools_refusal(exc)
            if refusal is None:
                raise
            retry_card = None
            if card is not None and card.can_retry_refusal(exc):
                retry_card, card = card, None
            logger.warning(
                "OpenAI-compat model %s declined tools (%s); retrying this "
                "request without tools%s",
                getattr(self, "model", None), exc,
                " and disabling them for the session" if refusal == "model" else "",
            )
        finally:
            if card is not None:
                card.consume()
        if refusal == "model":
            self._openai_tools_unsupported = True
        elif self._messages_carry_images(messages):
            # Rejected with images: images remain in history, causing repeated rejections while present.
            # Remember and omit tools on image-bearing requests; text-only history stays unaffected.
            self._openai_tools_unsupported_with_images = True
        overrides.pop("tools", None)
        overrides.pop("tool_choice", None)
        if not generation_is_active():
            return
        if before_retry is not None:
            await before_retry()
            if not generation_is_active():
                return
        # The request rebuilt without tools; "tools" is gone from overrides,
        # so this pass only keeps a fresh cache-retry guard over still-live captures.
        async for chunk in self._astream_declining_tools(
            build_messages,
            overrides,
            response_generation,
            before_request=before_request,
            before_cache_retry=before_cache_retry,
            make_cache_retry_guard=make_cache_retry_guard,
            card=retry_card,
        ):
            # Same rule as the first attempt: the caller publishes what this
            # request delivered on its first chunk, then checks.
            yield chunk

    @staticmethod
    def _settle_unfinished_tool_round(messages, assistant_turn, tool_results) -> int:
        """Keep the calls that already ran; drop the round only if none did.

        A handler that returned has already had its side effects (a sent
        message, a written file). Deleting its record would let the next
        turn ask for it again, so the assistant turn is trimmed to the calls
        that have results and stays paired with them. With no result at all
        the whole round goes. Owned messages are matched by identity and put
        back contiguously at the assistant turn's position, so a message
        another turn appended meanwhile is neither lost nor left between a
        ``tool_calls`` turn and its replies. An assistant turn that is no
        longer in ``messages`` was removed with its turn by whoever trimmed
        the history in place; put back at the end, the round would follow
        the newer turns, so it goes with its turn. Returns the calls kept.
        """
        owned_ids = {id(assistant_turn)} | {id(message) for message in tool_results}
        position = _find_by_identity(messages, -1, assistant_turn)
        rebuilt = [message for message in messages if id(message) not in owned_ids]
        kept = len(tool_results) if position >= 0 else 0
        if kept:
            # Calls run in order, so the results are a prefix of tool_calls.
            assistant_turn["tool_calls"] = assistant_turn["tool_calls"][:kept]
            rebuilt[position:position] = [assistant_turn, *tool_results]
        messages[:] = rebuilt
        return kept

    async def _execute_and_append_openai_tool_calls(
        self,
        messages,
        calls,
        assistant_text: str = "",
        assistant_reasoning: str = "",
        tool_image_slots=None,
        tool_bus_frames=None,
        generation_is_active=lambda: True,
        tool_rounds=None,
        call_gate=None,
    ) -> int:
        """Run each tool call through ``on_tool_call`` and mutate
        ``messages`` in place: append one assistant turn announcing all
        tool calls, then one tool-role message per call carrying the
        result JSON. Both shapes follow the OpenAI Chat Completions spec
        so the next astream invocation sees a valid history.

        Returns the number of calls actually executed — 0 when every slot
        was a nameless fragment and nothing was appended. The caller uses
        that to decide whether the round-persisted sentinel may be emitted
        (its contract is "the pre-tool text IS in history now") and to
        grade the iteration-cap log.

        ``assistant_text`` is written into the assistant turn's ``content``.
        The OpenAI Chat Completions protocol allows a turn to carry both
        ``content`` and ``tool_calls``, and some OpenAI-compat providers
        "emit text first, then enter tool_calls". Like the Gemini path's
        streamed_text_buffer, this text must be written into the history
        too, otherwise the next turn's context loses the prefix and the
        model repeats itself / backtracks.

        ``assistant_reasoning`` is the thinking model's reasoning chain for
        this turn (``reasoning_content``). Endpoints like DeepSeek-R /
        Qwen / GLM thinking require the ``reasoning_content`` of the
        assistant message that initiated the tool_calls to be passed back
        verbatim in multi-turn tool calling, otherwise the next turn fails
        with 400 "The `reasoning_content` in the thinking mode must be
        passed back to the API.". Non-thinking endpoints always leave it
        empty, in which case the field is omitted to avoid polluting
        normal conversations.
        """
        # Defensive filtering: ChatOpenAI.collect_tool_calls already drops empty-name slots,
        # but directly constructed calls or replaced upstream aggregation need a second guard:
        # empty names in tool_calls history trigger next-turn server schema rejection,
        # breaking the whole session.
        calls = [c for c in calls if (getattr(c, "name", "") or "").strip()]
        if not calls or not generation_is_active():
            return 0
        tool_calls_dict = []
        for i, c in enumerate(calls):
            entry = {
                "id": c.id or f"call_{i}",
                "type": "function",
                "function": {
                    "name": c.name,
                    "arguments": c.arguments or "{}",
                },
            }
            # Provider-owned blob that came down with this call (Gemini's
            # OpenAI-compat ``thought_signature``). Round-tripped verbatim:
            # Gemini rejects the follow-up request when a function call in
            # history lost its signature. Only attached when the provider
            # actually sent one, so ordinary endpoints keep a clean history.
            extra_content = getattr(c, "extra_content", None)
            if extra_content:
                entry["extra_content"] = extra_content
            tool_calls_dict.append(entry)
        assistant_turn = {
            "role": "assistant",
            "content": assistant_text or "",
            "tool_calls": tool_calls_dict,
        }
        if assistant_reasoning:
            assistant_turn["reasoning_content"] = assistant_reasoning
        # Built before the round: a call that cannot even be constructed
        # stops the turn before any tool has had a side effect.
        tool_calls = [
            ToolCall(
                name=c.name,
                arguments=parse_arguments_json(c.arguments),
                call_id=c.id or f"call_{i}",
                raw_arguments=c.arguments or "",
                may_run=call_gate[0] if call_gate is not None else None,
                never_ran=call_gate[2] if call_gate is not None else None,
            )
            for i, c in enumerate(calls)
        ]
        executed, _live = await self._run_tool_round(
            messages,
            assistant_turn,
            tool_calls,
            tool_image_slots=tool_image_slots,
            tool_bus_frames=tool_bus_frames,
            generation_is_active=generation_is_active,
            log_prefix="OmniOfflineClient",
            tool_rounds=tool_rounds,
        )
        return executed

    async def _stale_screen_capture_owners(self, owners):
        """The screen capture owners among ``owners`` whose check fails.

        Each distinct owner is checked once (one settings read), so a turn
        with several screen images does not multiply the reads. A failing
        check counts as revoked. ``None`` when no check is installed.
        """
        callback = getattr(self, "screen_capture_still_valid", None)
        if not callable(callback):
            return None
        checked = []
        stale = []
        for owner in owners:
            if owner is None or any(owner == seen for seen in checked):
                continue
            checked.append(owner)
            try:
                valid = await callback(owner)
            except Exception:
                logger.warning("Screen capture consent revalidation failed; dropping evidence", exc_info=True)
                valid = False
            if not valid:
                stale.append(owner)
        return stale

    async def _screen_capture_owners_valid(self, tool_image_slots) -> bool:
        """Whether every screen capture owner held in ``tool_image_slots`` is still valid."""
        if not tool_image_slots:
            return True
        stale = await self._stale_screen_capture_owners(
            tuple(slot[4] for slot in tool_image_slots if len(slot) >= 5)
        )
        return not stale

    @staticmethod
    def _screen_slot_is_stale(slot, stale) -> bool:
        """Whether ``slot`` is screen evidence to release for ``stale`` owners.

        Only evidence of a stale owner goes: a capture of the new source,
        taken under a still-valid owner later in the same reply, stays. A
        screen slot without an owner is released whenever any owner is stale.
        """
        message = slot[2]
        if not (_is_screen_image_message(message) or _is_screen_result_message(message)):
            return False
        owner = slot[4] if len(slot) >= 5 else None
        return owner is None or any(owner == held for held in stale)

    async def _publish_answered_tool_frames(self, tool_image_slots, tool_bus_frames, *, turn_id=None):
        """Publish answered tool frames, minus screen frames whose consent ended.

        The provider request has already gone out, but plugins have not seen
        the pixels yet: a revocation between send and first chunk still keeps
        screen frames off the plugin bus, and the publish task checks again
        before they reach it. Either failed check releases the reply's screen
        evidence. Other tools' frames publish as before.
        """
        if tool_image_slots is None or not tool_bus_frames or not any(
            _is_screen_bus_frame(frame) for frame in tool_bus_frames
        ):
            # No slots means no capture owners to check (as before).
            self._publish_pending_tool_frames(tool_bus_frames, turn_id=turn_id)
            return
        # A failed check also turns this reply's screen evidence into receipts
        # at once: a later check that passes again (a settings read that
        # recovered) must not send it on.
        if not await self._revalidate_screen_capture_slots(tool_image_slots, tool_bus_frames):
            self._publish_pending_tool_frames(tool_bus_frames, turn_id=turn_id)
            return
        drained_slots = tuple(tool_image_slots)

        async def screen_still_valid():
            if await self._screen_capture_owners_valid(drained_slots):
                return True
            # Same as a failed check here: the reply's screen evidence held at
            # the drain becomes receipts before its next request. Slots added
            # since (a later capture with its own check) are left alone, and
            # slots the reply already released are gone from the list.
            revoked = [
                slot for slot in tool_image_slots
                if any(slot is held for held in drained_slots) and (
                    _is_screen_image_message(slot[2]) or _is_screen_result_message(slot[2])
                )
            ]
            tool_image_slots[:] = [
                slot for slot in tool_image_slots if not any(slot is gone for gone in revoked)
            ]
            self._release_tool_image_slots(revoked)
            return False

        self._publish_pending_tool_frames(
            tool_bus_frames, turn_id=turn_id, screen_still_valid=screen_still_valid,
        )

    def _screen_cache_retry_guard(self, tool_image_slots, tool_bus_frames):
        """The consent recheck for a client's cache-downgrade resend, or None.

        Given only while the request carries a screen capture (a slot with an
        owner), so requests without one call ``astream`` as before.
        """
        sent = [slot for slot in tool_image_slots or () if len(slot) >= 5 and slot[4] is not None]
        if not sent:
            return None

        async def still_valid() -> bool:
            # Judged by the slots this request was built with: one already
            # released by another check (a background bus copy) is no longer
            # in the live list, yet its capture is still in the built request.
            live = await self._revalidate_screen_capture_slots(tool_image_slots, tool_bus_frames)
            return live and all(any(slot is held for held in tool_image_slots) for slot in sent)

        return still_valid

    async def _revalidate_screen_capture_slots(self, tool_image_slots, tool_bus_frames=None) -> bool:
        """Recheck screen consent at every provider-request boundary.

        A tool-round sentinel yields control to the outer stream consumer. The
        user can revoke consent while that consumer flushes pre-tool text, so a
        check only inside _run_tool_round is not sufficient for the next model
        request. Keep this check immediately before request construction too.
        """
        if not tool_image_slots:
            return True
        stale = await self._stale_screen_capture_owners(
            tuple(slot[4] for slot in tool_image_slots if len(slot) >= 5)
        )
        if not stale:
            return True
        revoked = []
        retained = []
        for slot in tool_image_slots:
            (revoked if self._screen_slot_is_stale(slot, stale) else retained).append(slot)
        tool_image_slots[:] = retained
        if tool_bus_frames is not None:
            # Bus frames carry no owner, so all screen frames are held back,
            # a still-valid new capture's too: plugins miss that copy, while
            # the model still gets the image. Stricter, never more sent.
            tool_bus_frames[:] = [
                frame for frame in tool_bus_frames if not _is_screen_bus_frame(frame)
            ]
        self._release_tool_image_slots(revoked)
        return False

    async def _run_tool_round(
        self,
        messages,
        assistant_turn,
        tool_calls,
        *,
        tool_image_slots,
        tool_bus_frames,
        generation_is_active,
        log_prefix: str,
        tool_rounds=None,
    ):
        """Execute one tool round for either provider path.

        Appends ``assistant_turn``, then runs each of ``tool_calls`` (built
        by the caller, each provider path with its own ``ToolCall``) and
        appends its ``tool`` reply. Cancellation is
        checked before each call, never between a handler and its record:
        once a handler returned, its side effects happened. An unfinished
        round (cancelled or raising) is settled by
        ``_settle_unfinished_tool_round``. Image turns are appended only for a
        round that finished while its turn was still live, after every reply,
        because OpenAI-compat providers reject assistant(tool_calls) -> tool
        -> user(image) -> tool.

        Returns ``(calls executed, finished while live)``. A round keeps
        those calls in history unless its assistant turn left the history
        meanwhile (``_settle_unfinished_tool_round``); then it is not live
        either, though its calls still count: its text went with its turn.

        ``tool_rounds``, when the caller passes one, gets ``assistant_turn``
        as it is appended: the caller's own rounds, found by identity.
        """
        messages.append(assistant_turn)
        if tool_rounds is not None:
            tool_rounds.append(assistant_turn)
        tool_results: list = []
        image_results: list = []
        revoked_screen_slots: list = []
        recalled_by_message: list[tuple[dict, tuple[str, ...]]] = []
        round_complete = False

        async def revoke_stale_screen_evidence(*, denied: bool = False) -> None:
            # Releases what belongs to an owner that no longer holds: a
            # capture of the new source under a still-valid owner stays. A
            # screen read that itself reported consent, the source or the
            # reply gone (``denied``) releases all screen evidence.
            if tool_image_slots is None:
                return
            if denied:
                stale = None
            else:
                owners = [slot[4] for slot in tool_image_slots if len(slot) >= 5]
                owners += [getattr(item[0], "screen_capture_owner", None) for item in image_results]
                stale = await self._stale_screen_capture_owners(owners)
                if not stale:
                    return
            retained_slots = []
            for slot in tool_image_slots:
                if stale is None or self._screen_slot_is_stale(slot, stale):
                    message = slot[2]
                    if stale is None and not (_is_screen_image_message(message) or _is_screen_result_message(message)):
                        retained_slots.append(slot)
                    else:
                        revoked_screen_slots.append(slot)
                else:
                    retained_slots.append(slot)
            tool_image_slots[:] = retained_slots
            image_results[:] = [
                item for item in image_results
                if not _is_screen_tool_result(item[0]) or (
                    stale is not None
                    and getattr(item[0], "screen_capture_owner", None) is not None
                    and not any(item[0].screen_capture_owner == held for held in stale)
                )
            ]
            if tool_bus_frames is not None:
                tool_bus_frames[:] = [
                    frame for frame in tool_bus_frames if not _is_screen_bus_frame(frame)
                ]

        try:
            for tool_call in tool_calls:
                if not generation_is_active():
                    break
                handler = self.on_tool_call
                if handler is None:
                    # No handler — surface a structured error back so the
                    # model can apologize / abort gracefully.
                    result = ToolResult(
                        call_id=tool_call.call_id, name=tool_call.name,
                        output={"error": "no on_tool_call handler bound"},
                        is_error=True, error_message="no on_tool_call handler bound",
                    )
                else:
                    try:
                        # No await between the generation check and snapshot.
                        # A slow handler must keep this owner after a new turn.
                        tool_call.reply_owner = getattr(self, "_active_reply_owner", None)
                        with _suspend_dialog_slop():
                            result = await handler(tool_call)
                    except Exception as e:
                        logger.exception("%s: on_tool_call '%s' raised", log_prefix, tool_call.name)
                        result = ToolResult(
                            call_id=tool_call.call_id, name=tool_call.name,
                            output={"error": f"{type(e).__name__}: {e}"},
                            is_error=True, error_message=str(e),
                        )
                tool_result_message = {
                    "role": "tool",
                    "tool_call_id": tool_call.call_id,
                    # Store name so Gemini can use it directly: FunctionResponse.name
                    # must exactly match original function_call names. OpenAI compatibility needs no
                    # such field but tolerates it, associating through tool_call_id only.
                    "name": tool_call.name,
                    "content": result.output_as_json_string(),
                }
                if getattr(result, "not_screen_evidence", False):
                    # Another source's tool under the screen reader's name:
                    # internal metadata (never sent) keeps it ordinary.
                    tool_result_message["metadata"] = {"not_screen_evidence": True}
                screen_result = _is_screen_tool_result(result)
                if screen_result and result.is_error:
                    # Error results carry no image or window list; keep them
                    # readable in later turns instead of projecting a receipt.
                    tool_result_message.setdefault("metadata", {})["screen_inspection_error"] = True
                    if (tool_call.name == TOOLKIT_TOOL_NAME and isinstance(result.output, dict)
                            and result.output.get("reason") == "action_not_confirmed"):
                        turn = self._current_context_tool_turn()
                        if turn and turn.unconfirmed_screen is None:
                            turn.unconfirmed_screen = (assistant_turn, tool_result_message)
                elif screen_result:
                    # Mark screen evidence explicitly so ``toolkit`` screen
                    # calls are projected into release receipts across turns
                    # without affecting other ``toolkit`` components (e.g. music).
                    tool_result_message.setdefault("metadata", {})["screen_inspection_result"] = True
                messages.append(tool_result_message)
                tool_results.append(tool_result_message)
                if screen_result and tool_image_slots is not None:
                    if result.is_error and isinstance(result.output, dict) and result.output.get("reason") in (
                        "disabled", "scope_changed", "superseded",
                    ):
                        await revoke_stale_screen_evidence(denied=True)
                if (
                    screen_result and tool_image_slots is not None
                    and not result.is_error
                ):
                    # A failure carries no evidence and stays readable: a
                    # receipt in its place would hide why (e.g. ``disabled``)
                    # and invite the model to call again.
                    receipt = self._released_screen_result_content()
                    # Track text even when image delivery is omitted or the round
                    # is cancelled. Window inventories are only useful this turn.
                    tool_image_slots.append((
                        messages, len(messages) - 1, tool_result_message, receipt,
                        getattr(result, "screen_capture_owner", None),
                    ))
                if getattr(result, "expires_with_reply", False):
                    # Evidence for this reply only: expires when it ends.
                    self._record_context_tool_result(tool_result_message)
                recalled_ids = getattr(result, "recalled_memory_ids", ())
                if recalled_ids:
                    recalled_by_message.append((tool_result_message, tuple(recalled_ids)))
                if getattr(result, "images", None):
                    image_results.append((result, tool_result_message))
                # A later tool in this same batch may await network or disk IO.
                # Recheck every capture owner after each handler returns, so a
                # revoke-then-reenable during that wait still releases prior
                # screenshots, titles and snapshot handles before the next request.
                await revoke_stale_screen_evidence()
            else:
                round_complete = True
        finally:
            # A round that completed while its reply was live is settled too:
            # its results may have landed after a message another turn added
            # meanwhile, and the request view would otherwise drop the call
            # and its result for good. Already contiguous, it stays as is.
            kept = len(tool_results)
            if not round_complete or not generation_is_active() or tool_results:
                kept = self._settle_unfinished_tool_round(messages, assistant_turn, tool_results)
            # Anchor active-recall exclusions strictly to tool-result messages that
            # actually persisted in live history (skipping nonpersistent turns that
            # run on a disposable copy, or rounds dropped by settlement / history wipe).
            # Kept inside ``finally`` so a round cancelled while awaiting a later tool
            # still records the earlier completed ``recall_memory`` result it retained.
            if kept and recalled_by_message and messages is self._conversation_history:
                for tool_msg, memory_ids in recalled_by_message:
                    self.record_recalled_memory_ids(memory_ids, anchor=tool_msg)
            # Settle first: it reinserts this round's original result objects.
            # Releasing earlier would resurrect their titles or duplicate replies.
            released = self._release_tool_image_slots(revoked_screen_slots)
        # A round that left history with its turn (kept nothing) is not live:
        # its images would be orphaned at the end of history.
        live = round_complete and generation_is_active() and (kept or not tool_results)
        if live:
            # Right after the round's last reply, not at the end: a user
            # message another turn saved meanwhile must not come between the
            # round and its images. Never between two replies either, which
            # OpenAI-compat providers reject.
            after = tool_results[-1] if tool_results else None
            # A revoked screen result last in the batch was just replaced;
            # anchor on its replacement, or the images land at the end.
            after = released.get(id(after), after)
            for result, tool_result_message in image_results:
                added = self._append_tool_result_images(
                    messages,
                    result,
                    slots=tool_image_slots,
                    tool_result_message=tool_result_message,
                    bus_frames=tool_bus_frames,
                    insert_after=after,
                )
                if added is not None:
                    after = added
        return len(tool_results), live

    # ------------------------------------------------------------------
    # Tool image channel
    # ------------------------------------------------------------------
    #
    # A tool result carries pixels in ``ToolResult.images`` when -- and only
    # when -- ``LLMSessionManager._route_tool_images`` got a session that can
    # look at them; a session that cannot arrives here with an empty list and
    # an ``_image_warnings`` entry already telling the model it did not see.
    #
    # The picture rides a synthetic user turn appended right after the tool
    # result, because the ``role: tool`` message body must stay a string.
    # That turn is ONE-SHOT: it exists for the follow-up model call inside
    # the tool loop and is swapped for a text placeholder on the way out.
    #
    # It has to be one-shot. ``messages`` here is usually
    # ``_conversation_history`` itself, which has no image eviction, and
    # ``llm_prompt_audit`` renders an image part as a short ``[image]``
    # placeholder when counting tokens — so a frame left behind would be
    # re-uploaded on every later request while looking free to the
    # truncation logic.

    async def prepare_for_tool_images(self, abandon_if=None) -> bool:
        """Point this session at a model that can read a picture.

        Returns whether the session can show the model a frame at all. Called
        by ``LLMSessionManager._route_tool_images`` while a tool result is
        being assembled, so it runs from inside a live tool loop.

        The move is the one ``stream_text`` makes for a dragged-in screenshot:
        a configured vision model wins the rest of the session, because the
        frames stay in history and there is no way back.

        It is refused when it would change which SDK the running loop speaks.
        ``_astream_with_tools`` picks genai or OpenAI-compat once, at entry,
        and then re-invokes the model for the tool results without asking
        again -- flipping the answer underneath it would post genai contents
        to an OpenAI-compat endpoint, or the reverse. Refusing degrades to
        "she could not see it", which the caller already reports to the model.
        """
        vision_model = getattr(self, "vision_model", "") or ""
        if not vision_model:
            # Images go to the chat model, which is expected to read them. Only
            # a client built without an image choice has nothing that can, and
            # a chat model known to reject images (this run) cannot either.
            if getattr(self, "_image_choice", None) is None:
                return False
            from utils.legacy_vision import chat_refuses_images
            return not chat_refuses_images(_chat_route_config(self))
        # Identical model IDs count as already vision-selected only with matching URL/key/protocol
        # routing too. Different vision routes still require switching below.
        if vision_model == self.model and _same_route(
            getattr(self, "vision_base_url", None),
            getattr(self, "vision_api_key", None),
            getattr(self, "vision_provider_type", None),
            getattr(self, "base_url", None),
            getattr(self, "api_key", None),
            getattr(self, "provider_type", None),
        ) and str(getattr(self, "vision_api_protocol", "") or "") == str(getattr(self, "api_protocol", "") or ""):
            _note_legacy_vision(self, "offline tool image")
            return True
        on_genai = bool(
            getattr(self, "_use_genai_sdk", False)
            and not getattr(self, "_genai_tools_unsupported", False)
        )
        if _should_use_genai_sdk(
            vision_model, self.vision_base_url,
            dialect=getattr(self, "vision_api_protocol", ""),
        ) != on_genai:
            logger.warning(
                "Tool image: not switching to vision model %s mid tool loop, "
                "it sits on the other transport (current=%s)",
                vision_model,
                "genai" if on_genai else "openai-compat",
            )
            return False
        try:
            # ``abandon_if`` lets a tool result whose reply went stale while
            # the vision client was being built leave the session as it was.
            if abandon_if is None:
                await self.switch_model(vision_model, use_vision_config=True)
            elif await self.switch_model(
                vision_model, use_vision_config=True, abandon_if=abandon_if,
            ) is False:
                return False
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # The conversation model is mid-turn waiting for this tool result.
            # A vision endpoint that will not come up has to become something
            # she can say, not an exception that turns a tool call that
            # actually succeeded into an error result.
            logger.warning(
                "Tool image: switching to vision model %s failed: %s: %s",
                vision_model, type(e).__name__, e,
            )
            return False
        _note_legacy_vision(self, "offline tool image")
        return True

    def _tool_image_locale(self) -> str:
        """Resolve the locale for one injected tool-image turn.

        The session locale is only reachable from an instance: it arrives as
        the ``user_language_provider`` callable the manager hands to
        ``OmniOfflineClient.__init__``, which is why the default caption is no
        longer a class attribute. Same guarded call as
        ``utils.slop_filter.resolve_dialog_slop_lang`` -- a provider that
        raises must not take down a tool loop that otherwise succeeded, and
        ``normalize_tool_image_locale`` resolves ``None`` to the app's global
        language.
        """
        provider = getattr(self, "_user_language_provider", None)
        user_language = None
        if callable(provider):
            try:
                user_language = provider()
            except Exception as e:
                logger.debug(
                    "Tool image: user language provider failed (%s: %s); "
                    "falling back to the global language",
                    type(e).__name__, e,
                )
        return normalize_tool_image_locale(user_language)

    def _append_tool_result_images(
        self,
        messages,
        result,
        *,
        slots=None,
        bus_frames=None,
        tool_result_message=None,
        insert_after=None,
    ):
        """Append one multimodal user turn carrying every image in ``result``.

        No-op when the tool returned none, which is the overwhelmingly common
        case — nothing is allocated and no slot is recorded. With
        ``insert_after`` (a message in ``messages``, found by identity) the
        turn goes right after it instead of at the end. Returns the turn, or
        None when nothing was added.
        """
        images = getattr(result, "images", None)
        if not images:
            return None

        # Once per turn: every string below has to come out in one language,
        # and the provider is a live callable that could answer differently
        # between the caption and the placeholder built from the same result.
        lang = self._tool_image_locale()

        if slots is None:
            slots = getattr(self, "_pending_tool_image_slots", None)
            if slots is None:
                slots = []
                self._pending_tool_image_slots = slots

        used_count = 0
        used_b64_bytes = 0
        for slot in slots:
            _messages, _index, image_message, _placeholder = slot[:4]
            if image_message.get("role") != "user":
                continue
            for part in image_message.get("content", []):
                if part.get("type") != "image_url":
                    continue
                url = part.get("image_url", {}).get("url", "")
                if not isinstance(url, str):
                    continue
                used_count += 1
                used_b64_bytes += len(url.rsplit(",", 1)[-1])

        # Screen inspection needs overview + window + crop + one re-check.
        # Other tools retain their existing image-count and byte budgets.
        if _is_screen_tool_result(result):
            from main_logic.screen_inspection import MAX_IMAGES as image_limit
        else:
            image_limit = _TOOL_IMAGE_TURN_MAX_COUNT
        content = []
        omitted_count = 0
        for img in images:
            image_b64_bytes = len(img.data_b64)
            if (
                used_count >= image_limit
                or used_b64_bytes + image_b64_bytes
                > _TOOL_IMAGE_TURN_MAX_B64_BYTES
            ):
                logger.warning(
                    "Dropping tool image beyond turn budget: tool=%s, "
                    "used_count=%d, used_b64_bytes=%d",
                    result.name,
                    used_count,
                    used_b64_bytes,
                )
                omitted_count += 1
                continue
            content.append({
                "type": "image_url",
                "image_url": {"url": f"data:{img.mime};base64,{img.data_b64}"},
            })
            # Staged, not published: this only means the pixels are in the
            # outgoing list. The tool loop publishes them once the provider
            # answers the request that carries them. Staged HERE rather than
            # over ``result.images`` so the turn budget's drops never reach
            # the bus -- an omitted image was never sent.
            if bus_frames is not None:
                tool_label = str(result.name or "unknown")
                if _is_screen_tool_result(result):
                    bus_frames.append((img.data_b64, img.mime, tool_label, True))
                else:
                    bus_frames.append((img.data_b64, img.mime, tool_label))
            # Keep each instruction adjacent to the image it describes.
            # Always caption: several providers reject bare image parts.
            instruction = (
                img.vision_prompt.strip()
                or _loc(TOOL_IMAGE_DEFAULT_CAPTION, lang)
            )
            tool_name = str(result.name or "unknown")
            call_id = str(result.call_id or "unknown")
            caption = _loc(TOOL_IMAGE_CAPTION, lang).format(
                tool_name=tool_name,
                call_id=call_id,
                instruction=instruction,
            )
            content.append({"type": "text", "text": caption})
            used_count += 1
            used_b64_bytes += image_b64_bytes

        if omitted_count:
            result.add_image_warnings(
                _loc(TOOL_IMAGE_OMITTED_WARNING, lang).format(
                    count=omitted_count
                )
            )
            # Tool results are serialized before image turns so that all
            # role=tool messages stay adjacent. Refresh the matching message
            # after annotating the result to make the omission model-visible.
            if isinstance(tool_result_message, dict):
                tool_result_message["content"] = result.output_as_json_string()

        if not content:
            return None

        from utils.llm_client import CACHE_EPHEMERAL_KEY

        # Tool-image turns are one-shot (swapped for a text placeholder on exit),
        # so mark them ephemeral so BP2 stays on the durable user history turn.
        message = {
            "role": "user",
            "content": content,
            "metadata": {CACHE_EPHEMERAL_KEY: True},
        }
        if _is_screen_tool_result(result):
            # Internal metadata survives history serialization but is omitted
            # from provider messages. A concurrent new turn can now release its
            # request view without mutating the old provider's in-flight image.
            message["metadata"]["screen_inspection_image"] = True
        index = len(messages)
        if insert_after is not None:
            after = _find_by_identity(messages, -1, insert_after)
            if after >= 0:
                index = after + 1
        messages.insert(index, message)

        # Remember the list too: a ``prompt_ephemeral`` reply that is not kept
        # runs the tool loop over a copy rather than ``_conversation_history``,
        # so an index alone would point into the wrong history.
        output = result.output if isinstance(result.output, dict) else {}
        shot_id = output.get("shot_id")
        recall_hint = output.get("recall_hint")
        recall_suffix = ""
        if isinstance(shot_id, str) and shot_id.strip():
            recall_suffix = _loc(TOOL_IMAGE_RECALL_HANDLE, lang).format(
                shot_id=shot_id.strip()
            )
            if isinstance(recall_hint, str) and recall_hint.strip():
                recall_suffix += _loc(TOOL_IMAGE_RECALL_HINT, lang).format(
                    recall_hint=recall_hint.strip()
                )
        placeholder = _loc(TOOL_IMAGE_HISTORY_PLACEHOLDER, lang).format(
            tool_name=result.name, recall_suffix=recall_suffix,
        )
        if _is_screen_tool_result(result):
            placeholder = screen_text("released", lang)
        slots.append((messages, index, message, placeholder))
        return message

    def _release_tool_image_slots(self, slots=None) -> dict:
        """Release image turns and transient screen results, keeping call pairing.

        Called from the exit of both tool loops (``finally``, so an abandoned
        generator still cleans up). Identity is re-checked before writing:
        another path may have rebuilt or truncated the history underneath us,
        and a blind index write would corrupt an unrelated message.

        Returns ``{id(original): replacement}`` for the messages it replaced,
        so a caller still holding an original can find its place again.
        """
        replaced: dict = {}
        if slots is None:
            slots = getattr(self, "_pending_tool_image_slots", None)
        if not slots:
            return replaced
        for slot in slots:
            messages, index, message, placeholder = slot[:4]
            try:
                # A settled concurrent tool round or a cancelled reply commit
                # may have shifted the turn; identity finds it again.
                index = _find_by_identity(messages, index, message)
                if index >= 0:
                    messages[index] = _released_slot_message(message, placeholder)
                    replaced[id(message)] = messages[index]
            except Exception as e:
                logger.warning("Releasing a tool image slot failed (ignored): %s", e)
        slots.clear()
        return replaced

    def _tool_rounds_spent(self, tool_iter: int, slots, request=None) -> bool:
        """Whether round ``tool_iter`` is past this reply's tool budget.

        ``max_tool_iterations`` for every reply; a reply whose request
        actually carries a screen image may continue to
        ``screen_tool_iterations``. An imageless screen result (an invalid
        request, a text-only receipt) keeps its slot for consent rechecks and
        release but earns no extra rounds. Revoked image slots are already
        gone from ``slots``. ``request`` returns the projected request: a
        user message saved meanwhile turns earlier screen images into
        receipts there, and a slot alone would still count them. Shared by
        both tool loops.
        """
        if tool_iter < self.max_tool_iterations:
            return False
        if tool_iter >= getattr(self, "screen_tool_iterations", self.max_tool_iterations):
            return True
        if not self._has_tool_image_slots(slots or ()):
            return True
        if request is None:
            return False
        # A released image keeps its screen marker on a text placeholder;
        # only an image part still in the request counts.
        return not any(
            isinstance(message, dict) and message.get("role") == "user"
            and _is_screen_image_message(message)
            and self._messages_carry_images([message])
            for message in request()
        )

    @staticmethod
    def _has_tool_image_slots(slots) -> bool:
        """Whether a delivered screen image is among ``slots``.

        Text receipts and other tools' images do not count: only screen reads
        earn the extra tool rounds (see ``_tool_rounds_spent``).
        """
        return any(
            slot[2].get("role") == "user" and _is_screen_image_message(slot[2])
            for slot in slots
        )

    def _released_screen_result_content(self) -> str:
        """Keep a short valid tool reply without stale titles or snapshot handles."""
        return json.dumps({
            "status": "released",
            "message": screen_text("released", self._tool_image_locale()),
        }, ensure_ascii=False)

    async def _notify_reasoning_active(self) -> None:
        """Tell the host that the model is emitting reasoning / thinking chunks, so
        the chat can show a thinking-dots bubble even on a non-Focus turn whose
        provider reasons internally. The reasoning TEXT is still filtered out at the
        call site — only this boolean pulse escapes. Pulses once per stream: it
        records the current stream's seq as the pulse owner and no-ops while that
        same seq still owns the pulse, so the three filter points can call it
        blindly. Best-effort: a callback failure must never disturb the stream.

        getattr defaults guard ``__new__`` test stubs that bypass ``__init__``."""
        cur = getattr(self, "_reasoning_stream_seq", 0)
        if getattr(self, "_reasoning_active_pulse_seq", None) == cur:
            return  # already pulsed for THIS stream
        self._reasoning_active_pulse_seq = cur
        cb = getattr(self, "on_thinking_active", None)
        if cb is None:
            return
        try:
            await cb(True)
        except Exception as e:
            logger.debug("on_thinking_active(True) callback failed (ignored): %s", e)

    def _begin_reasoning_stream(self) -> int:
        """Open a new reasoning-pulse scope for one stream and return its ownership
        token. Bumps the seq so this stream's first reasoning chunk re-pulses and
        so an older interleaving stream's clear can't fire for this scope. Crucially
        does NOT touch ``_reasoning_active_pulse_seq`` — that single source of truth
        stays owned by whoever last lit the bubble, so a preempted older stream can
        still clear its own pulse (Codex P2). Called at the top of both stream entry
        points (stream_text and prompt_ephemeral)."""
        self._reasoning_stream_seq = getattr(self, "_reasoning_stream_seq", 0) + 1
        return self._reasoning_stream_seq

    def _notify_response_start(self) -> None:
        """Tell the host a reply's LLM request is about to go out.

        Called in both stream entry points (stream_text and prompt_ephemeral)
        once a reply is sure to be attempted. Synchronous on purpose: it must
        not open an await window in prompt_ephemeral between its decline check
        and the reply begin. Best-effort: a callback failure must never disturb
        the stream. getattr default guards ``__new__`` test stubs that bypass
        ``__init__``."""
        cb = getattr(self, "on_response_start", None)
        if cb is None:
            return
        try:
            cb()
        except Exception as e:
            logger.debug("on_response_start callback failed (ignored): %s", e)

    async def _notify_reasoning_done(self, owner_seq: Optional[int] = None) -> None:
        """Symmetric clear for ``_notify_reasoning_active``: push the bubble back to
        False when THIS stream still owns the active pulse. Required for callers
        without an external unconditional clear — ``prompt_ephemeral``'s proactive /
        greeting / avatar turns clear the bubble only when a visible token reaches
        ``send_character_response``; a turn that reasons but commits no text (safety /
        empty / tool-only) would otherwise leave the bubble stuck on (Codex P2).
        ``stream_text``'s Focus path is cleared by core's own unconditional finally
        instead (it must also clear the Focus pre-pulse, which fires with no
        reasoning chunk), so this is wired into ``prompt_ephemeral``'s finally only.

        ``owner_seq`` is the token from this stream's ``_begin_reasoning_stream``.
        The clear fires only when ``_reasoning_active_pulse_seq`` still equals it:
          - a NEWER stream that already re-pulsed took ownership (seq differs) → we
            must NOT clear the bubble it is reasoning under;
          - but if the newer stream merely STARTED (bumped seq) without pulsing yet,
            ownership is still ours, so we correctly clear our own pulse rather than
            leaking it (the bug a shared per-stream boolean would have caused).
        Idempotent; getattr defaults guard ``__new__`` test stubs."""
        active = getattr(self, "_reasoning_active_pulse_seq", None)
        if active is None:
            return
        if owner_seq is not None and active != owner_seq:
            return
        self._reasoning_active_pulse_seq = None
        cb = getattr(self, "on_thinking_active", None)
        if cb is None:
            return
        try:
            await cb(False)
        except Exception as e:
            logger.debug("on_thinking_active(False) clear failed (ignored): %s", e)

    async def _astream_with_tools(self, messages, **overrides):
        """Polymorphic streaming entry point. Yields ``LLMStreamChunk``
        objects (text + finish_reason); tool calls are intercepted and
        executed transparently — caller never sees ``tool_call_deltas``.

        Routing:
        - Native Gemini (``_use_genai_sdk``): dispatches to
          ``_astream_genai_with_tools`` and on tools-related failures sets
          ``_genai_tools_unsupported`` so subsequent calls degrade to the
          OpenAI-compat path, which carries ``tools`` too.
        - Otherwise: ``_astream_openai_with_tools``.

        ``_before_fallback_request`` (optional, synchronous) runs right before
        a failed Gemini attempt falls back to OpenAI-compat within the same
        call. The caller already checked its request before this call; the
        fallback is a fresh request that may be the first to reach a provider.
        """
        # Each route checks this ephemeral guard before dispatch. Never
        # forward it as a model parameter.
        before_request = overrides.pop("_before_request", None)
        before_fallback_request = overrides.pop("_before_fallback_request", None)
        tool_leak_filter = overrides.pop("_tool_leak_filter", None)
        tool_leak_provider = overrides.pop("_tool_leak_provider", None)
        tool_image_slots = overrides.pop("_tool_image_slots", None)
        tool_bus_frames = overrides.pop("_tool_bus_frames", None)
        tool_frames_turn_id = overrides.pop("_tool_frames_turn_id", None)
        tool_rounds = overrides.pop("_tool_rounds", None)
        response_generation = overrides.pop("_response_generation", None)
        instruction = overrides.pop("_instruction", None)
        # One list for both attempts, so a fallback knows how many rounds the
        # Gemini attempt already ran.
        if tool_rounds is None:
            tool_rounds = []
        rounds_at_start = len(tool_rounds)
        # Loop rounds the Gemini attempt completed, those whose tool calls
        # all came back nameless (no recorded round) included.
        genai_rounds_used = {}
        if self._use_genai_sdk and not self._genai_tools_unsupported:
            if before_request is not None and not before_request():
                return
            # Track whether Gemini yielded text upstream this turn. After text appears,
            # falling back to OpenAI compatibility would show users concatenated partial Gemini
            # output + regenerated OpenAI output in one turn.
            # Raise upstream so stream_text retries/discards through standard bubble-clearing /
            # response_discarded notification.
            genai_emitted_text = False
            try:
                async for chunk in self._astream_genai_with_tools(
                    messages,
                    _tool_leak_filter=tool_leak_filter,
                    _tool_leak_provider=tool_leak_provider,
                    _tool_image_slots=tool_image_slots,
                    _tool_bus_frames=tool_bus_frames,
                    _tool_frames_turn_id=tool_frames_turn_id,
                    _tool_rounds=tool_rounds,
                    _tool_rounds_used=genai_rounds_used,
                    _response_generation=response_generation,
                    _instruction=instruction,
                    **overrides,
                ):
                    if getattr(chunk, "content", None):
                        genai_emitted_text = True
                    yield chunk
                return
            except _GenaiToolsUnsupported as e:
                logger.warning(
                    "genai SDK declined tools (%s) — falling back to OpenAI-compat (tools disabled)",
                    e,
                )
                self._genai_tools_unsupported = True
                if genai_emitted_text:
                    # Text already emitted: retain permanent-disable flags but never silently concatenate;
                    # upstream retries with attempt+1, next time entering
                    # OpenAI compatibility directly because _genai_tools_unsupported=True.
                    raise
                if tool_leak_filter is not None:
                    tool_leak_filter.reset()
            except Exception as e:
                # Account/safety rejections apply to the upstream provider itself;
                # do not double-submit the same blocked request via OpenAI-compat
                # fallback before surfacing the failure cleanly.
                err_lower = str(e).lower()
                if (
                    _is_api_key_rejected_error(e)
                    or _extract_safety_violation_error_code(e) is not None
                    or "欠费" in err_lower
                    or "standing" in err_lower
                ):
                    raise
                # Don't break user requests on transient genai SDK errors —
                # log loudly and fall through. ``_genai_tools_unsupported``
                # stays False so the next turn retries genai (transient
                # 5xx / 429 shouldn't permanently downgrade).
                logger.error("genai SDK path errored, falling back this turn: %s", e)
                if genai_emitted_text:
                    # Likewise emitted text forbids silent fallback; raise for retries to
                    # clear bubbles and restart at attempt+1. Next attempt still tries
                    # genai because transient failures do not flip _genai_tools_unsupported.
                    raise
                generation_is_active = _generation_check(self, response_generation)
                if not generation_is_active():
                    return
                self._last_finish_reason = None
                self._last_block_reason = None
                if tool_leak_filter is not None:
                    tool_leak_filter.reset()
            if callable(before_fallback_request):
                before_fallback_request()
        async for chunk in self._astream_openai_with_tools(
            messages,
            _before_request=before_request,
            _tool_leak_filter=tool_leak_filter,
            _tool_leak_provider=tool_leak_provider,
            _tool_image_slots=tool_image_slots,
            _tool_bus_frames=tool_bus_frames,
            _tool_frames_turn_id=tool_frames_turn_id,
            _tool_rounds=tool_rounds,
            _tool_rounds_before=max(
                len(tool_rounds) - rounds_at_start, genai_rounds_used.get("count", 0)
            ),
            _response_generation=response_generation,
            _instruction=instruction,
            **overrides,
        ):
            yield chunk

    async def _astream_visible_with_tools(self, messages, **overrides):
        # Callers may own slots, essential rather than optional tidiness: outer retry ladders (stream_text /
        # prompt_ephemeral) reuse _conversation_history across attempts, while finally below
        # replaces image turns with text placeholders. After retryable failure, assistant
        # tool_calls and results remain but pixels disappear, making successful retries
        # assume the model already saw images.
        #
        # Callers supplying slots release them in **their own** finally; others retain
        # existing local create/clear ownership.
        owned_tool_image_slots = overrides.pop("_tool_image_slots", None)
        tool_image_slots = (
            [] if owned_tool_image_slots is None else owned_tool_image_slots
        )
        # Same lifetime/path/**ownership** as slots: retaining slots across attempts without this buffer means
        # successful retries deliver pixels to providers but no bus copies;
        # attempt-1 frames disappear with that call, while attempt-2 tool loops usually do not
        # repeat because tool_calls/results already exist and models answer directly.
        #
        # Never attach to self: stream_text and prompt_ephemeral tool loops may coexist;
        # session-shared lists let B requests falsely confirm delivery of
        # A images.
        owned_tool_bus_frames = overrides.pop("_tool_bus_frames", None)
        tool_bus_frames = (
            [] if owned_tool_bus_frames is None else owned_tool_bus_frames
        )
        tool_frames_turn_id = overrides.pop("_tool_frames_turn_id", None)
        tool_names = {
            tool.name for tool in getattr(self, "_tool_definitions", [])
            if getattr(tool, "name", None)
        }
        leak_filter = ToolLeakFilter(tool_names=tool_names)
        provider = getattr(self, "base_url", None) or getattr(self, "model", None)

        def _finalize_filter_chunk():
            visible, event = leak_filter.finalize()
            if event:
                log_tool_leak_filtered(event, provider=provider)
            if not visible:
                return None
            chunk = LLMStreamChunk(content=visible)
            setattr(chunk, "_tool_leak_filtered", True)
            return chunk

        try:
            async for chunk in self._astream_with_tools(
                messages,
                _tool_leak_filter=leak_filter,
                _tool_leak_provider=provider,
                _tool_image_slots=tool_image_slots,
                _tool_bus_frames=tool_bus_frames,
                _tool_frames_turn_id=tool_frames_turn_id,
                **overrides,
            ):
                if getattr(chunk, "_tool_leak_filtered", False):
                    yield chunk
                    continue
                content = getattr(chunk, "content", None)
                if content:
                    chunk.content = self._filter_tool_leak_content(content, leak_filter, provider=provider)
                    setattr(chunk, "_tool_leak_filtered", True)
                yield chunk
        except Exception:
            chunk = _finalize_filter_chunk()
            if chunk is not None:
                yield chunk
            raise
        finally:
            # Every model call that needed the pixels has happened by now: this
            # is the join point of the genai and OpenAI-compat tool loops, and
            # of both callers (``stream_text`` and ``prompt_ephemeral``). In a
            # ``finally`` so an abandoned generator (GeneratorExit) still drops
            # the base64 out of history.
            #
            # Skipped when the caller owns the list: for them "every model call
            # that needed the pixels" is not true yet -- their next attempt is
            # one, and it will read this same history. They release in their own
            # finally, which is equally GeneratorExit-proof and one scope wider.
            if owned_tool_image_slots is None:
                self._release_tool_image_slots(tool_image_slots)

        chunk = _finalize_filter_chunk()
        if chunk is not None:
            yield chunk

    def _gate_tool_calls(self, calls: list, call_gate: tuple) -> set:
        """The names among ``calls`` that ``prompt_ephemeral``'s ``may_call``
        allows; the others are recorded as dropped. Both tool loops ask before
        anything is executed, saved or reported to the round hooks, and end
        the turn when nothing is left to run.

        ``calls`` are ``(name, extra_content)``. Gemini signs only the first of
        parallel calls and refuses a saved round whose first call is unsigned;
        a signature cannot move to another call. So when the signed one goes
        and an unsigned one would lead the round, all of them go."""
        may_call, dropped, _never_ran = call_gate
        names = [name for name, _extra in calls]
        kept = [(name, extra) for name, extra in calls if may_call(name)]
        if kept and not kept[0][1] and any(extra for _name, extra in calls):
            kept = []
        allowed = {name for name, _extra in kept}
        turned_away = [name for name in names if name not in allowed]
        if turned_away or not names:
            dropped.extend(turned_away or ["unnamed"])
            logger.info(
                "OmniOfflineClient: dropped tool call(s) outside this turn's scope: %s",
                turned_away or ["unnamed"],
            )
        return allowed

    def _filter_tool_leak_content(
        self,
        content: str,
        leak_filter: ToolLeakFilter,
        *,
        provider: str | None = None,
    ) -> str:
        visible, event = leak_filter.feed(content)
        if event:
            log_tool_leak_filtered(event, provider=provider)
        return visible

    async def _astream_openai_with_tools(self, messages, *, _before_request=None, **overrides):
        """OpenAI Chat Completions tool loop. Streams text chunks; on
        ``finish_reason == "tool_calls"`` runs the tools, appends the
        results to ``messages``, and re-invokes — up to
        ``self.max_tool_iterations`` tool rounds (``screen_tool_iterations``
        once the request carries a screen image; ``_tool_rounds_spent``),
        then one forced answer without tools."""
        tool_leak_filter = overrides.pop("_tool_leak_filter", None)
        tool_leak_provider = overrides.pop("_tool_leak_provider", None)
        tool_image_slots = overrides.pop("_tool_image_slots", None)
        tool_bus_frames = overrides.pop("_tool_bus_frames", None)
        tool_frames_turn_id = overrides.pop("_tool_frames_turn_id", None)
        call_gate = overrides.pop("_call_gate", None)
        tool_rounds, instruction, request_view, card = self._turn_request_view(overrides)
        proposal = instruction.proposal if isinstance(instruction, TurnContext) else None
        response_generation = overrides.pop("_response_generation", None)

        generation_is_active = _generation_check(self, response_generation)

        if not generation_is_active():
            return
        tools_payload = self._openai_tools_payload() if overrides.pop("_allow_tools", True) else None
        if tools_payload and getattr(self, "_openai_tools_unsupported_with_images", False):
            # Revoked screen evidence is released first, so the check below
            # sees the request the first round will send.
            await self._revalidate_screen_capture_slots(tool_image_slots, tool_bus_frames)
            if not generation_is_active():
                return
        if (
            tools_payload
            and getattr(self, "_openai_tools_unsupported_with_images", False)
            # Judge the request actually sent: it carries a proactive turn's
            # instruction images, and earlier turns' screen evidence is
            # already projected to receipts there.
            and self._messages_carry_images(request_view(messages, images_only=True))
        ):
            tools_payload = None
        if tools_payload:
            overrides.setdefault("tools", tools_payload)
        else:
            # Belt-and-suspenders: never leak tool_choice without tools.
            overrides.pop("tool_choice", None)
            overrides.pop("tools", None)

        # Accumulate actually executed tool-call counts across iterations: zero differs from nonzero in cap logs,
        # distinguishing entirely unnamed fragments from ordinary budget exhaustion.
        executed_tool_calls = 0
        # Whether zero-execution with already-streamed text exited early, mirroring genai:
        # cap logs must not falsely claim iterations exhausted.
        zero_exec_break = False
        # The cap that ended the loop, for its log line: the round count at the
        # break, taken then (a later look at the request may see a released image).
        round_cap = getattr(self, "screen_tool_iterations", self.max_tool_iterations)
        # Rounds a failed Gemini attempt of this same call already ran: the
        # fallback continues their count instead of starting a new budget.
        rounds_before = min(overrides.pop("_tool_rounds_before", 0), round_cap)
        for tool_iter in range(rounds_before, round_cap):
            if not generation_is_active():
                return
            await self._revalidate_screen_capture_slots(tool_image_slots, tool_bus_frames)
            if not generation_is_active():
                return
            if self._tool_rounds_spent(tool_iter, tool_image_slots, lambda: request_view(messages, preview=True)):
                round_cap = tool_iter
                break
            deltas_per_chunk: list = []
            finish_reason: Optional[str] = None
            # Accumulate text yielded upstream this round for assistant history alongside
            # finish_reason=tool_calls. OpenAI Chat Completions permits one
            # turn with both content and tool_calls, and compatible providers actually emit
            # text before tools. Fully symmetric with Gemini.
            streamed_text_buffer = ""
            # This thinking model's reasoning chain must accompany assistant tool_calls
            # history on finish_reason=tool_calls, or some providers return next-turn
            # 400 (reasoning_content must be passed back). Always empty on ordinary endpoints.
            streamed_reasoning_buffer = ""
            # Tool images injected last round are confirmed delivered only this round.
            tool_frames_published = False
            async for chunk in self._astream_declining_tools(
                # Rebuilt for the retry-after-tools-refusal too, after a fresh
                # consent check: a screen capture released while the refused
                # request was pending must not ride the retry.
                lambda with_tools: request_view(messages, with_tools=with_tools),
                overrides,
                response_generation=response_generation,
                before_request=_before_request,
                card=card,
                before_retry=lambda: self._revalidate_screen_capture_slots(
                    tool_image_slots, tool_bus_frames
                ),
                make_cache_retry_guard=lambda: self._screen_cache_retry_guard(
                    tool_image_slots, tool_bus_frames
                ),
                rounds_spent=lambda: self._tool_rounds_spent(
                    tool_iter, tool_image_slots, lambda: request_view(messages, preview=True)
                ),
            ):
                if not tool_frames_published:
                    # Any chunk counts, not only content-bearing chunks: astream is lazy,
                    # sending only on first __anext__. Receiving a chunk proves
                    # providers accepted requests carrying previous-round tool images.
                    tool_frames_published = True
                    await self._publish_answered_tool_frames(
                        tool_image_slots, tool_bus_frames, turn_id=tool_frames_turn_id
                    )
                if not generation_is_active():
                    # The provider answered the request, so what it carried
                    # was delivered even though the turn is cancelled: the
                    # frames are published above, and callers get one empty
                    # chunk so they publish their own pending bus copies.
                    yield _answered_chunk()
                    return
                if proposal is not None:
                    if chunk.tool_call_deltas:
                        proposal.invalidate()
                    if getattr(chunk, "reasoning_content", None):
                        proposal.thought(chunk.reasoning_content)
                    if chunk.content:
                        chunk.content = proposal.feed(chunk.content)
                if getattr(chunk, "content", None):
                    if tool_leak_filter is not None:
                        chunk.content = self._filter_tool_leak_content(
                            chunk.content, tool_leak_filter, provider=tool_leak_provider
                        )
                        setattr(chunk, "_tool_leak_filtered", True)
                    streamed_text_buffer += chunk.content
                if getattr(chunk, "reasoning_content", None):
                    streamed_reasoning_buffer += chunk.reasoning_content
                    # Pulse the thinking bubble on ANY chunk carrying reasoning,
                    # BEFORE the pure-reasoning skip below — a thinking provider
                    # can pack reasoning_content onto the SAME delta as a
                    # tool_call_delta / finish_reason (the OpenAI adapter keeps
                    # them in one LLMStreamChunk), and a reasoning tool-call turn
                    # has no visible token to show feedback otherwise (Codex P2).
                    await self._notify_reasoning_active()
                    if not generation_is_active():
                        # Reasoning chunks are never yielded, so callers may
                        # not have seen this answered request yet: hand them
                        # the empty chunk they publish on (see above).
                        yield _answered_chunk()
                        return
                if chunk.tool_call_deltas:
                    deltas_per_chunk.append(chunk.tool_call_deltas)
                if chunk.finish_reason:
                    if not (_is_safety_violation_signal(finish_reason) and chunk.finish_reason == "stop"):
                        finish_reason = chunk.finish_reason
                # Empty-completion diagnostics: record latest finish_reason and prompt_tokens
                # for upper stream_text / prompt_ephemeral fallback warnings.
                # Only terminal usage chunks contain prompt_tokens, not earlier text chunks.
                if chunk.usage_metadata:
                    pt = chunk.usage_metadata.get("prompt_tokens")
                    if pt:
                        self._last_prompt_tokens = pt
                # Reasoning-only chunks, emitted first by thinking models without content,
                # tool deltas / finish / usage, accumulate above without downstream forwarding:
                # stream_text records TTFT on the first yielded chunk, so forwarding
                # reasoning-only mislabels first reasoning tokens as first text, skewing latency telemetry downward.
                if (
                    getattr(chunk, "reasoning_content", None)
                    and not getattr(chunk, "content", None)
                    and not chunk.tool_call_deltas
                    and not chunk.finish_reason
                    and not chunk.usage_metadata
                ):
                    # Pure reasoning-only chunk: already pulsed above; drop it so
                    # the first-token TTFT telemetry is not fooled by reasoning tokens.
                    continue
                # Always yield text chunks: even tool-only turns may emit usage chunks and empty
                # content before finish_reason=tool_calls.
                yield chunk
            if not generation_is_active():
                return
            if proposal is not None and (tail := proposal.end(finish_reason)):
                streamed_text_buffer += tail
                yield LLMStreamChunk(content=tail)
            # Record this attempt's final finish_reason for upstream empty-completion
            # fallback warnings: safety / length / content_filter / stop can all
            # accompany empty content, crucial evidence for Gemini-via-OpenAI-compat silent
            # completions.
            self._last_finish_reason = finish_reason
            if "tools" not in overrides:
                # Endpoint rejected tools and request was resent without them; never enter tool handling again.
                tools_payload = None
            if (
                not streamed_text_buffer
                and not deltas_per_chunk
                and finish_reason != "tool_calls"
            ):
                # Dedicated INFO line supplies empty-completion evidence, including tool_iter/model;
                # combined with warnings, reconstruct which turn/attempt safety-blocked or
                # length-truncated. Defensive getattr supports __new__ test stubs bypassing
                # __init__, supplying model / _last_prompt_tokens defaults.
                logger.info(
                    "OmniOfflineClient(openai): empty completion finish_reason=%s "
                    "tool_iter=%d model=%s prompt_tokens=%s",
                    finish_reason, tool_iter,
                    getattr(self, "model", None),
                    getattr(self, "_last_prompt_tokens", None),
                )
            if call_gate is not None and deltas_per_chunk:
                from utils.llm_client import ChatOpenAI as _ChatOpenAI
                allowed_names = self._gate_tool_calls(
                    [(call.name, call.extra_content) for call in _ChatOpenAI.collect_tool_calls(deltas_per_chunk)],
                    call_gate,
                )
                if not allowed_names:
                    return
            if (
                finish_reason == "tool_calls"
                and deltas_per_chunk
                and tools_payload
                and self._has_tool_handler()
            ):
                if tool_leak_filter is not None:
                    tail, event = tool_leak_filter.finalize()
                    if event:
                        log_tool_leak_filtered(event, provider=tool_leak_provider)
                    if tail:
                        streamed_text_buffer += tail
                        tail_chunk = LLMStreamChunk(content=tail)
                        setattr(tail_chunk, "_tool_leak_filtered", True)
                        yield tail_chunk
                    tool_leak_filter.reset()
                # Confirmed tool turn: signal buffered callers such as QQ plugins to discard
                # pre-tool text before execution, independent of handler invocation.
                # Unnamed fragments may filter calls to empty and never invoke handlers,
                # so handler-entry-only cleanup misses that path entirely.
                await self._notify_tool_round_start()
                # ChatOpenAI is the right import even though we're outside
                # ChatOpenAI — `collect_tool_calls` is a staticmethod.
                from utils.llm_client import ChatOpenAI as _ChatOpenAI
                from utils.llm_client import LLMStreamChunk as _LLMStreamChunk
                calls = _ChatOpenAI.collect_tool_calls(deltas_per_chunk)
                if call_gate is not None:
                    calls = [call for call in calls if call.name in allowed_names]
                executed_this_round = await self._execute_and_append_openai_tool_calls(
                    messages, calls,
                    # Strip any leaked <think> CoT before it lands in history:
                    # the streaming guard (ThinkingStreamStripper) only protects
                    # TTS/UI; this assembled pre-tool text is persisted raw to the
                    # assistant tool-call turn, so a leak-prone Focus turn would
                    # otherwise carry CoT into the next turn's context. No-op on
                    # clean replies (no think tag present).
                    assistant_text=strip_thinking_segments(streamed_text_buffer),
                    assistant_reasoning=streamed_reasoning_buffer,
                    tool_image_slots=tool_image_slots,
                    tool_bus_frames=tool_bus_frames,
                    generation_is_active=generation_is_active,
                    tool_rounds=tool_rounds,
                    call_gate=call_gate,
                )
                if not generation_is_active():
                    # Calls that ran before the cancellation stay in history
                    # with their results; tell the caller the pre-tool text
                    # is persisted so it is not committed a second time.
                    if executed_this_round:
                        yield _LLMStreamChunk(content="", tool_round_persisted=True)
                    return
                executed_tool_calls += executed_this_round
                if executed_this_round:
                    # Notify upstream stream_text that pre-tool text + tool_calls
                    # persisted in assistant history, allowing final-segment
                    # buffer clearing so final AIMessage append does not duplicate
                    # pre-tool text.
                    #
                    # Zero-execution turns without history writes emit no sentinel:
                    # it promises pre-tool text persisted, false here;
                    # emitting would leave text absent from tool_calls and skipped by final
                    # AIMessage, losing it from history entirely.
                    yield _LLMStreamChunk(content="", tool_round_persisted=True)
                elif (
                    streamed_text_buffer
                    and getattr(self, "on_tool_round_start", None) is None
                ):
                    # Zero execution leaves messages unchanged, so another iteration adds no information,
                    # only replaying identical pre-tool text to users. If text already streamed,
                    # leave for forced finalization, retaining forced-finalize and
                    # cap logs while removing meaningless retries. With no streamed text,
                    # zero-execution turns may retry, imposing no visible
                    # cost while provider fluctuations may recover next iteration.
                    #
                    # Callers with round-start callbacks buffer output and discard
                    # pre-tool text, so this segment never reached users and cannot
                    # replay. Still retry rather than lose recoverable tool calls,
                    # matching genai.
                    zero_exec_break = True
                    break
                continue
            return
        if not generation_is_active():
            return
        if executed_tool_calls == 0 and not rounds_before:
            # (Rounds continued from a Gemini attempt did execute tools.)
            # Entered tools but never executed (provider fragments always unnamed,
            # all dropped by collect_tool_calls): particularly diagnostic,
            # never disguise as ordinary cap logs.
            logger.warning(
                "OmniOfflineClient: %s with 0 executed tool calls (provider "
                "streamed nameless tool_call fragments); forcing final answer "
                "without tools",
                "zero-execution round after streaming text" if zero_exec_break
                else f"tool iteration cap {round_cap} reached",
            )
        elif zero_exec_break:
            # Earlier rounds (here or carried over from Gemini) executed tools, final zero-execution round already streamed text: loop did not
            # exhaust, so avoid runaway cap reporting, mirroring genai.
            logger.warning(
                "OmniOfflineClient: zero-execution round after streaming text "
                "(provider streamed nameless tool_call fragments) with %d "
                "executed tool calls so far on this route (%d rounds carried "
                "over from a failed Gemini attempt); forcing final answer "
                "without tools",
                executed_tool_calls,
                rounds_before,
            )
        elif round_cap == 1:
            # cap=1 is an intentional caller budget (QQ: one recall per turn); one
            # successful tool round necessarily exhausts iterations without runaway. INFO avoids
            # ordinary recalls flooding warnings and drowning real cap signals.
            logger.info(
                "OmniOfflineClient: single tool round budget spent; "
                "forcing final answer without tools",
            )
        else:
            logger.warning(
                "OmniOfflineClient: tool iteration cap %d reached; forcing final answer without tools",
                round_cap,
            )
        # Forced finalization: after tool iteration caps, remove tools and call once more for final
        # text based on accumulated results. Otherwise weak models loop tool_calls
        # until capped and go silent, leaving upstream no-text errors and users
        # receiving no response. Without tools, models must output text.
        # Loop-exit cancellation checks already guard this point; only synchronous logs intervene.
        final_overrides = {
            k: v for k, v in overrides.items() if k not in ("tools", "tool_choice")
        }
        final_finish_reason: Optional[str] = None
        final_prompt_tokens: Optional[int] = None
        # This final capped request still carries unreleased tool images, replaced with placeholders only in outer
        # finally, so it is a real delivery/copy point too. Omitting it produces model-saw/plugin-missed
        # images exactly when tool rounds hit their limits.
        tool_frames_published = False
        # The last tool round's sentinel yielded to the outer consumer; consent
        # may have been revoked meanwhile. Same check as every loop round.
        await self._revalidate_screen_capture_slots(tool_image_slots, tool_bus_frames)
        if not generation_is_active():
            return
        # No tools here, so only the cache-retry guard of this helper applies.
        async for chunk in self._astream_declining_tools(
            lambda with_tools: request_view(messages, with_tools=with_tools),
            final_overrides,
            response_generation=response_generation,
            before_request=_before_request,
            card=card,
            make_cache_retry_guard=lambda: self._screen_cache_retry_guard(
                tool_image_slots, tool_bus_frames
            ),
        ):
            if not tool_frames_published:
                tool_frames_published = True
                await self._publish_answered_tool_frames(
                    tool_image_slots, tool_bus_frames, turn_id=tool_frames_turn_id
                )
            if not generation_is_active():
                # Answered, then cancelled: publish (above), then let callers
                # publish their pending bus copies on one empty chunk.
                yield _answered_chunk()
                return
            if chunk.finish_reason:
                if not (_is_safety_violation_signal(final_finish_reason) and chunk.finish_reason == "stop"):
                    final_finish_reason = chunk.finish_reason
            if chunk.usage_metadata:
                pt = chunk.usage_metadata.get("prompt_tokens")
                if pt:
                    final_prompt_tokens = pt
            # Pulse on ANY reasoning chunk (incl. reasoning bundled with a tool
            # delta / finish_reason on one delta), before the pure-reasoning skip
            # below — same fix as the main loop (Codex P2).
            if getattr(chunk, "reasoning_content", None):
                await self._notify_reasoning_active()
                if not generation_is_active():
                    # Reasoning is never yielded: see the tool-loop stream.
                    yield _answered_chunk()
                    return
            # Like normal tool loops, never forward thinking-model reasoning-only
            # chunks with reasoning_content but no content / tool deltas /
            # finish / usage. stream_text records first-yield TTFT,
            # and reasoning-only forwarding pollutes capped-round latency telemetry.
            if (
                getattr(chunk, "reasoning_content", None)
                and not getattr(chunk, "content", None)
                and not chunk.tool_call_deltas
                and not chunk.finish_reason
                and not chunk.usage_metadata
            ):
                continue
            if proposal is not None and chunk.content:
                chunk.content = proposal.feed(chunk.content)
            if getattr(chunk, "content", None) and tool_leak_filter is not None:
                chunk.content = self._filter_tool_leak_content(
                    chunk.content, tool_leak_filter, provider=tool_leak_provider
                )
                setattr(chunk, "_tool_leak_filtered", True)
            yield chunk
        if proposal is not None and (tail := proposal.end(final_finish_reason)):
            yield LLMStreamChunk(content=tail)
        # Keep prompt_tokens local and always write back after stream completion, matching genai: absent
        # usage on this forced finalization writes None, never stale previous-iteration
        # values that confuse upstream empty-completion diagnostics.
        self._last_finish_reason = final_finish_reason
        self._last_prompt_tokens = final_prompt_tokens
