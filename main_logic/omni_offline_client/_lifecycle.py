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

import asyncio
import contextlib
import contextvars
import functools
import inspect
import time
import uuid
from collections import Counter

from main_logic.agent_event_bus import (
    conversation_reply_observation,
    conversation_reply_origin,
    schedule_conversation_fact_observed_best_effort,
    publish_conversation_turn_observed_best_effort,
)
from main_logic.proactive_delivery import (
    TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES,
    fit_images_to_turn_budget,
)
from main_logic.session_state import session_reply_in_progress
from utils.llm_client import (
    CACHE_EPHEMERAL_KEY,
    peek_dialog_slop_lang,
    reset_dialog_slop_lang,
    set_dialog_slop_lang,
)
from utils.slop_filter import resolve_dialog_slop_lang

from ._shared import (
    _clean_safety_reason_token,
    _extract_safety_violation_error_code,
    _is_safety_violation_signal,
)
from ._media import _FRAME_SOURCE_PROACTIVE
from ._reply_lines import ReplyLineScreen

# Callers that already record anti-repeat themselves using published-chunk text
# (currently ``trigger_greeting``) set this task-local flag around
# ``prompt_ephemeral`` so proactive ephemeral replies do not double-record.
_ephemeral_anti_repeat_handled_by_caller: contextvars.ContextVar[bool] = (
    contextvars.ContextVar("_ephemeral_anti_repeat_handled_by_caller", default=False)
)
# Task-local list populated by ``handle_text_data`` with chunks that actually
# crossed the publish boundary, so proactive ephemeral replies only stage text
# the user actually received into the anti-repeat corpus.
_ephemeral_published_text_chunks: contextvars.ContextVar[list[str] | None] = (
    contextvars.ContextVar("_ephemeral_published_text_chunks", default=None)
)
from ._shared import (
    _chat_route_config,
    _note_legacy_vision,
    AIMessage,
    Any,
    Awaitable,
    Callable,
    HumanMessage,
    Optional,
    SystemMessage,
    _REPLY_GENERATION_ATTR,
    _find_by_identity,
    _is_api_key_rejected_error,
    _llm_retry_error_types,
    _strip_nonverbal_directives,
    asyncio,
    json,
    logger,
    set_call_type,
)


def _with_dialog_slop(method):
    """Arm prompt-only slop reduction for one offline dialog turn."""
    @functools.wraps(method)
    async def _wrapper(self, *args, **kwargs):
        try:
            lang = resolve_dialog_slop_lang(
                getattr(self, "_user_language_provider", None)
            )
        except Exception:
            lang = None
        token = set_dialog_slop_lang(lang)
        try:
            return await method(self, *args, **kwargs)
        finally:
            reset_dialog_slop_lang(token)
    return _wrapper


async def _close_genai_client(genai_client) -> None:
    """Close both halves of a ``genai.Client``.

    Replies stream on ``genai_client.aio``, whose async httpx client only its
    own ``aclose()`` releases; ``close()`` (sync, so run in a thread) releases
    just the sync one. Both run even if the first one fails.
    """
    aio = getattr(genai_client, "aio", None)
    try:
        if aio is not None and hasattr(aio, "aclose"):
            await aio.aclose()
    finally:
        if hasattr(genai_client, "close"):
            await asyncio.to_thread(genai_client.close)


async def _retire_replaced_clients(client, closers) -> None:
    """Close the clients ``switch_model`` replaced on ``client``, once nothing
    can still be streaming on them.

    ``closers`` are the async callables that close them. A reply call keeps
    streaming on the client it read when it sent its request, so a switch
    made meanwhile by another call (a proactive or user turn's vision switch,
    a tool image's) must not close that client under it. While any reply call
    is in flight the closes wait; the last call to return runs them
    (``_tracked_reply_call``), and ``close()`` runs any still waiting.
    """
    waiting = getattr(client, "_retired_client_closers", None)
    if waiting is None:
        waiting = client._retired_client_closers = []
    waiting.extend(closers)
    if not getattr(client, "_reply_calls_in_flight", 0):
        await _close_retired_clients(client)


async def _close_retired_clients(client) -> None:
    """Run the closes waiting on ``client`` (``_retire_replaced_clients``).

    Takes the batch waiting now; closes queued while it runs wait for the
    next sweep, since a reply call that started meanwhile may be streaming
    on those clients. When this is cancelled midway (``close()`` or an
    interruption cancelling the task that runs it), the closes not yet
    started go back to the front of the queue, for ``close()``'s own sweep
    or the next time no reply call is in flight.
    """
    closers = getattr(client, "_retired_client_closers", None)
    if not closers:
        return
    client._retired_client_closers = []
    try:
        while closers:
            close = closers.pop(0)
            try:
                await close()
            except Exception as e:
                logger.warning("OmniOfflineClient: closing a replaced client failed: %s", e)
    finally:
        if closers:
            waiting = getattr(client, "_retired_client_closers", None)
            if waiting is None:
                waiting = client._retired_client_closers = []
            waiting[:0] = closers


def _tracked_reply_call(method):
    """Count a ``stream_text`` / ``prompt_ephemeral`` call as reply work in
    flight on this client, from its entry (before its pre-generation awaits)
    until it has fully returned (after its completion callback and its whole
    finally, including when either raises or is cancelled).

    A cancelled generation keeps running after the interruption let go of it
    (a tool handler, its cancelled-reply history commit), and a claimed one
    is still inside its cleanup; ``is_idle`` reads both as busy through this
    count. When the last call returns, ``on_idle`` is told: an interrupted
    reply's owed wrap-up has no completion of its own to ride on. Then the
    clients ``switch_model`` replaced meanwhile are closed: no call is left
    that can still be streaming on one (``_retire_replaced_clients``).
    """
    @functools.wraps(method)
    async def _wrapper(self, *args, **kwargs):
        self._reply_calls_in_flight = int(getattr(self, "_reply_calls_in_flight", 0)) + 1
        try:
            return await method(self, *args, **kwargs)
        finally:
            # The user message this call put in history is no longer heading
            # to the provider (see _strip_answered_live_frames).
            in_flight = getattr(self, "_in_flight_user_messages", None)
            if in_flight:
                in_flight.pop(asyncio.current_task(), None)
            self._reply_calls_in_flight = max(0, self._reply_calls_in_flight - 1)
            if not self._reply_calls_in_flight:
                self._notify_idle()
                await _close_retired_clients(self)
    return _wrapper


class InterruptedReply(str):
    """A reply whose close was handed over, as the kind of turn end its
    skipped completion would have sent ("response" / "agent_callback").

    ``finished`` is True only for a claimed completion of a reply that was
    not cut: it streamed to the end and nothing newer has streamed since, so
    the frontend's current bubble is still its own and may be sealed with
    the normal turn end. A cancelled (live or guard-paused) reply is not
    finished. ``owner`` is the opaque token the caller handed to the reply
    (``reply_owner``), so its closer closes that reply rather than whatever
    the caller's shared per-turn state holds by then; None when the reply was
    started without one. A ``str``, so every ``== "response"`` / truthiness
    check holds.
    """

    finished: bool
    owner: Any

    def __new__(cls, kind: str, *, finished: bool = False, owner: Any = None):
        obj = super().__new__(cls, kind or "response")
        obj.finished = bool(finished)
        obj.owner = owner
        return obj


@contextlib.contextmanager
def _suspend_dialog_slop():
    """Disarm dialog rewriting while an in-turn tool handler runs."""
    token = set_dialog_slop_lang(None)
    try:
        yield
    finally:
        reset_dialog_slop_lang(token)


def _slop_reduced_for_genai(messages):
    """Return a rewritten message copy for the native Gemini SDK path."""
    try:
        lang = peek_dialog_slop_lang()
        if not lang:
            return messages
        from utils.slop_filter import apply_slop_reduction
        return apply_slop_reduction(messages, lang)
    except Exception:
        return messages


# ``turn_type`` on the conversation bus. Two records per ephemeral turn, and
# the pair is what makes the store readable: the instruction is what the model
# was actually handed, the reply is what she actually said in answer to it.
_BUS_TURN_TYPE_INSTRUCTION = "proactive_instruction"
_BUS_TURN_TYPE_REPLY = "proactive_reply"

# ``source`` on those records. ``prompt_ephemeral`` marks every one of its calls
# as a proactive call type (``set_call_type("proactive")`` below) regardless of
# ``completion_mode``, so this is the label that is already true at this layer.
_BUS_CONVERSATION_SOURCE = "proactive"


class _LifecycleMixin:
    async def _publish_conversation_turn(
        self,
        content: str,
        *,
        turn_type: str,
        conversation_id: str,
        message_count: int,
        metadata: dict | None = None,
    ) -> bool:
        """Copy one message of this turn onto the plugin conversation bus.

        Best effort, and never raises into the turn -- the dual of
        ``_publish_provider_frames``. A bus that is absent, down or slow must
        not cost the user a greeting. Cancellation is deliberately NOT
        swallowed: that is the session being torn down and it belongs to the
        caller.

        The caller owns the delivery judgement, not this helper. It publishes
        whatever it is handed, so every call site has to have already
        established that the thing being copied really happened: the provider
        streamed a chunk (the instruction), or the reply committed.

        Returns whether the record actually reached the socket. Swallowing the
        failure is right -- it must not reach the turn -- but swallowing it
        *silently* is not: the proactive reply is only allowed onto the bus
        behind its instruction, and "the instruction task finished" says
        nothing about whether the instruction landed. ``False`` covers the
        publisher refusing, the publisher raising, and an empty text that was
        never sent at all.
        """
        text = str(content or "")
        if not text.strip():
            return False
        # __new__-built instances (tests, legacy callers) never ran __init__,
        # read the name the same defensive way the media helpers read it.
        character_name = str(getattr(self, "lanlan_name", "") or "") or None
        try:
            published = bool(await publish_conversation_turn_observed_best_effort(
                character_name,
                content=text,
                turn_type=turn_type,
                conversation_id=conversation_id,
                source=_BUS_CONVERSATION_SOURCE,
                message_count=message_count,
                **({"metadata": metadata} if metadata is not None else {}),
            ))
            return published
        except asyncio.CancelledError:
            raise
        except Exception as publish_error:
            logger.debug(
                "conversation turn not copied to the plugin bus: %s",
                publish_error,
            )
            return False

    def _begin_response_generation(
        self, completion_kind: str = "response", owner: Any = None,
    ) -> int:
        """Start a generation. ``completion_kind`` names the turn end its
        completion sends ("response", or "agent_callback" for a proactive
        reply completed by ``on_proactive_done``); an interruption reports it
        so the interrupted turn is closed the same way.

        Every generation is closed exactly once: by its own completion, or,
        when that is skipped, by whoever took the close over -- an
        interrupter (``handle_interruption``) or the generation that
        displaced it here. A user reply can begin over one still live,
        guard-paused or waiting on its completion without any interruption
        in between (the text path's setup awaits, an independent-ASR submit
        at the final). That one is taken over the same way and reported to
        ``on_response_displaced`` synchronously, before this generation can
        emit anything, so its owner closes it while the AI-turn buffer still
        holds only its text. Whatever the owner still has to send (it may
        return an async callable) is awaited by ``_run_displaced_followup``
        right after the begin, before this reply sends anything.
        (``prompt_ephemeral`` never displaces: it declines to begin over
        another reply.)
        """
        displaced = self._take_displaced_reply()
        generation = int(getattr(self, "_response_generation", 0)) + 1
        self._response_generation = generation
        self._active_response_generation = generation
        self._active_completion_kind = completion_kind
        self._active_reply_owner = owner
        self._is_responding = True
        self._displaced_followup = None
        if displaced:
            notify = getattr(self, "on_response_displaced", None)
            if notify is not None:
                try:
                    followup = notify(displaced)
                except Exception:
                    logger.exception("on_response_displaced callback failed")
                else:
                    if callable(followup):
                        self._displaced_followup = followup
        return generation

    async def _run_displaced_followup(self) -> None:
        """Await what the displaced reply's owner still has to send (its
        frontend turn end, or ``turn abandoned``), before this reply sends
        anything: the begin runs ``on_response_displaced`` synchronously and
        can only take that part back from it."""
        followup = getattr(self, "_displaced_followup", None)
        self._displaced_followup = None
        if followup is None:
            return
        try:
            pending = followup()
            if inspect.isawaitable(pending):
                await pending
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("on_response_displaced follow-up failed")

    def _take_displaced_reply(self) -> str:
        """Take over the reply a beginning generation displaces; "" if none.

        The same hand-over as ``handle_interruption``: a live or guard-paused
        generation is recorded as handed over (its own generation check stops
        it and its completion does not run), a finished one waiting on its
        completion is claimed. The begin that follows owns the busy flag.
        """
        live = getattr(self, "_active_response_generation", None)
        if live is not None:
            self._withdraw_tool_wait()
            self._record_handed_over(live)
            return InterruptedReply(
                getattr(self, "_active_completion_kind", "response") or "response",
                owner=getattr(self, "_active_reply_owner", None),
            )
        return self._claim_pending_completion()

    def _record_handed_over(self, generation: int) -> None:
        owned = getattr(self, "_interrupter_owned_generations", None)
        if owned is None:
            owned = self._interrupter_owned_generations = set()
        owned.add(generation)

    def _claim_pending_completion(self) -> str:
        """Claim a finished generation's completion before it runs; "" if
        none is pending. The window's busy flag was that generation's
        (``_mark_completion_pending``) and is retired with it: its own
        ``_take_completion`` finds the mark gone and leaves the flag alone."""
        if getattr(self, "_completion_pending_generation", None) is None:
            return ""
        claimed = InterruptedReply(
            getattr(self, "_completion_pending_kind", "response") or "response",
            finished=getattr(self, "_completion_pending_finished", True),
            owner=getattr(self, "_completion_pending_owner", None),
        )
        self._close_completion_window()
        if getattr(self, "_active_response_generation", None) is None:
            self._is_responding = False
        return claimed

    def _close_completion_window(self) -> None:
        """End the completion window (claimed, or taken by its own
        generation) together with the owner it was opened with, so a closed
        reply's ``_ReplyTurn`` and its meta are not kept reachable."""
        self._completion_pending_generation = None
        self._completion_pending_owner = None

    def has_reply_in_progress(self) -> bool:
        """A reply is live, guard-paused or waiting on its completion.

        What a proactive turn must not start over: ``prompt_ephemeral``
        declines on it, and the core's proactive gates read the same check
        (``session_reply_in_progress``) before they rotate the speech id.
        Narrower than ``is_idle``, which also counts reply calls that are
        only still returning."""
        return session_reply_in_progress(self)

    def _declines_over_another_reply(self, completion_mode: str) -> bool:
        """Whether a ``prompt_ephemeral`` must not start: another reply is
        live, guard-paused or waiting on its completion."""
        if not self.has_reply_in_progress():
            return False
        logger.info(
            "prompt_ephemeral: another reply is still in progress, not starting "
            "(completion_mode=%s)",
            completion_mode,
        )
        return True

    def is_idle(self) -> bool:
        """No reply is live, guard-paused, waiting on its completion, or still
        inside a ``stream_text`` / ``prompt_ephemeral`` call: its
        pre-generation awaits, or a cancelled one finishing its tool handler
        and its history commit after the interruption let go of it."""
        return not (
            self.has_reply_in_progress()
            or getattr(self, "_reply_calls_in_flight", 0)
        )

    def _notify_idle(self) -> None:
        callback = getattr(self, "on_idle", None)
        if callback is None or not self.is_idle():
            return
        try:
            callback()
        except Exception:
            logger.exception("on_idle callback failed")

    def _response_generation_is_active(self, generation: int) -> bool:
        return (
            getattr(self, "_active_response_generation", None) == generation
            and bool(getattr(self, "_is_responding", False))
        )

    def _pause_response_generation(self, generation: int) -> bool:
        if getattr(self, "_active_response_generation", None) != generation:
            return False
        self._is_responding = False
        return True

    def _resume_response_generation(self, generation: int) -> bool:
        if getattr(self, "_active_response_generation", None) != generation:
            return False
        self._is_responding = True
        return True

    def _finish_response_generation(self, generation: int) -> bool:
        if getattr(self, "_active_response_generation", None) != generation:
            return False
        self._retire_active_generation()
        return True

    @contextlib.contextmanager
    def watch_tool_wait(self, withdraw: Callable[[], None]):
        """Wake a blocked tool when its reply ends, without cancelling the history writer."""
        if getattr(self, "_active_response_generation", None) is None:
            withdraw()
            yield
            return
        self._tool_wait = withdraw
        try:
            yield
        finally:
            # Another reply may already be waiting on the same client.
            if self._tool_wait is withdraw:
                self._tool_wait = None

    def _withdraw_tool_wait(self) -> None:
        withdraw = getattr(self, "_tool_wait", None)
        if withdraw is not None:
            self._tool_wait = None
            withdraw()

    def _retire_active_generation(self) -> None:
        """No generation is live any more (it finished, or was cancelled or
        closed): drop its owner with it, so a closed reply's ``_ReplyTurn``
        and its meta are not kept reachable. A displacing begin needs no call
        here: it overwrites the owner."""
        self._withdraw_tool_wait()
        self._active_response_generation = None
        self._active_reply_owner = None
        self._is_responding = False

    def _mark_completion_pending(
        self, generation: int, kind: str = "response", *, finished: bool = True,
        owner: Any = None,
    ) -> None:
        """A finished generation whose completion callback has not run yet.

        ``handle_interruption`` (or a displacing begin) can claim it in that
        window (the cleanup awaits), so the claimer closes it instead of a
        late callback that would land inside the new turn. The session reads
        as busy for the window: the turn is not over until its completion
        runs. Only called for a generation nobody took over, and no newer one
        can have begun without taking it over, so the flag is this turn's to
        set. ``finished`` is False for a reply cut by ``close()``; only
        ``prompt_ephemeral`` reports it, since ``stream_text``'s window opens
        only for a reply that said nothing, which is never sealed.
        """
        self._completion_pending_generation = generation
        self._completion_pending_kind = kind
        self._completion_pending_finished = finished
        self._completion_pending_owner = owner
        self._is_responding = True

    def _take_completion(self, generation: int) -> bool:
        """Whether ``generation`` may still run its completion callback:
        False when it never marked its window (it was taken over mid-reply)
        or someone claimed it there.

        Clears the pending mark, so an interruption arriving after this point
        sees the callback as already running and leaves it alone, and drops
        the window's busy flag. Only its own flag: a generation that holds no
        mark leaves ``_is_responding`` to whoever set it (a claim retires the
        flag itself, a newer generation owns its own).
        """
        pending = getattr(self, "_completion_pending_generation", None) == generation
        if pending:
            self._close_completion_window()
            if getattr(self, "_active_response_generation", None) is None:
                self._is_responding = False
        return pending

    def _take_interrupter_ownership(self, generation: int) -> bool:
        """Whether an interrupter (``cancel_response``) took over closing
        ``generation``'s turn; its completion then does not run."""
        owned = getattr(self, "_interrupter_owned_generations", None)
        if not owned or generation not in owned:
            return False
        owned.discard(generation)
        return True

    def _cancel_response_generation(self) -> bool:
        if getattr(self, "_active_response_generation", None) is None:
            return False
        self._retire_active_generation()
        return True

    async def prime_context(self, text: str, skipped: bool = False) -> None:
        """Append context to the system prompt at session start.

        Called during hot-swap to inject incremental conversation cache
        and/or task summaries into a freshly created session.  The *text*
        is concatenated to the existing SystemMessage at position 0 —
        format naturally continues the ``role | text`` lines already
        present in the initial prompt, followed by ``======`` delimiters.

        This method MUST only be called before any user interaction on the
        session (i.e. the conversation history contains only the initial
        SystemMessage from ``connect()``).

        Args:
            text: Context to append (incremental cache + summary/ready).
            skipped: Accepted for interface compatibility with
                     OmniRealtimeClient but not implemented in the
                     offline (text-mode) path.
        """
        if not text or not text.strip():
            return

        if self._conversation_history and isinstance(self._conversation_history[0], SystemMessage):
            old = self._conversation_history[0]
            self._conversation_history[0] = SystemMessage(
                content=old.content + text,
                metadata=dict(getattr(old, "metadata", None) or {}),
            )
        else:
            # Defensive: should never happen — connect() always sets [0].
            self._conversation_history.insert(0, SystemMessage(content=text))

    async def create_response(self, instructions: str, skipped: bool = False) -> None:
        """Inject a persistent message and trigger an LLM response.

        Appends *instructions* as a HumanMessage to the conversation
        history.  Both the instruction and the LLM's reply persist across
        turns.  This mirrors the OpenAI Realtime API's
        ``conversation.item.create`` (role=user) + ``response.create``
        pattern.

        Unlike ``prime_context`` (system-prompt level, session start only)
        and ``prompt_ephemeral`` (instruction discarded after response),
        messages injected here become permanent conversation history.

        No active callers at present; kept as a stable interface for
        future mid-conversation injection needs.

        Args:
            instructions: Text to inject as a HumanMessage.
            skipped: Accepted for interface compatibility with
                     OmniRealtimeClient but not implemented in the
                     offline (text-mode) path.
        """
        if instructions and instructions.strip():
            self._conversation_history.append(HumanMessage(content=instructions))

    async def _emit_ephemeral_policy_violation(
        self,
        *,
        partial: bool,
        finish_reason: Any,
        block_reason: Any = None,
        error_type: Optional[str] = None,
        prompt_tokens: Optional[int] = None,
    ) -> None:
        """Emit structured upstream safety-filter status for user-visible ephemeral replies."""
        if not self.on_status_message:
            return
        cleaned_finish = _clean_safety_reason_token(finish_reason)
        details: dict[str, Any] = {
            "finish_reason": cleaned_finish if cleaned_finish is not None else finish_reason,
            "model": getattr(self, "model", None),
        }
        if error_type is not None:
            details["error_type"] = error_type
        else:
            cleaned_block = _clean_safety_reason_token(block_reason)
            details["block_reason"] = (
                cleaned_block if cleaned_block is not None else block_reason
            )
            details["prompt_tokens"] = prompt_tokens
        code = "API_POLICY_VIOLATION_PARTIAL" if partial else "API_POLICY_VIOLATION"
        await self.on_status_message(json.dumps({"code": code, "details": details}))

    @_tracked_reply_call
    @_with_dialog_slop
    async def prompt_ephemeral(
        self,
        instruction: str,
        *,
        images: Optional[list] = None,
        completion_mode: str = "proactive",
        persist_response: bool = True,
        allow_tools: bool = True,
        may_call: Optional[Callable[[str], bool]] = None,
        lookup_tools: frozenset = frozenset(),
        on_committed: Optional[Callable[[], None]] = None,
        on_committed_text: Optional[Callable[[str], None]] = None,
        response_done_callback: Optional[Callable[[], Awaitable[None]]] = None,
        reply_owner: Any = None,
        _before_request: Optional[Callable[[], bool]] = None,
    ) -> bool:
        """Send a fire-and-forget instruction to the LLM and stream the response.

        The *instruction* (typically wrapped in ``======...======`` delimiters)
        is appended as a temporary HumanMessage for this single LLM call
        but is **not** persisted to ``_conversation_history``.  The
        AI's natural-language response (AIMessage) is kept in history only
        when ``persist_response`` is True.

        This is the correct channel for agent task notifications, greeting
        nudges, and any scenario where the AI should respond to a stage
        direction that must not pollute long-term context.

        Unlike ``prime_context`` (appends to system prompt, session start)
        and ``create_response`` (persistent HumanMessage), the instruction
        here is truly ephemeral — it exists only for the duration of this
        single LLM inference call.

        Completion behaviour is caller-selectable:

        - ``completion_mode="proactive"``:
          Uses ``on_proactive_done(content_committed)`` when available.
          This keeps the existing lightweight proactive / agent-callback
          completion path while exposing whether any content was actually
          emitted.
        - ``completion_mode="response"``:
          Uses ``on_response_done()`` so the reply goes through the
          regular user-visible completion path while still keeping the
          injected instruction itself ephemeral. ``response_done_callback``
          replaces it for this invocation only (the caller binds the
          completion to this reply), and runs whenever it would.
        - ``on_committed``:
          Called after visible text is confirmed but before completion
          callbacks flush proactive state.
        - ``on_committed_text``:
          Called at the same commit boundary with the sanitized visible text
          (nonverbal directives removed). Callback failures never fail the turn.

        ``may_call`` limits the turn to the tools it answers True for, by name.
        It is asked again as each call runs, as the name can change hands.
        The request still declares every tool, so the prompt cache stays valid
        (which ``allow_tools=False`` gives up), but any other call the model
        makes is neither run nor saved: no result is sent back, and later turns
        have no call to imitate. A reply that held such calls and no speech is
        asked for once more; if none comes then either, the turn still counts
        as delivered. It is not asked for again once a tool ran, as that is what
        came of the turn, except for ``lookup_tools``, which only fetch.

        Returns True if any user-visible text was generated, False if aborted
        or only nonverbal directives were emitted.
        """
        if not instruction or not instruction.strip():
            return False

        # Early decline, before any await: nothing below (the anti-repeat
        # preload, the vision switch, image fitting) is worth doing for a
        # turn that cannot begin, and the vision switch replaces the client a
        # live reply is streaming on (it checks again for itself, below). The
        # check right before the begin stays authoritative: these awaits can
        # let another reply begin.
        if self._declines_over_another_reply(completion_mode):
            return False

        # Visible replies (regular responses and proactive ephemeral turns not
        # handled by the caller) stage anti-repeat memory synchronously before
        # terminal callbacks. That commit boundary cannot gain an await, so
        # perform the first disk-backed load before generation starts.
        if persist_response and (
            completion_mode == "response"
            or not _ephemeral_anti_repeat_handled_by_caller.get()
        ):
            try:
                from memory.anti_repeat import get_anti_repeat_corpus
                await get_anti_repeat_corpus().apreload(self.lanlan_name)
            except Exception as exc:  # pragma: no cover - best-effort cache
                logger.debug("[AntiRepeat] response preload skipped: %s", exc)

        # Temporary injection: caller already wraps instruction in ======== delimiters and sends as HumanMessage,
        # never persisting to _conversation_history to avoid long-term context pollution.
        # Proactive media is passed EXPLICITLY via ``images`` (per-callback,
        # carried on cb.media_images by the caller) — it is NOT pulled from
        # self._pending_images. _pending_images is the USER's screen/camera
        # staging queue for the next stream_text; consuming it here would steal
        # the user's pending frame into this proactive/greeting turn and rob the
        # user's next message of its visual context (Codex P2). When proactive
        # images are present we switch to the vision model exactly like
        # stream_text does (images permanently switch to vision by design; vision models can handle
        # later text-only turns). The instruction itself stays ephemeral (not persisted).
        # Initialize outside if images: text-only proactive turns never enter that branch, while the
        # emit point below unconditionally reads it. Branch-only initialization does not immediately fail; text already reaches
        # users before UnboundLocalError makes the function report False through failure handling, polluting proactive
        # scheduling state (CodeRabbit).
        _pending_budget_notice = None
        # Turn identity: frame-record turn_id and both conversation-record conversation_id share **one
        # value**, letting plugins reconnect images seen by the model with the resulting speech in one
        # turn. Proactive turns lack external IDs, exclusive to independent ASR, so mint one now.
        _bus_turn_id = uuid.uuid4().hex
        _observation = None
        if reply_owner is None and completion_mode == "proactive":
            origin = conversation_reply_origin.get()
            _observation = {
                "reply_id": _bus_turn_id,
                "origin": origin,
                "started": False,
            }

        async def _emit_observed_text(text, first):
            nonlocal assistant_message, assistant_message_total
            # A proactive writer can veto a delta inside the transport await.
            # Keep the model's original text only if that delta was published.
            # A cancelled send may already have crossed the sync-queue boundary.
            published = (
                _ephemeral_published_text_chunks.get()
                if completion_mode == "proactive" and self.on_text_delta else None
            )
            before = len(published) if published is not None else 0
            legacy_accepted = False
            if _observation is not None:
                _observation["_tracks_publication"] = False
            token = conversation_reply_observation.set(_observation)
            try:
                if self.on_text_delta:
                    await self.on_text_delta(text, first)
                    delivered_delta_chunks.append(text)
                    # Callback delivery binds a list even for legacy sinks that
                    # acknowledge by returning normally. A writer that tracks
                    # publication (or already reported a chunk) needs a receipt.
                    legacy_accepted = (
                        not published and _observation is not None
                        and not _observation["_tracks_publication"]
                    )
            finally:
                conversation_reply_observation.reset(token)
                if published is None or len(published) > before or legacy_accepted:
                    assistant_message += text
                    assistant_message_total += text

        # Frames actually attached after budget reduction. Initialize outside if images: text-only proactive
        # turns skip that branch while publishing below unconditionally reads it.
        _bus_frames: list = []

        async def _emit_pending_budget_notice() -> None:
            """Send the staged trim notice, at most once, once the turn speaks.

            Called from EVERY path that delivers visible text -- both the
            per-chunk emit and the end-of-stream prefix flush. The flush is not
            a rare corner: any reply shorter than ``_prefix_buffer_size`` is
            delivered entirely by it, and an inline copy of this block on the
            chunk path alone silently skipped the notice for exactly those
            turns while still committing them (Codex). Anything added later
            that emits visible text has to call this too.
            """
            nonlocal _pending_budget_notice
            if _pending_budget_notice is None:
                return
            payload = _pending_budget_notice
            # Clear BEFORE awaiting: the emit paths run per delta, and a slot
            # still set while the send is in flight re-fires on the next one.
            _pending_budget_notice = None
            if not self.on_status_message:
                return
            try:
                await self.on_status_message(json.dumps({
                    "code": "TURN_IMAGES_TRIMMED",
                    "details": payload,
                }))
            except Exception as _notice_error:
                logger.warning(
                    "could not report the proactive image trim to the user: %s",
                    _notice_error,
                )

        if images and not (getattr(self, "vision_model", "") or ""):
            from utils.legacy_vision import chat_refuses_images
            if chat_refuses_images(_chat_route_config(self)):
                # The chat model already rejected images this run: deliver
                # the callback's text instead of a request that fails again.
                logger.info(
                    "prompt_ephemeral: not sending %d image(s), the chat model cannot read images",
                    len(images),
                )
                images = []

        if images:
            # Images permanently switch to vision models by existing design (above). Vision also handles
            # later text-only turns, and Focus no longer disables thinking for vision.
            # Do not require vision_model != model: identical IDs with different vision URL/key still switch;
            # identical IDs/endpoints make switch_model return directly itself.
            if self.vision_model:
                # The preload above can have let a reply begin: check again
                # with no await before the switch. The switch also drops
                # itself if one begins while it builds the new client, so a
                # turn that will not begin never moves a live reply onto
                # another client.
                if self._declines_over_another_reply(completion_mode):
                    return False
                logger.info(
                    f"🖼️ prompt_ephemeral: switching to vision model {self.vision_model} (from {self.model}) for proactive media"
                )
                if not await self.switch_model(
                    self.vision_model, use_vision_config=True,
                    abandon_if=self.has_reply_in_progress,
                ):
                    logger.info(
                        "prompt_ephemeral: another reply began during the vision "
                        "switch, not starting (completion_mode=%s)",
                        completion_mode,
                    )
                    return False
            # Use stream_text's budget ladder: normalize to model tier -> sample -> recompress ->
            # discard last. Previously the **only** image-bearing model call without any budget gate:
            # every image became an unchanged data URL and was sent.
            # Also the easiest place to accumulate volume: core/proactive.py combines media_images
            # from **all** callbacks, each already permitting eight,
            # with nobody checking totals after batching. Same provider/request limits as user turns;
            # exceeding them rejects the whole request, with subtler consequences here:
            # users never know proactive dialogue failed to arrive.
            try:
                _budget_images, _budget_notice = await fit_images_to_turn_budget(
                    images,
                    TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES,
                )
            except Exception as _fit_error:
                # The ladder already catches individual-image failures, retaining originals; only programming
                # errors reach here. Send unchanged rather than exploding prompt_ephemeral:
                # worst case provider rejects one proactive turn, matching silent-abandonment
                # semantics below; uncaught exceptions would also disrupt callers' proactive
                # state machines.
                logger.warning(
                    "prompt_ephemeral: 图片预算阶梯异常，按原样附图: %s",
                    _fit_error,
                )
                _budget_images, _budget_notice = list(images), None
            if _budget_notice:
                # Match _streaming.py: warning only when content is actually lost, info for pure
                # normalization. Rung zero always runs and proactive turns are self-initiated; warning for everything makes
                # slightly smaller images indistinguishable in logs from missing images.
                _budget_log = (
                    logger.warning
                    if _budget_notice.get("user_visible")
                    else logger.info
                )
                _budget_log(
                    "prompt_ephemeral images fitted for the %d-byte budget: "
                    "%d -> %d image(s) (normalized=%s sampled=%s compressed=%s dropped=%d)",
                    TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES,
                    _budget_notice["original_count"],
                    _budget_notice["final_count"],
                    _budget_notice.get("normalized"),
                    _budget_notice["sampled"],
                    _budget_notice["compressed"],
                    _budget_notice["dropped"],
                )
                # This does show a frontend message, consistent with silent proactive-failure
                # policy below because they concern different situations:
                #   * That policy covers **turns never happening**. Users expect no response and never knew
                #     a turn was planned; announcing an unspoken message only creates anxiety.
                #   * Here the **turn happens with missing content**. Characters discuss images
                #     they saw while users likely still see dropped images: plugin images with
                #     visibility=["chat"] render in chat bubbles too. Silence leaves users
                #     wondering why she responds irrelevantly to images, an inexplicable phenomenon
                #     attributed only to reduced model intelligence.
                # Same repository-wide criterion: disturb users only when **entire images are discarded**;
                # normalization/sampling/recompression only log (see fit_images_to_turn_budget).
                #
                # **Stage**, never send here. The preceding argument implicitly assumes
                # the turn actually happened. Proactive turns can cancel or exhaust retries and silently
                # abandon; earlier crop notices would report missing content for replies that never
                # occurred, leaving isolated image-adjusted messages visible to users,
                # with no related speech, more confusing than no notice (Codex).
                # Suspend it until the first visible-text emission, when
                # this turn has actually happened for the first time.
                _pending_budget_notice = (
                    _budget_notice if _budget_notice.get("user_visible") else None
                )
            if _budget_images:
                # Images are really going out: only now is a retired vision
                # route (switched to above) used.
                if self.vision_model:
                    _note_legacy_vision(self, "offline proactive media")
                _ephemeral_content: list = []
                for img_b64 in _budget_images:
                    _ephemeral_content.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{img_b64}"},
                    })
                _ephemeral_content.append({"type": "text", "text": instruction})
                logger.info(
                    f"prompt_ephemeral: attaching {len(_budget_images)} proactive image(s)"
                )
                _ephemeral_msg = HumanMessage(
                    content=_ephemeral_content,
                    metadata={CACHE_EPHEMERAL_KEY: True},
                )
                # Only **store**, never publish. Store post-ladder bytes, not caller originals:
                # normalization reencodes almost every turn, and buses must show what models actually saw.
                # Publish below on first chunk arrival, matching stream_text.
                # Publishing here gambles against later retries, cancellation checks,
                # and silent abandonment after three failed attempts, any of which can leave this turn never sending
                # a byte to providers.
                _bus_frames = list(_budget_images)
            else:
                # The ladder always preserves the final image, so reaching here means callers supplied empty
                # strings only. Fall back to text, never send multimodal shells containing text blocks alone.
                _ephemeral_msg = HumanMessage(
                    content=instruction,
                    metadata={CACHE_EPHEMERAL_KEY: True},
                )
        else:
            _ephemeral_msg = HumanMessage(
                content=instruction,
                metadata={CACHE_EPHEMERAL_KEY: True},
            )
        # The tool loop runs on history itself, as stream_text's does: this
        # turn's tool rounds are saved where they ran, so the next request
        # still sees which calls really happened. The instruction is not: it
        # rides each request view only (``_dialog_messages_for_provider``). A
        # reply that is not kept runs on a copy and leaves nothing behind.
        _turn_messages = (
            self._conversation_history if persist_response
            else list(self._conversation_history)
        )
        # This turn's place in history: the instruction itself is never saved,
        # so a cancelled reply is anchored to the last message it was shown.
        # Not a tool-round dict: a round still running may leave history with
        # its turn, and stepping over rounds is what _cancelled_turn_end does
        # anyway. A cancelled reply is dropped once the list was replaced.
        _history_anchor = next(
            (m for m in reversed(self._conversation_history) if not isinstance(m, dict)),
            None,
        )
        _turn_history = self._conversation_history
        # Copy to plugin buses after delivery: this turn's instruction and actually attached images,
        # if any. One slot for both centralizes once-per-turn clearing, avoiding two slots
        # whose flags someone later clears only partly. None means already published.
        _pending_bus_delivery = (instruction, _bus_frames)
        # Task handle for instruction copies. Replies publish at finally's end, belonging to the same turn;
        # plugins must read instruction before reply. Once publishing leaves the turn-return path,
        # scheduling alone would control order, which guarantees nothing.
        _bus_instruction_task = None
        # This turn's tool-image slot survives attempts (see _astream_visible_with_tools).
        _turn_tool_image_slots: list = []
        # Likewise pending copied tool frames survive attempts.
        _turn_tool_bus_frames: list = []
        # The tool rounds this turn appended, across attempts: they place the
        # instruction in the request view, and a cancelled turn trims only its
        # own (``_last_tool_round_of``). ``segment_round`` is the round the
        # last sentinel reported (see stream_text).
        _turn_tool_rounds: list = []
        segment_round = None
        # Names of the calls ``may_call`` turned away, per attempt.
        _dropped_tool_calls: list = []
        # Names of those it let through that never ran: the tool had gone when
        # their turn came. They stay in history, answered with that.
        _never_ran: list = []
        _asked_again_for_speech = False

        def _acted() -> bool:
            """Whether a tool ran that did more than look something up."""
            called = Counter(
                call["function"]["name"]
                for round_ in _turn_tool_rounds for call in round_.get("tool_calls") or ()
            )
            called.subtract(_never_ran)
            return any(times > 0 and name not in lookup_tools for name, times in called.items())

        # A non-user reply never begins over another reply that is live,
        # guard-paused or waiting on its completion: it would displace (cut)
        # it, and the displaced turn's close would carry this reply's avatar
        # meta, which is set just before this call. This is the authoritative
        # check: before the diagnostics reset below (they are the live
        # reply's) and with no await between here and the begin, so it cannot
        # go stale.
        if self._declines_over_another_reply(completion_mode):
            return False
        # Same rule as stream_text: live frames of earlier turns keep receipts
        # only. Only once this reply may start: a declined callback must not
        # touch a turn that is still replying. Edited in place, so the request
        # view built above sees it too. A user turn whose stream_text is still
        # running (e.g. parked on its transcript callback) keeps its frames.
        self._strip_answered_live_frames(skip_in_flight=True)

        # Retry policy mirrors stream_text: max_retries=3, delays [1,2] seconds.
        # Proactive semantics differ: users await no reply, so **silently swallow** exhausted retries,
        # sending no frontend status_message; failure means AI never intended speech this turn.
        # Exception: account-level unpaid/API-key/quota errors must surface, or users never
        # know why proactive dialogue fails.
        max_retries = 3
        retry_delays = [1, 2]
        # Like stream_text, assistant_message contains only final visible text after the previous tool turn,
        # which persists; pre-tool text already persisted with that tool turn.
        # Use assistant_message_total for whole-turn commitment and content decisions.
        assistant_message = ""
        assistant_message_total = ""
        # Reset empty-completion diagnostics, mirroring stream_text.
        self._last_finish_reason = None
        self._last_block_reason = None
        self._last_prompt_tokens = None
        # Open a new reasoning-pulse scope like stream_text does and capture the
        # ownership token: the finally clear below must fire ONLY for this turn's
        # own pulse, never for a newer user stream_text that interleaved and
        # re-pulsed under a fresher seq (Codex P2).
        _reasoning_owner_seq = self._begin_reasoning_stream()
        self._notify_response_start()
        _completion_kind = (
            "agent_callback"
            if completion_mode != "response" and getattr(self, "on_proactive_done", None)
            else "response"
        )
        response_generation = self._begin_response_generation(_completion_kind, reply_owner)
        # This reply's context tools; their results expire in the finally below.
        _turn_context_tools = self._open_context_tool_turn(response_generation)
        if persist_response:
            # Its rounds go to shared history ahead of its reply, which is
            # what a cancelled reply placed later must stop before
            # (``_proactive_round_generation``). An entry is kept while any of
            # its rounds is still in history, however long an older reply
            # stays suspended; a turn that saved no round drops its own.
            in_history = {
                id(message) for message in self._conversation_history
                if isinstance(message, dict)
            }
            self._proactive_turn_rounds = [
                (generation, rounds)
                for generation, rounds in getattr(self, "_proactive_turn_rounds", ())
                if any(id(round_) in in_history for round_ in rounds)
            ]
            self._proactive_turn_rounds.append((response_generation, _turn_tool_rounds))

        async def _flush_prefix_buffer() -> None:
            """Emit what the name-prefix buffer still holds once its segment
            ends: at the end of the stream, or at a tool round, which has
            already saved that text."""
            nonlocal prefix_checked, assistant_message, assistant_message_total
            nonlocal is_first_chunk, emitted_any
            if not prefix_buffer or prefix_checked:
                return
            prefix_checked = True
            master_match = self._match_name_prefix(prefix_buffer, self.master_name)
            character_match = self._match_name_prefix(prefix_buffer, self.lanlan_name)
            if master_match:
                logger.info("OmniOfflineClient.prompt_ephemeral: 段末剥离主人名前缀")
                flush_text = prefix_buffer[master_match:]
            elif character_match:
                logger.info("OmniOfflineClient.prompt_ephemeral: 段末剥离角色名前缀")
                flush_text = prefix_buffer[character_match:]
            else:
                flush_text = prefix_buffer
            if flush_text and flush_text.strip():
                await _emit_observed_text(flush_text, is_first_chunk)
                is_first_chunk = False
                emitted_any = True
                # Replies shorter than prefix-buffer thresholds entirely use this path without entering chunk handling;
                # without this line, they commit normally but never report image reduction.
                await _emit_pending_budget_notice()

        # Streaming state the flush reads; every attempt resets it.
        task_cancelled = False
        observation_failed = False
        observation_completed = False
        pending_policy_violation: Optional[dict[str, Any]] = None
        prefix_buffer = ""
        prefix_checked = True
        is_first_chunk = True
        emitted_any = False
        delivered_delta_chunks: list[str] = []

        try:
            await self._run_displaced_followup()
            set_call_type("proactive")
            for attempt in range(max_retries):
                # Reset streaming state on every attempt: assistant_message / prefix /
                # is_first_chunk all reset.
                assistant_message = ""
                assistant_message_total = ""
                is_first_chunk = True
                prefix_buffer = ""
                prefix_checked = not bool(self._prefix_buffer_size)
                # Nameless: only joins blank chunks (line breaks) to the text after them.
                line_screen = ReplyLineScreen()
                emitted_any = False  # Whether this attempt already emitted frontend text.
                delivered_delta_chunks = []
                _dropped_tool_calls.clear()
                rounds_before = len(_turn_tool_rounds)

                # close() alone sets self.llm to None. If it occurs during retry sleep after
                # APIConnectionError (mode switch / disconnection / session circuit breaking),
                # abandon this attempt rather than invoking None.astream and raising AttributeError,
                # with no client remaining even for retry.
                # Guard with hasattr: tests using __new__ bypass __init__ and may lack the
                # attribute; actual __init__ always defines it.
                if (
                    (hasattr(self, "llm") and self.llm is None)
                    or not self._response_generation_is_active(response_generation)
                ):
                    break

                # Only clear shared reason diagnostics once this generation is still active
                # (no await between active check and reset).
                self._last_finish_reason = None
                self._last_block_reason = None

                try:
                    # Proactive dialogue also uses tool-aware streaming: agent-injected stage
                    # directions may induce tools, e.g. discussing today's weather.
                    async for chunk in self._astream_visible_with_tools(
                        _turn_messages,
                        _instruction=_ephemeral_msg,
                        _allow_tools=allow_tools,
                        **({"_call_gate": (may_call, _dropped_tool_calls, _never_ran)} if may_call is not None else {}),
                        **({
                            # Before the attempt, not between its tool rounds, and
                            # not any more once a tool acted.
                            "_before_request": lambda: (
                                len(_turn_tool_rounds) > rounds_before or _acted() or _before_request()
                            ),
                        } if _before_request is not None else {}),
                        _tool_rounds=_turn_tool_rounds,
                        # Like stream_text, survive across attempts and release centrally in finally
                        # below.
                        _tool_image_slots=_turn_tool_image_slots,
                        _tool_bus_frames=_turn_tool_bus_frames,
                        # Tool-returned images belong to this turn too; otherwise proactive tool images
                        # publish with turn_id=None, preventing plugins matching them to same-turn
                        # instructions/replies, defeating turn_id's purpose.
                        _tool_frames_turn_id=_bus_turn_id,
                        _response_generation=response_generation,
                    ):
                        # Plugin bus: provider emitted something, proving this turn's instruction and
                        # images were accepted. Earliest place this is certain:
                        # astream is lazy, sending only on the first __anext__.
                        # Clear flags before awaiting: publish once per turn, never duplicating the same
                        # images/instruction across three retry attempts.
                        #
                        # Deliberately before _response_generation_is_active below: that is **local**
                        # cancellation, independent of provider acceptance, which already happened.
                        if _pending_bus_delivery is not None:
                            _bus_instruction, _bus_frames_to_send = _pending_bus_delivery
                            _pending_bus_delivery = None
                            # Like stream_text, copying leaves the reply-return path.
                            # Both payloads were frozen above; tasks never read live state.
                            if _bus_frames_to_send:
                                self._fire_bus_task(
                                    self._publish_provider_frames(
                                        _bus_frames_to_send,
                                        [_FRAME_SOURCE_PROACTIVE]
                                        * len(_bus_frames_to_send),
                                        turn_id=_bus_turn_id,
                                    )
                                )
                            _bus_instruction_task = self._fire_bus_task(
                                self._publish_conversation_turn(
                                    _bus_instruction,
                                    turn_type=_BUS_TURN_TYPE_INSTRUCTION,
                                    conversation_id=_bus_turn_id,
                                    message_count=1,
                                )
                            )
                        if hasattr(chunk, 'usage_metadata') and chunk.usage_metadata:
                            logger.debug(f"🔍 [Usage-Proactive] {chunk.usage_metadata}")
                        if hasattr(chunk, 'response_metadata') and chunk.response_metadata:
                            if 'token_usage' in chunk.response_metadata or 'usage' in chunk.response_metadata:
                                logger.debug(f"🔍 [Meta-Proactive] {chunk.response_metadata}")

                        # Tool-turn sentinel matches stream_text: preceding text already persisted with
                        # tool_calls. Accumulate the final segment anew, or final
                        # AIMessage duplicates it.
                        if getattr(chunk, "tool_round_persisted", False):
                            if self._response_generation_is_active(response_generation):
                                # Pre-tool text still in name-prefix buffers already belongs to tool-turn history;
                                # emit it to users now.
                                await _flush_prefix_buffer()
                            # The round keeps what was shown: the speaker
                            # prefix stripped from it, nor (once cancelled)
                            # text that never left the buffer. Otherwise the
                            # next request feeds the prefix back to the model.
                            self._trim_cancelled_round_text(
                                assistant_message, _turn_tool_rounds,
                            )
                            assistant_message = ""
                            segment_round = self._last_tool_round_of(_turn_tool_rounds)
                            # Next segment is a new semantic unit; detect name prefixes again.
                            line_screen.reset()
                            prefix_buffer = ""
                            prefix_checked = not bool(self._prefix_buffer_size)
                            continue
                        if not self._response_generation_is_active(response_generation):
                            break
                        content = chunk.content if hasattr(chunk, "content") else str(chunk)
                        # A blank before the first text would hide a name prefix.
                        if content and (prefix_checked or prefix_buffer or content.strip()):
                            emit_content = content

                            # ── Prefix detection: buffer initial output and strip character-name prefixes ──
                            if not prefix_checked:
                                prefix_buffer += emit_content
                                if len(prefix_buffer) >= self._prefix_buffer_size:
                                    prefix_checked = True
                                    master_match = self._match_name_prefix(prefix_buffer, self.master_name)
                                    character_match = self._match_name_prefix(prefix_buffer, self.lanlan_name)
                                    if master_match:
                                        logger.info(f"OmniOfflineClient.prompt_ephemeral: 剥离主人名前缀 '{prefix_buffer[:master_match]}'")
                                        emit_content = prefix_buffer[master_match:]
                                    elif character_match:
                                        logger.info(f"OmniOfflineClient.prompt_ephemeral: 剥离角色名前缀 '{prefix_buffer[:character_match]}'")
                                        emit_content = prefix_buffer[character_match:]
                                    else:
                                        emit_content = prefix_buffer
                                else:
                                    continue  # Buffer not full; await more chunks.

                            emit_content = line_screen.feed(emit_content)
                            if not emit_content:
                                continue

                            await _emit_observed_text(emit_content, is_first_chunk)
                            is_first_chunk = False
                            emitted_any = True
                            # This turn actually spoke; show suspended image-reduction notices now.
                            await _emit_pending_budget_notice()

                    # ── Flush prefix buffers when streams end early ──
                    if self._response_generation_is_active(response_generation):
                        await _flush_prefix_buffer()

                    observation_completed = self._response_generation_is_active(response_generation)
                    observation_failed = False
                    if (
                        not assistant_message_total
                        and _is_safety_violation_signal(
                            getattr(self, "_last_finish_reason", None),
                            getattr(self, "_last_block_reason", None),
                        )
                    ):
                        observation_failed = True
                        break
                    if (
                        _dropped_tool_calls
                        and not _acted()
                        and not emitted_any
                        and observation_completed
                        and not _asked_again_for_speech
                        and attempt < max_retries - 1
                    ):
                        # Only calls, no speech. Nothing of that answer was
                        # saved, so the same request is asked once more. Not
                        # after any output, a lone [play_music:...] included:
                        # it already took effect and would run twice.
                        _asked_again_for_speech = True
                        continue
                    break  # Stream ended normally; leave retry loop.

                except _llm_retry_error_types() as e:
                    observation_failed = True
                    error_type = type(e).__name__
                    error_str_lower = str(e).lower()
                    logger.info(f"ℹ️ prompt_ephemeral 捕获到 {error_type} 错误")

                    # Account errors must surface: unpaid/API-key errors abandon retries immediately;
                    # quota errors report then retry, matching stream_text.
                    if '欠费' in error_str_lower or 'standing' in error_str_lower:
                        logger.error(f"prompt_ephemeral: 检测到欠费错误，直接上报: {e}")
                        if self.on_status_message:
                            await self.on_status_message(json.dumps({"code": "API_ARREARS"}))
                        assistant_message = ""
                        assistant_message_total = ""
                        break
                    elif _is_api_key_rejected_error(e):
                        logger.error(f"prompt_ephemeral: 检测到 API Key 错误，直接上报: {e}")
                        if self.on_status_message:
                            await self.on_status_message(json.dumps({"code": "API_KEY_REJECTED"}))
                        assistant_message = ""
                        assistant_message_total = ""
                        break
                    elif (safety_code := _extract_safety_violation_error_code(e)) is not None:
                        logger.warning(f"prompt_ephemeral: 检测到安全策略拦截，终止重试: {e}")
                        if (
                            completion_mode == "response"
                            and self.on_status_message
                            and self._response_generation_is_active(response_generation)
                        ):
                            pending_policy_violation = {
                                "partial": bool(emitted_any or assistant_message_total),
                                "finish_reason": safety_code,
                                "error_type": error_type,
                            }
                        if not emitted_any:
                            assistant_message = ""
                            assistant_message_total = ""
                        break
                    elif 'quota' in error_str_lower or 'time limit' in error_str_lower:
                        logger.warning(f"prompt_ephemeral: 检测到配额错误，上报前端: {e}")
                        if self.on_status_message:
                            await self.on_status_message(json.dumps({"code": "API_QUOTA_TIME"}))

                    # Never retry after emitting text, or frontend combines partial output with regenerated
                    # text. Break directly, allowing partial text through finally persistence.
                    if emitted_any:
                        logger.info(
                            "prompt_ephemeral: %s 发生时已 emit 文本，放弃 retry",
                            error_type,
                        )
                        break

                    if attempt < max_retries - 1:
                        wait_time = retry_delays[attempt]
                        logger.warning(
                            "prompt_ephemeral: LLM 调用失败 (尝试 %d/%d)，%d 秒后重试: %s",
                            attempt + 1, max_retries, wait_time, error_type,
                        )
                        await asyncio.sleep(wait_time)
                        continue

                    # Exhausted retries follow part-B semantics: silent abandonment. Users need not
                    # know proactive failure; log a warning only, truncating str(e) to prevent HTML
                    # error pages flooding logs.
                    logger.warning(
                        "prompt_ephemeral: %s 重试 %d 次后仍失败，静默放弃: %s",
                        error_type, max_retries, str(e)[:200],
                    )
                    assistant_message = ""
                    assistant_message_total = ""
                    break
        except Exception as e:
            observation_failed = True
            if not (getattr(self, "vision_model", "") or ""):
                from utils.legacy_vision import is_image_unsupported_error, mark_chat_image_refused
                if is_image_unsupported_error(e):
                    # Shared with the other image paths: later callbacks and
                    # turns send text only to this chat model.
                    mark_chat_image_refused(_chat_route_config(self), "offline proactive media")
                    # Images already in history would ride along with later
                    # text turns and be rejected again.
                    _drop_pixels = getattr(self, "_drop_history_image_pixels", None)
                    if _drop_pixels is not None:
                        _drop_pixels()
            if _is_api_key_rejected_error(e):
                logger.error(f"prompt_ephemeral: 检测到 API Key 错误，直接上报: {e}")
                if self.on_status_message:
                    await self.on_status_message(json.dumps({"code": "API_KEY_REJECTED"}))
                assistant_message = ""
                assistant_message_total = ""
            elif (safety_code := _extract_safety_violation_error_code(e)) is not None:
                logger.warning(f"prompt_ephemeral: 检测到安全策略拦截: {e}")
                if (
                    completion_mode == "response"
                    and self.on_status_message
                    and self._response_generation_is_active(response_generation)
                ):
                    pending_policy_violation = {
                        "partial": bool(assistant_message_total),
                        "finish_reason": safety_code,
                        "error_type": type(e).__name__,
                    }
                if not assistant_message_total:
                    assistant_message = ""
                    assistant_message_total = ""
            else:
                # Fallback: silently swallow non-API programming/data errors, truncating text
                # against HTML error-page floods. Mirror the APIConnectionError-style branch above:
                # neither sends frontend status_message.
                logger.error(
                    "OmniOfflineClient.prompt_ephemeral 未分类异常 %s: %s",
                    type(e).__name__, str(e)[:200],
                    exc_info=True,
                )
                assistant_message = ""
                assistant_message_total = ""
        except asyncio.CancelledError:
            # The task itself was cancelled (close(), a torn-down caller) with
            # its generation possibly still live: the commit below then
            # places the shown text like a cancelled reply (see stream_text).
            task_cancelled = True
            raise
        finally:
            # Before other finalization, detach base64 from history. Cross-attempt lifetime
            # requires centralized release here, or images accompany every later request.
            response_cancelled = not self._response_generation_is_active(response_generation)
            interrupter_owned = self._take_interrupter_ownership(response_generation)
            self._release_tool_image_slots(_turn_tool_image_slots)
            self._close_context_tool_turn(_turn_context_tools)
            self._finish_response_generation(response_generation)
            if not _turn_tool_rounds:
                # Nothing of this turn can mark a boundary.
                self._proactive_turn_rounds = [
                    entry for entry in getattr(self, "_proactive_turn_rounds", ())
                    if entry[1] is not _turn_tool_rounds
                ]
            # _AsyncStreamWrapper hooks automatically record usage at stream end;
            # avoid manual TokenTracker.record() and double counting.
            committed_text = _strip_nonverbal_directives(assistant_message_total).strip()
            content_committed = bool(committed_text)
            # A call that ran had its side effect and its round stays in the
            # turn's history: the turn was delivered even with nothing said,
            # or a caller retrying it (a requeued agent callback) runs the
            # tool again.
            tool_round_kept = any(
                _find_by_identity(_turn_messages, -1, round_) >= 0
                for round_ in _turn_tool_rounds
            )
            # So is a push answered to the end with nothing but dropped calls,
            # or with a directive beside them. The plugin asked for a line and
            # none came; asked again on every later trigger, the model would
            # mostly call again, and a [play_music:...] it sent would run twice.
            # (The second answer may hold neither: it did come, unlike one whose
            # request was held back because the push had expired meanwhile.)
            only_dropped_calls = (
                bool(
                    _dropped_tool_calls
                    or (_asked_again_for_speech and getattr(self, "_last_finish_reason", None))
                )
                and observation_completed
                and not observation_failed
                and not response_cancelled
                and not task_cancelled
            )
            # Visible ephemeral replies (greeting / agent callbacks / avatar quips) constitute
            # new AI turns users answer next, invalidating screenshots staged for the prior next-user
            # reply. Clear them. persist_response=False replies, e.g. avatar quips, never enter
            # history or change its length, escaping stream_text's history-length marker. Clear at this
            # ephemeral choke point (Codex P2) only after visible text actually appears;
            # aborted/textless attempts retain valid staged screens.
            if content_committed:
                self.set_proactive_screenshot(None)
            # Empty-completion diagnostics mirror stream_text's fallback warning.
            # Proactive failures silently abandon without status_message, but one INFO
            # finish_reason line permits diagnosis. Previous incidents could not distinguish
            # trigger_greeting silently failing because LLM safety blocked output from the LLM
            # actually choosing silence this turn.
            if not content_committed:
                logger.info(
                    "OmniOfflineClient.prompt_ephemeral: 无可提交文本 "
                    "(finish_reason=%s block_reason=%s prompt_tokens=%s model=%s "
                    "completion_mode=%s)",
                    getattr(self, "_last_finish_reason", None),
                    getattr(self, "_last_block_reason", None),
                    getattr(self, "_last_prompt_tokens", None),
                    getattr(self, "model", None),
                    completion_mode,
                )
            elif on_committed_text:
                try:
                    on_committed_text(committed_text)
                except Exception:
                    logger.exception(
                        "prompt_ephemeral on_committed_text callback failed"
                    )
            if (
                pending_policy_violation is None
                and completion_mode == "response"
                and not response_cancelled
                and not task_cancelled
                and self.on_status_message
            ):
                finish_reason = getattr(self, "_last_finish_reason", None)
                block_reason = getattr(self, "_last_block_reason", None)
                if _is_safety_violation_signal(finish_reason, block_reason):
                    pending_policy_violation = {
                        "partial": bool(content_committed),
                        "finish_reason": finish_reason,
                        "block_reason": block_reason,
                        "prompt_tokens": getattr(self, "_last_prompt_tokens", None),
                    }
            if (content_committed or tool_round_kept or only_dropped_calls) and on_committed:
                try:
                    on_committed()
                except Exception:
                    logger.exception("prompt_ephemeral on_committed callback failed")
            cut = response_cancelled or task_cancelled
            if persist_response and (content_committed or cut):
                # Greetings, agent/topic callbacks and voice nudges answer an
                # instruction, not the user. Mark them like finish_proactive_
                # delivery does so the screen-history guard never joins them
                # with the reply to the user's turn (utils/screen_comment_guard).
                # A cut turn with nothing to commit still runs the cut path
                # below: a round its lost sentinel left holding unshown text is
                # trimmed, and an empty reply itself is never written.
                reply = AIMessage(
                    content=assistant_message if content_committed else "",
                    additional_kwargs={"dialog_source": "proactive"},
                )
                # Tells a cancelled reply committed later whether this one
                # began after it (_cancelled_turn_end).
                setattr(reply, _REPLY_GENERATION_ATTR, response_generation)
                if cut:
                    # Whoever cancelled it may already have appended its own
                    # user message; the half that was shown goes before it.
                    # A round whose sentinel the cancellation lost already
                    # holds that half instead.
                    self._keep_shown_text_of_cut_stream(
                        _history_anchor, reply, segment_round,
                        response_generation, _turn_tool_rounds,
                        turn_history=_turn_history,
                    )
                elif _strip_nonverbal_directives(assistant_message).strip():
                    # Only the segment after the last tool round: the text
                    # before it is saved with that round.
                    self._conversation_history.append(reply)
            # Split anti-repeat corpus handling: update memory **before** finalization signals synchronously, without awaits/cancellation,
            # then persist **afterward**. Clients may immediately send next messages after turn end,
            # whose scoring must see committed text; cancellation at persistence awaits must not skip
            # on_response_done's TTS finalization / turn end / request-ID cleanup.
            # Opposing requirements can coexist only after splitting.
            staged_anti_repeat = None
            anti_repeat_text = ""
            if persist_response:
                if completion_mode == "response":
                    if content_committed:
                        anti_repeat_text = committed_text
                elif not _ephemeral_anti_repeat_handled_by_caller.get():
                    published_chunks = _ephemeral_published_text_chunks.get()
                    if published_chunks is not None:
                        anti_repeat_text = _strip_nonverbal_directives(
                            "".join(published_chunks)
                        ).strip()
                    elif self.on_text_delta:
                        anti_repeat_text = _strip_nonverbal_directives(
                            "".join(delivered_delta_chunks)
                        ).strip()
                    elif content_committed and not response_cancelled and not interrupter_owned:
                        anti_repeat_text = committed_text
            if anti_repeat_text:
                try:
                    from memory.anti_repeat import get_anti_repeat_corpus
                    staged_anti_repeat = get_anti_repeat_corpus().stage_output(
                        self.lanlan_name,
                        anti_repeat_text,
                        is_proactive=(completion_mode != "response"),
                    )
                except Exception as _exc:  # pragma: no cover
                    logger.debug("[AntiRepeat] stage reply skipped: %s", _exc)

            def _flush_staged_anti_repeat() -> None:
                if staged_anti_repeat is None:
                    return
                try:
                    from memory.anti_repeat import get_anti_repeat_corpus
                    get_anti_repeat_corpus().flush_staged_detached(staged_anti_repeat)
                except Exception as _exc:  # pragma: no cover
                    logger.debug(
                        "[AntiRepeat] flush reply skipped: %s", _exc,
                    )

            # Everything above is synchronous commit-point bookkeeping.  Keep it
            # before the first cleanup await so cancellation cannot make visible
            # text disappear from callbacks/history while still reaching the user.
            # Passing the owner seq suppresses the reasoning-bubble clear when a
            # newer user turn interleaved and re-pulsed; the call is otherwise
            # idempotent when nothing pulsed or the first token already cleared it.
            # The cleanup await is the window in which an interruption (or a
            # displacing user reply) can claim this finished turn's
            # completion: mark it only for that window and always take the
            # mark back, even if the await raises. A turn taken over mid-reply
            # never marks, so its take reports it as taken over too.
            try:
                if not interrupter_owned:
                    self._mark_completion_pending(
                        response_generation,
                        _completion_kind,
                        finished=not response_cancelled,
                        owner=reply_owner,
                    )
                try:
                    await self._notify_reasoning_done(_reasoning_owner_seq)
                    if (
                        pending_policy_violation is not None
                        and not interrupter_owned
                        and not response_cancelled
                        and not task_cancelled
                        and getattr(self, "_completion_pending_generation", None)
                        == response_generation
                    ):
                        try:
                            await self._emit_ephemeral_policy_violation(
                                **pending_policy_violation
                            )
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            logger.exception(
                                "prompt_ephemeral policy violation notification failed"
                            )
                finally:
                    completion_taken_over = not self._take_completion(response_generation)
                # The callback below is skipped exactly when someone else took the
                # close over: an interrupter (cancel_response mid-reply, or a claim
                # during the cleanup await) or a user reply that displaced this
                # one; that owner closes the turn. A close() cancels without
                # taking anything over, so the callback still runs, as on main.
                #
                # The return value says what happened to the reply, not whether the
                # callback ran: a reply that was fully delivered stays True even if
                # its completion was skipped. Only a cancellation mid-reply makes a
                # response-mode turn report False. Callers that hand state to the
                # completion (the avatar path's turn meta) check it themselves.
                # Error paths fall through to here too, their text dropped: a tool
                # round that already ran still makes the turn count as delivered.
                reported_committed = (content_committed or tool_round_kept or only_dropped_calls) and not (
                    completion_mode == "response" and response_cancelled
                )
                if task_cancelled or response_cancelled:
                    observation_reason = "unknown"
                elif observation_failed:
                    observation_reason = "failed"
                elif observation_completed:
                    observation_reason = "completed"
                else:
                    observation_reason = "unknown"
                if reply_owner is not None and hasattr(reply_owner, "observation_close_reason"):
                    if reply_owner.observation_close_reason == "unknown":
                        reply_owner.observation_close_reason = observation_reason
                if completion_mode == "response":
                    done_callback = response_done_callback or self.on_response_done
                    if not completion_taken_over and done_callback:
                        await done_callback()
                else:
                    proactive_done_cb = getattr(self, "on_proactive_done", None)
                    if not completion_taken_over and proactive_done_cb:
                        await proactive_done_cb(content_committed)
                    elif not completion_taken_over and self.on_response_done:
                        await self.on_response_done()
            finally:
                # Always schedule the detached flush when in-memory staging
                # already succeeded, even if the cleanup await or completion
                # callback raises or is cancelled (never awaits, preserves original exception).
                _flush_staged_anti_repeat()
            # Conversation bus's second record: actual spoken text. Unlike instructions, which ask whether
            # providers received it at first chunk, this asks whether she **spoke**
            # through commitment. Streaming alone is insufficient: non-language-only or discarded
            # partial turns have empty committed_text. Plugins should observe no reply,
            # never empty records or unacknowledged speech. Publish committed_text,
            # after stripping [play_music:], identical to on_committed_text and anti-repeat
            # corpus strings.
            #
            # At the **end** of finally after finalization callbacks: courtesy copies cannot
            # introduce cancellation before user-visible TTS cleanup, turn end, or request-ID
            # cleanup.
            if _observation is not None and _observation["started"]:
                if interrupter_owned:
                    close_reason = "interrupted"
                else:
                    close_reason = observation_reason
                schedule_conversation_fact_observed_best_effort(
                    self.lanlan_name,
                    fact="reply.closed",
                    payload={
                        "reply_id": _bus_turn_id,
                        "input_id": None,
                        "turn_id": _observation.get("turn_id"),
                        "character": self.lanlan_name,
                        "text": committed_text or None,
                        "origin": _observation["origin"],
                        "audio_expected": None,
                        "text_state": "closed",
                        "close_reason": close_reason,
                        "occurred_at": time.time(),
                    },
                )
            if content_committed and _bus_instruction_task is not None:
                # Preserve order by **chaining**, not waiting. Instructions/replies share a turn and
                # plugins require that sequence, but awaiting instruction tasks inside finally
                # lets stalled bridges hang proactive finalization, recreating what moving publishing
                # outside return paths was meant to avoid.
                #
                # Chain reply copying **after** instruction tasks and fire together,
                # preserving order without waiting or inventing timeouts.
                #
                # Task None suppresses **the entire reply** under the above criterion. Either
                # this turn never reached instruction publishing, or in-flight copies reached
                # capacity and rejected the instruction; neither leaves instructions on buses,
                # while message_count=2 replies falsely promise complete turns to plugins.
                # Such dishonest records are worse than missing records.
                self._fire_bus_task(
                    self._publish_reply_after_instruction(
                        _bus_instruction_task,
                        committed_text,
                        turn_type=_BUS_TURN_TYPE_REPLY,
                        conversation_id=_bus_turn_id,
                        # Two records total so far: instruction + this reply. Receiving
                        # plugins therefore know they hold the complete turn.
                        message_count=2,
                        **({"metadata": {
                            "reply_id": reply_owner.observation_id,
                            "input_id": reply_owner.observation_input_id,
                            "origin": reply_owner.observation_origin,
                        }} if reply_owner is not None and hasattr(reply_owner, "observation_id") else (
                            {"metadata": {"reply_id": _bus_turn_id, "origin": _observation["origin"]}}
                            if _observation is not None else {}
                        )),
                    )
                )

        return reported_committed

    async def cancel_response(self) -> bool:
        """Cancel the current response; the caller takes over closing its turn.

        The generation is recorded as interrupter-owned, so its completion
        callback does not run: the interrupter closes the turn
        (``TurnMixin._interrupt_offline_reply``). ``close()`` cancels through
        ``_cancel_response_generation`` instead and owns nothing, so a reply
        cut by a session close still runs its completion, as on main.
        """
        live = getattr(self, "_active_response_generation", None)
        cancelled = self._cancel_response_generation()
        if cancelled and live is not None:
            self._record_handed_over(live)
        return cancelled

    async def _cancel_external_voice_submit_task(self) -> bool:
        """Cancel the narrow external-ASR child task, if another task owns it.

        A generation the child is streaming runs its ``finally`` as soon as
        the child is cancelled: its own completion, unless it was taken over
        first. ``handle_interruption`` takes it over before calling this;
        ``close()`` takes nothing over, so the completion still runs, as on
        main.
        """

        submit_task = getattr(self, "_external_voice_submit_task", None)
        if (
            submit_task is None
            or submit_task is asyncio.current_task()
        ):
            return False
        if not submit_task.done():
            submit_task.cancel()
        await asyncio.gather(submit_task, return_exceptions=True)
        if getattr(self, "_external_voice_submit_task", None) is submit_task:
            self._external_voice_submit_task = None
        return True

    async def handle_interruption(self) -> str:
        """Handle user interruption - cancel current response.

        Returns what was interrupted, as an ``InterruptedReply``: the kind of
        turn end its completion would have sent ("response" or
        "agent_callback"), or "" when nothing was. Either a live generation
        (streaming or paused by a guard) was cancelled, or a finished one had
        not yet run its completion callback, which is claimed here and will
        not run (``finished`` is then True). The caller now owns that turn's
        close; it closes the interrupted AI turn only then, so a reply whose
        completion is already running never gets a second turn end. The
        value is truthy exactly when something was interrupted.

        Only one reply is ever taken over, as a displacing begin does
        (``_take_displaced_reply``): a pending completion is claimed only
        when no generation is live. One still pending beside a live
        generation belongs to a reply cut by ``close()``, which took nothing
        over, so it is left to run its own completion rather than claimed
        and then closed by nobody.

        The reply is taken over before the independent-ASR child task is
        cancelled, since that task may be the one streaming it. Taken over,
        its ``stream_text`` skips its completion and keeps the part it
        already showed (``_keep_shown_text_of_cut_stream``); otherwise its
        ``finally`` would run the whole completion (turn end, wrap-up) inside
        this interruption and leave nothing to report here.
        """
        if getattr(self, "_active_response_generation", None) is not None:
            logger.info("Handling text mode interruption")
            # Read before the cancel: retiring the generation drops its owner.
            interrupted = InterruptedReply(
                getattr(self, "_active_completion_kind", "response") or "response",
                owner=getattr(self, "_active_reply_owner", None),
            )
            await self.cancel_response()
        else:
            interrupted = self._claim_pending_completion()
        try:
            if await self._cancel_external_voice_submit_task():
                logger.info("Cancelling pending external voice submit")
        except asyncio.CancelledError as exc:
            # Cancelled itself while waiting for the child task: the reply is
            # taken over already, so whoever awaited this still has to close
            # it (``interrupted_reply`` on the cancellation).
            if interrupted:
                exc.interrupted_reply = interrupted
            raise
        return interrupted

    async def handle_messages(self) -> None:
        """
        Compatibility method for OmniRealtimeClient interface.
        In text mode, this is a no-op as we don't have a persistent connection.
        """
        # Keep this task alive to match the interface; nothing ever sets this event,
        # so the task sleeps until it is cancelled instead of waking every second.
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            logger.info("Text mode message handler cancelled")

    async def _publish_reply_after_instruction(
        self,
        instruction_task,
        content: str,
        **kwargs,
    ) -> None:
        """Publish the proactive reply, but never before its instruction.

        The two are one round and a plugin reads them in order. Waiting for the
        instruction on the turn itself would let a stalled bridge hang the
        turn's teardown, so the wait lives here, inside the copy that is
        already off the response path.

        The instruction task swallows its own failures, so this only ever ends
        when it does -- and if it is cancelled (``close()``), that cancellation
        propagates and this reply is dropped with it. Correct: a reply on the
        bus with no instruction in front of it reads as a sentence with no
        cause.

        Waiting is not enough, though: the task **finishing** says nothing
        about whether the instruction was even sent. The publisher swallows a
        refusal and a raise alike, so the result is read here and a reply whose
        instruction never reached the socket is dropped rather than sent out
        carrying ``message_count=2``.

        This gate reaches only as far as the socket, and must not be read as
        "no orphan reply is possible". ``publish_conversation_turn_observed
        _best_effort`` says so itself: its ``True`` means "handed to the
        socket", never "a plugin will see it". Three hops follow -- the
        agent-side ``_forward_conversation_turn``, the bridge, and ingest -- and
        the reply has already been released by the time any of them can drop
        the instruction. Closing that window for good needs an acknowledgement
        from the store hop, or publishing the pair atomically; neither belongs
        in this change.

        ``instruction_task`` is never ``None`` here -- the caller drops the
        whole reply in that case rather than publishing an orphan. The guard
        stays as a belt for a direct caller, and it is the reason the caller's
        check cannot be relaxed into "wait if we have one".
        """
        if instruction_task is not None:
            if not await instruction_task:
                logger.debug(
                    "proactive reply not copied: its instruction never reached "
                    "the bus",
                )
                return
        await self._publish_conversation_turn(content, **kwargs)

    async def close(self) -> None:
        """Close the client and cleanup resources."""
        # ``_cancel_bus_copies`` latches before it drains, which is what makes
        # this safe: draining alone races -- a stream parked on its first chunk
        # wakes up after the drain, fires a fresh copy, and that one outlives
        # the closed session, the exact thing the drain exists to prevent.
        await self._cancel_bus_copies()
        await self._cancel_external_voice_submit_task()
        # Supersedes the bare ``_is_responding = False``: retiring the active
        # generation also stops a mid-flight turn from resuming (its
        # ``_resume_response_generation`` no longer matches) against a closed
        # client.
        self._cancel_response_generation()
        self._conversation_history = []
        self._spoken_turns().clear()
        self._pending_images.clear()
        if hasattr(self, "_request_staged_images"):
            self._request_staged_images.clear()
        self.set_proactive_screenshot(None)
        if self.llm:
            try:
                await self.llm.aclose()
            except Exception as e:
                logger.warning(f"OmniOfflineClient.close: aclose failed: {e}")
            self.llm = None
        # Like switch_model, genai.Client's synchronous/asynchronous halves own separate httpx
        # pools; close both via _close_genai_client.
        if self._genai_client is not None:
            try:
                await _close_genai_client(self._genai_client)
            except Exception as e:
                logger.warning(f"OmniOfflineClient.close: genai client close failed: {e}")
            self._genai_client = None
        # Clients a switch replaced while a reply was streaming: the session
        # is going, so nothing waits for that reply to return any more.
        await _close_retired_clients(self)
        self._genai_tools_unsupported = False
        self._openai_tools_unsupported = False
        self._openai_tools_unsupported_with_images = False
        logger.info("OmniOfflineClient closed")
