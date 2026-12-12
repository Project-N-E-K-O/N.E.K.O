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
"""Tool-calling surface for ``LLMSessionManager``: register/unregister
and sync of tools, the builtin tools (``recall_memory``, public knowledge,
and the two task tools ``dispatch_task`` / ``query_tasks``), and tool-call
dispatch.

Method-only mixin: every instance attribute is assigned in
``LLMSessionManager.__init__`` (``main_logic.core.manager``).
"""

from main_logic.platform_turn import dialogue_access_for
from main_logic.dialogue_access import allows_dialogue_access

import asyncio
import os

from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic import public_knowledge
from main_logic import nekopower_enable
from main_logic.activity.system_signals import is_remote_backend_deployment
from main_logic.core._shared import (
    _recall_memory_ids_sink,
    _reply_observation_owner,
    _tool_call_fallback_turn_id,
    _toolkit_call_arrival_owner,
    _toolkit_call_outcome_entry,
    _toolkit_include_offline_only,
)
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolOwnerCheck, ToolResult
from main_logic.toolkit.turn_check import (
    INTERRUPTED,
    NOT_COUNTED,
    PENDING,
    ToolkitCall,
    carry_user_turn_serial,
    user_turn_serial_of,
)
from config.prompts.prompts_sys import _loc
from config.turn_context_settings import (
    RECALL_MEMORY_TOOL_BUDGET_MS,
    RECALL_MEMORY_TOOL_TIMEOUT_SECONDS,
)
from config.prompts.prompts_task_tools import (
    DISPATCH_TOOL_DESCRIPTION,
    DISPATCH_TOOL_NAME,
    DISPATCH_TOOL_TASK_DESCRIPTION,
    QUERY_TOOL_DESCRIPTION,
    QUERY_TOOL_ID_DESCRIPTION,
    QUERY_TOOL_NAME,
    QUERY_TOOL_QUESTION_DESCRIPTION,
    TASK_TOOL_EMPTY,
    TASK_TOOL_QUERY_UNREACHABLE,
    TASK_TOOL_UNCERTAIN,
    TASK_TOOL_UNREACHABLE,
)
from config.prompts.prompts_nekopower_enable import (
    ENABLE_ALREADY_ON,
    ENABLE_ASKED,
    ENABLE_COOLDOWN,
    ENABLE_FAILURE_REASONS,
    ENABLE_NEKOPOWER_TOOL_DESCRIPTION,
    ENABLE_NEKOPOWER_TOOL_NAME,
    ENABLE_REPORT_ACCEPTED,
    ENABLE_REPORT_ACCEPTED_NOT_RENEWED,
    ENABLE_REPORT_DECLINED,
    ENABLE_REPORT_DECLINED_COOLDOWN,
    ENABLE_REPORT_EXPIRED,
    ENABLE_REPORT_FAILED,
    ENABLE_REPORT_NOTE,
    ENABLE_REPORT_OFF_AGAIN,
    ENABLE_REPORT_WORDS,
    ENABLE_REMOTE,
    ENABLE_UNAVAILABLE,
    ENABLE_WAITING,
)
from config.prompts.prompts_toolkit import TOOLKIT_TOOL_NAME
from config.prompts.prompts_memory import (
    RECALL_MEMORY_TOOL_DESCRIPTION,
    RECALL_MEMORY_TOOL_QUERY_DESCRIPTION,
    RECALL_MEMORY_TOOL_TIME_DESCRIPTION,
    RECALL_MEMORY_TOOL_NO_RESULT,
    RECALL_MEMORY_TOOL_NO_RESULT_LOOSEN,
    RECALL_MEMORY_TOOL_FOUND_HEADER,
    _normalize_memory_prompt_lang,
)
from config.prompts.prompts_turn_context import (
    RECALL_MEMORY_TIME_FALLBACK_HEADER,
    RECALL_MEMORY_WINDOW_LIST_HEADER,
)
from ._shared import logger


class ToolCallingMixin:
    """Tool-calling surface methods (see module docstring)."""

    def _allows_dialogue_access(self, capability, *, tool_name="") -> bool:
        return allows_dialogue_access(
            dialogue_access_for(self), capability, tool_name=tool_name,
        )

    def _is_dialogue_tool_allowed(self, name: str) -> bool:
        if not self._allows_dialogue_access("tool", tool_name=name):
            return False
        # Existing recall reads desktop memory. Its name alone cannot grant
        # access. Future platform recall needs an explicit scoped handler.
        if name != "recall_memory":
            return True
        from main_logic.platform_turn import current_platform_turn
        if current_platform_turn(self) is not None:
            held = self.tool_registry.get(name)
            if held is None or (held.metadata or {}).get("source") != "builtin":
                return False
        return self._allows_dialogue_access("desktop_context")

    def _dialogue_tool_definitions(self, *, session_snapshot=False):
        if session_snapshot:
            # A live session outlives a request-local platform policy. Keep its
            # definitions governed by the manager; execution still checks the
            # current request on every tool call (including stale definitions).
            policy = getattr(self, "_dialogue_access", None)
            return [tool for tool in self.tool_registry.all()
                    if allows_dialogue_access(policy, "tool", tool_name=tool.name)
                    and (tool.name != "recall_memory"
                         or allows_dialogue_access(policy, "desktop_context"))]
        return [tool for tool in self.tool_registry.all()
                if self._is_dialogue_tool_allowed(tool.name)]

    @staticmethod
    def _denied_dialogue_tool_result(call) -> ToolResult:
        return ToolResult(
            call_id=call.call_id, name=call.name,
            output={"error": "dialogue_tool_not_allowed"},
            is_error=True, error_message="dialogue_tool_not_allowed",
        )

    @staticmethod
    def _held_by_builtin(registry, name: str) -> bool:
        """Whether ``name`` is held by the built-in tool (or by nothing yet)."""
        held = registry.get(name) if registry is not None else None
        return held is None or (held.metadata or {}).get("source") == "builtin"

    def _self_settings_tool_name(self) -> str:
        """Return the built-in self_settings tool name without requiring an eager import."""
        try:
            from main_logic.self_settings import service as self_settings_service

            return str(getattr(self_settings_service, "TOOL_NAME", "self_settings") or "self_settings")
        except ImportError:
            return "self_settings"

    def _defers_acted_mark(self, tool_name: str) -> bool:
        """Whether a built-in tool decides ``_turn_acted_through_tools`` based on its own execution.

        ``self_settings`` serves both read-only queries (``list`` / ``get``) and
        state-changing actions (``set`` / ``undo`` / confirmation card emission).
        ``toolkit`` likewise: whether a call acted depends on its action
        (``ActionSpec.acts``) and on reaching a definitive outcome.
        Deferring the mark keeps pure lookups separate from actual mutations.
        """
        if tool_name not in (self._self_settings_tool_name(), TOOLKIT_TOOL_NAME):
            return False
        held = self.tool_registry.get(tool_name)
        return held is None or (held.metadata or {}).get("source") == "builtin"

    def _only_looks_up(self, tool_name: str) -> bool:
        """Whether a tool is one of the built-in ones that only look something up.

        A turn in which she called nothing but these has not acted, so what
        she said in it is still checked afterwards (see ``cross_server``); any
        other tool call is an action whose result is the one judgement of
        that turn. A tool of another source that holds one of these names is
        not known to only look up.
        """
        if tool_name not in (
            "recall_memory", public_knowledge.TOOL_NAME, QUERY_TOOL_NAME,
        ):
            return False
        held = self.tool_registry.get(tool_name)
        return held is None or held.metadata.get("source") == "builtin"

    # ------------------------------------------------------------------
    # Tool calling — public API for agent_server / plugins
    # ------------------------------------------------------------------

    def register_tool(
        self,
        tool: ToolDefinition,
        *,
        replace: bool = True,
        owner_check: ToolOwnerCheck | None = None,
    ) -> None:
        """Register a tool with the unified registry.

        - ``tool.handler`` is an in-process callable (recommended) — same-process
          agent_bridge / built-in features take this path.
        - When ``tool.handler is None``, calls are routed to ``ToolRegistry``'s
          ``remote_dispatcher``, used for cross-process plugins / agent_server.
          The latter is attached by main_server at startup (HTTP forwarding to
          the corresponding plugin).

        ⚠️ This is the **synchronous** entry: it only updates registry state;
        session sync runs fire-and-forget via ``_fire_task``. If the caller needs
        to wait until "the tool is genuinely live on the wire" before returning,
        use ``await register_tool_and_sync(...)`` instead (the HTTP
        /api/tools/register endpoint already uses that path automatically).

        ``owner_check`` makes the write conditional on who holds the name; see
        ``ToolRegistry.register`` (raises ``ToolOwnershipError`` on refusal,
        nothing is synced then).
        """
        self.tool_registry.register(tool, replace=replace, owner_check=owner_check)
        self._fire_task(self._sync_tools_to_active_session())

    async def register_tool_and_sync(
        self,
        tool: ToolDefinition,
        *,
        replace: bool = True,
        owner_check: ToolOwnerCheck | None = None,
    ) -> None:
        """The awaitable version of ``register_tool``: registers, then waits for the session sync push to finish.

        For remote entries like HTTP `/api/tools/register` — by the time the
        caller gets the response, the tools on the active/pending sessions are
        already up to date, with no "returned ok but the next model call still
        can't see the tool" window. Serialization is guaranteed by
        ``_tool_sync_lock``: multiple concurrent registers can't put the wire's
        session.update out of order.

        ⚠️ ``raise_on_failure=True``: if the session.update genuinely fails on the
        wire, propagate the exception upward, so HTTP /api/tools doesn't return a
        false ok=true.

        ``owner_check``: as in ``register_tool``.
        """
        self.tool_registry.register(tool, replace=replace, owner_check=owner_check)
        await self._sync_tools_to_active_session(raise_on_failure=True)

    def unregister_tool(self, name: str, *, owner_check: ToolOwnerCheck | None = None) -> bool:
        """Remove a tool; ``owner_check`` makes it conditional, see ``ToolRegistry.unregister``."""
        holders = self._yielding_builtin_holders()
        existed = self.tool_registry.unregister(name, owner_check=owner_check)
        if existed:
            self._refill_vacated_builtins(holders)
            self._fire_task(self._sync_tools_to_active_session())
        return existed

    async def unregister_tool_and_sync(self, name: str, *, owner_check: ToolOwnerCheck | None = None) -> bool:
        """The awaitable version of ``unregister_tool``."""
        holders = self._yielding_builtin_holders()
        existed = self.tool_registry.unregister(name, owner_check=owner_check)
        if existed:
            self._refill_vacated_builtins(holders)
            await self._sync_tools_to_active_session(raise_on_failure=True)
        return existed

    def list_tools(self) -> list[str]:
        return self.tool_registry.names()

    def clear_tools(self, *, source: str | None = None) -> int:
        holders = self._yielding_builtin_holders()
        n = self.tool_registry.clear(source=source)
        if n > 0:
            self._refill_vacated_builtins(holders)
            self._fire_task(self._sync_tools_to_active_session())
        return n

    async def clear_tools_and_sync(self, *, source: str | None = None) -> int:
        holders = self._yielding_builtin_holders()
        n = self.tool_registry.clear(source=source)
        if n > 0:
            self._refill_vacated_builtins(holders)
            await self._sync_tools_to_active_session(raise_on_failure=True)
        return n

    def _make_tool_call_handler(self, session):
        async def _handle(call: ToolCall) -> ToolResult:
            return await self._on_tool_call(call, invoking_session=session)

        return _handle

    @staticmethod
    def _is_screen_toolkit_call(call: ToolCall) -> bool:
        """Whether ``call`` targets the ``screen`` component of ``toolkit``."""
        return (
            call.name == TOOLKIT_TOOL_NAME
            and isinstance(call.arguments, dict)
            and str(call.arguments.get("component") or "").strip().lower() == "screen"
        )

    async def _on_tool_call(
        self,
        call: ToolCall,
        *,
        invoking_session=None,
    ) -> ToolResult:
        """Bridge invoked by both clients when the model emits a tool
        call. Forwards to the registry (process-global, outliving any
        single session), then routes any images the tool returned.
        """
        if not self._is_dialogue_tool_allowed(call.name):
            return self._denied_dialogue_tool_result(call)
        # Only the built-in toolkit's ``screen`` component (on offline sessions)
        # gets screen-capture gates and tracking: realtime sessions do not offer
        # ``screen``, and other toolkit components (e.g. ``music``) or a plugin
        # tool registered under the name take the ordinary path.
        current_session = getattr(self, "session", None)
        turn_session = invoking_session if invoking_session is not None else current_session
        include_offline_only = not isinstance(turn_session, OmniRealtimeClient)
        screen_toolkit_call = self._is_screen_toolkit_call(call) and include_offline_only
        builtin_screen_reader = screen_toolkit_call and ToolCallingMixin._held_by_builtin(
            self.tool_registry, TOOLKIT_TOOL_NAME
        )
        if builtin_screen_reader:
            from main_logic.screen_inspection import failure

            if (invoking_session is not None and invoking_session is not current_session) or (
                call.reply_owner is not None
                and call.reply_owner != getattr(current_session, "_active_reply_owner", None)
            ):
                rejected = failure(self, "superseded")
                return ToolResult(call_id=call.call_id, name=call.name,
                                  output=rejected["output"], is_error=True,
                                  screen_evidence=True)
            # Only a reply to the user's own input may look. Agent-callback,
            # greeting and other proactive replies run through prompt_ephemeral
            # with tools too, and complete as "agent_callback". An avatar
            # interaction (poke / pat) completes as "response" but is not a
            # question about the screen; its reply turn carries that kind.
            turn_owner = call.reply_owner if call.reply_owner is not None else getattr(
                turn_session, "_active_reply_owner", None)
            turn_meta = getattr(turn_owner, "meta", None)
            if getattr(turn_session, "_active_completion_kind", "response") != "response" or (
                isinstance(turn_meta, dict) and turn_meta.get("kind") == "avatar_interaction"
            ):
                rejected = failure(self, "not_user_turn")
                return ToolResult(call_id=call.call_id, name=call.name,
                                  output=rejected["output"], is_error=True,
                                  screen_evidence=True)
        # Capture the current speech_id BEFORE the first await (light_bubble) so
        # unowned calls (reply_owner=None) still detect a turn switch that happens
        # while the wait-bubble send is in flight.
        fallback_turn_id = str(getattr(self, "current_speech_id", "") or "")
        builtin_toolkit = False
        arrival_owner = ""
        if call.reply_owner is None and fallback_turn_id:
            # A realtime response that called a tool is continued after its
            # response.done (see _link_tool_continuation); the continuation
            # belongs to whoever made this call.
            arrival_owner = self._toolkit_turn_owner(fallback_turn_id)
            self._remember_bounded("_tool_call_turn_ids", fallback_turn_id, arrival_owner)
        elif call.name == TOOLKIT_TOOL_NAME:
            # A call with a reply owner keeps the ownership of its turn as it
            # is now, whatever a session swap opens while it waits.
            arrival_turn = str(getattr(call.reply_owner, "speech_id", "") or "") or fallback_turn_id
            arrival_owner = self._toolkit_turn_owner(arrival_turn)
        # Marked before any await, so the turn end of this reply carries it
        # and a turn started meanwhile does not. Each call owns a provisional
        # entry until the final permission check; denying it cannot clear
        # other calls' action marks. For self_settings / toolkit the entry (``_turn_provisional_acts``, read with the turn's flag by
        # ``_close_turn_tool_state``): if the built-in one runs after all
        # (the other source left while we waited), only this entry is taken
        # back, and the built-in one marks the turn itself on a definitive
        # acting outcome; other calls' marks are untouched.
        self_marking_names = (self._self_settings_tool_name(), TOOLKIT_TOOL_NAME)
        provisional_entry = None
        if not self._only_looks_up(call.name) and not self._defers_acted_mark(call.name):
            provisional_entry = object()
            provisional = getattr(self, "_turn_provisional_acts", None)
            if not isinstance(provisional, set):
                provisional = set()
                self._turn_provisional_acts = provisional
            provisional.add(provisional_entry)
        # The built-in toolkit's calls go in their turn's record on arrival,
        # before any await: a realtime turn can close while the call still
        # runs, and the post-turn check must still see that she called it.
        # The handler fills in the outcome (main_logic.toolkit.turn_check).
        toolkit_entry = None
        if call.name == TOOLKIT_TOOL_NAME and self._toolkit_is_builtin() and not builtin_screen_reader:
            # Under the user turn the reply answers, read now: a newer turn
            # may start (and an older reply close) while it runs.
            if call.reply_owner is not None:
                arrival_turn = str(getattr(call.reply_owner, "speech_id", "") or "") or fallback_turn_id
            else:
                arrival_turn = fallback_turn_id
            toolkit_entry = ToolkitCall(
                TOOLKIT_TOOL_NAME, PENDING,
                user_turn_serial_of(self, arrival_turn, pin=arrival_owner == "user"),
            )
            outcomes = getattr(self, "_turn_toolkit_outcomes", None)
            if not isinstance(outcomes, list):
                outcomes = []
                self._turn_toolkit_outcomes = outcomes
            outcomes.append(toolkit_entry)
        light_bubble = getattr(self, "_push_focus_thinking", None)
        if light_bubble is not None and not getattr(self, "_turn_has_spoken", False):
            # She called a tool before saying anything this turn: the chat
            # shows the "…" bubble until her first words arrive
            # (send_lanlan_response clears it) or the turn ends.
            self._tool_wait_bubble = True
            try:
                await light_bubble(True)
            except asyncio.CancelledError:
                if toolkit_entry is not None and toolkit_entry[1] == PENDING:
                    # Called, but it never ran: nor did it act.
                    toolkit_entry[1] = INTERRUPTED
                # Nor did a call some other source would have run.
                provisional = getattr(self, "_turn_provisional_acts", None)
                if provisional_entry is not None and isinstance(provisional, set):
                    provisional.discard(provisional_entry)
                raise
            except Exception:
                logger.debug("[%s] lighting the tool-wait bubble failed", self.lanlan_name, exc_info=True)
        if not self._is_dialogue_tool_allowed(call.name):
            if provisional_entry is not None:
                self._turn_provisional_acts.discard(provisional_entry)
            if toolkit_entry is not None and toolkit_entry[1] == PENDING:
                toolkit_entry[1] = INTERRUPTED
            return self._denied_dialogue_tool_result(call)
        if provisional_entry is not None and call.name not in self_marking_names:
            self._turn_provisional_acts.discard(provisional_entry)
            current_turn = str(getattr(self, "current_speech_id", "") or "")
            if ((not fallback_turn_id and not current_turn)
                    or fallback_turn_id in self._toolkit_turn_lineage(current_turn)):
                self._turn_acted_through_tools = True
        if call.reply_owner is not None:
            from main_logic.reply_tail import reply_tail_registry

            tool = self.tool_registry.get(call.name)
            if tool is not None and tool.handler is None and tool.metadata.get("reply_tail") is True:
                call.host_reply = reply_tail_registry.tool_context(
                    self, call.reply_owner, call.call_id, str(tool.metadata.get("source", "")),
                )
        # Lighting the bubble can yield to a replacement session or reply.
        # Recheck immediately before capture, with no intervening await.
        capture_owner = None
        if screen_toolkit_call and ToolCallingMixin._held_by_builtin(
            self.tool_registry, TOOLKIT_TOOL_NAME
        ) != builtin_screen_reader:
            # Another registration took ``toolkit`` meanwhile: the screen gates
            # applied (or skipped) above were for the other holder, so this call is void.
            from main_logic.screen_inspection import failure

            provisional = getattr(self, "_turn_provisional_acts", None)
            if provisional_entry is not None and isinstance(provisional, set):
                provisional.discard(provisional_entry)
            if toolkit_entry is not None and toolkit_entry[1] == PENDING:
                toolkit_entry[1] = NOT_COUNTED
            rejected = failure(self, "superseded")
            return ToolResult(call_id=call.call_id, name=call.name,
                              output=rejected["output"], is_error=True,
                              screen_evidence=builtin_screen_reader,
                              not_screen_evidence=not builtin_screen_reader)
        if builtin_screen_reader:
            from main_logic.screen_inspection import _owner, failure

            current_session = getattr(self, "session", None)
            if (invoking_session is not None and invoking_session is not current_session) or (
                call.reply_owner is not None
                and call.reply_owner != getattr(current_session, "_active_reply_owner", None)
            ):
                if toolkit_entry is not None and toolkit_entry[1] == PENDING:
                    toolkit_entry[1] = NOT_COUNTED
                rejected = failure(self, "superseded")
                return ToolResult(call_id=call.call_id, name=call.name,
                                  output=rejected["output"], is_error=True,
                                  screen_evidence=True)
            capture_owner = _owner(self)
            if isinstance(invoking_session, OmniOfflineClient):
                async def screen_capture_still_valid(owner):
                    from main_logic.screen_inspection import _check_permission, InspectionError

                    def clear_owned_snapshot():
                        state = getattr(self, "_screen_inspection_state", None)
                        if isinstance(state, dict) and state.get("owner") == owner:
                            images = state.get("images")
                            if isinstance(images, dict):
                                images.clear()

                    try:
                        await _check_permission(self, owner)
                        return True
                    except InspectionError:
                        clear_owned_snapshot()
                        return False
                    except Exception:
                        clear_owned_snapshot()
                        logger.warning(
                            "Screen capture consent revalidation failed; dropping evidence",
                            exc_info=True,
                        )
                        return False

                invoking_session.screen_capture_still_valid = screen_capture_still_valid
        if call.name in (DISPATCH_TOOL_NAME, self._self_settings_tool_name(), TOOLKIT_TOOL_NAME):
            # The reply that emitted the call may finish after a new user input.
            # A provider without reply ownership has no attributable input here.
            owner_token = _reply_observation_owner.set(call.reply_owner)
            turn_token = _tool_call_fallback_turn_id.set(fallback_turn_id)
            # A plugin may hold the name "toolkit"; only the built-in one's
            # results expire. Read with no await before execute(), which looks
            # the definition up before its own first await: the one read here
            # is the one that runs.
            builtin_toolkit = call.name == TOOLKIT_TOOL_NAME and self._toolkit_is_builtin()
            # Still this call's turn, also when a hot swap or truncation
            # recovery carried the reply to a new id (_carry_reply_turn).
            same_turn = fallback_turn_id in self._toolkit_turn_lineage(
                str(getattr(self, "current_speech_id", "") or "")
            )
            if call.name in self_marking_names:
                runs_builtin = self._defers_acted_mark(call.name)
                provisional = getattr(self, "_turn_provisional_acts", None)
                if provisional_entry is not None and isinstance(provisional, set):
                    # Taken back either way: a built-in call marks the turn
                    # itself, another source's call becomes a mark below.
                    provisional.discard(provisional_entry)
                if not runs_builtin and same_turn:
                    # Another source holds the name now (or still): its call
                    # is an action of this turn, never of one started since.
                    self._turn_acted_through_tools = True
            # The handler keeps the ownership decided on arrival: an inject's
            # call that waited out its outcome window above is still hers.
            owner_at_arrival_token = _toolkit_call_arrival_owner.set(arrival_owner)
            entry_token = _toolkit_call_outcome_entry.set(toolkit_entry)
            offline_only_token = _toolkit_include_offline_only.set(include_offline_only)
            try:
                result = await self.tool_registry.execute(call)
            finally:
                if toolkit_entry is not None and toolkit_entry[1] == PENDING:
                    if not builtin_toolkit:
                        # Another source ran the call after all: not a toolkit call of the turn.
                        toolkit_entry[1] = NOT_COUNTED
                    else:
                        # Cancelled (or failed) before the handler filled it in:
                        # called, but it did not act.
                        toolkit_entry[1] = INTERRUPTED
                _toolkit_include_offline_only.reset(offline_only_token)
                _toolkit_call_outcome_entry.reset(entry_token)
                _toolkit_call_arrival_owner.reset(owner_at_arrival_token)
                _tool_call_fallback_turn_id.reset(turn_token)
                _reply_observation_owner.reset(owner_token)
        elif call.name == "recall_memory":
            recalled_ids: list[str] = []
            recall_token = _recall_memory_ids_sink.set(recalled_ids)
            try:
                result = await self.tool_registry.execute(call)
            finally:
                _recall_memory_ids_sink.reset(recall_token)
            if recalled_ids:
                result.recalled_memory_ids = tuple(recalled_ids)
        else:
            result = await self.tool_registry.execute(call)
        if not self._is_dialogue_tool_allowed(call.name):
            return self._denied_dialogue_tool_result(call)
        if call.name == TOOLKIT_TOOL_NAME and builtin_toolkit and not builtin_screen_reader and self._toolkit_result_expires(call, include_offline_only=include_offline_only):
            result.expires_with_reply = True
        def capture_rejection():
            # Keep the capture's original revocation epoch, even if consent
            # is enabled again.
            if getattr(self, "_proactive_vision_enabled", None) is False:
                return "disabled"
            if capture_owner != _owner(self) or (
                call.reply_owner is not None
                and call.reply_owner != getattr(getattr(self, "session", None), "_active_reply_owner", None)
            ):
                return "superseded"
            return None

        if builtin_screen_reader:
            result.screen_evidence = True
        elif screen_toolkit_call:
            # Another source's tool ran under ``toolkit`` with component=screen:
            # the client keeps its result as an ordinary tool result.
            result.not_screen_evidence = True
        # A capture that is already stale must not move the session to the
        # vision model on behalf of a reply that no longer owns it.
        stale_before_route = capture_owner is not None and capture_rejection() is not None
        if result.images and not stale_before_route:
            await self._route_tool_images(
                result, invoking_session=invoking_session,
                abandon_if=(
                    (lambda: capture_rejection() is not None)
                    if capture_owner is not None else None
                ),
            )
            if not self._is_dialogue_tool_allowed(call.name):
                return self._denied_dialogue_tool_result(call)
        # Preparing the vision route can yield after capture's final check.
        if capture_owner is not None:
            reason = capture_rejection()
            # The handler's own report that consent or the shared source is
            # gone moved the owner itself (earlier evidence is void); it
            # reaches the model as is, with its own guidance.
            # Only that move: a replaced session or reply still wins.
            if reason == "superseded" and result.is_error and isinstance(result.output, dict) and (
                result.output.get("reason") in ("disabled", "scope_changed")
            ) and capture_owner[:-1] == _owner(self)[:-1] and (
                call.reply_owner is None
                or call.reply_owner == getattr(getattr(self, "session", None), "_active_reply_owner", None)
            ):
                reason = None
            if reason:
                rejected = failure(self, reason)
                return ToolResult(call_id=call.call_id, name=call.name,
                                  output=rejected["output"], is_error=True,
                                  screen_evidence=True)
            # Only a result that carries capture evidence (frames, snapshot
            # ids, window titles) is tracked for consent; a refusal such as
            # ``disabled`` must reach the model as is.
            if not result.is_error:
                result.screen_capture_owner = capture_owner
        return result

    async def _route_tool_images(
        self,
        result: ToolResult,
        *,
        invoking_session=None,
        abandon_if=None,
    ) -> None:
        """Get a tool's pictures in front of the model, or say they never got there.

        One choke point for both clients, because the answer depends on the
        session the call arrived on -- which a plugin cannot see, and which
        changes when the user swaps voice for text mid-conversation.

        An offline session is asked to make itself able to look
        (``prepare_for_tool_images``): the same permanent switch to the
        configured vision model that a dragged-in screenshot triggers in
        ``stream_text``, so a tool frame and a user frame reach the model by
        one route rather than two. A realtime session has no such route at
        all -- its ``function_call_output`` item carries a string.

        When the pixels cannot go, they are dropped here so nothing
        downstream has to re-check, and the drop is stated back to the model
        in ``_image_warnings``. Dropping them silently would be worse than
        either: she would answer as though she had looked.
        """
        session = invoking_session if invoking_session is not None else getattr(self, "session", None)
        if isinstance(session, OmniRealtimeClient):
            reason = "a realtime session can only hand a tool result back as text"
        elif not isinstance(session, OmniOfflineClient):
            reason = f"session type {type(session).__name__} has no image channel"
        elif await (
            session.prepare_for_tool_images(abandon_if=abandon_if)
            if abandon_if is not None else session.prepare_for_tool_images()
        ):
            # The client owns that call: only it knows which endpoint and SDK
            # it is currently speaking, and therefore whether it can reach a
            # vision model without breaking the tool loop that is running.
            return
        else:
            reason = "this session cannot reach a vision model"

        skipped = len(result.images)
        result.images = []
        logger.warning(
            "Tool '%s': %d image(s) not shown to the model (%s)",
            result.name, skipped, reason,
        )
        result.add_image_warnings(
            f"{skipped} tool image(s) were not shown to the model: {reason}"
        )

    # ------------------------------------------------------------------
    # Built-in pseudo tool: recall_memory
    # ------------------------------------------------------------------
    # Mechanism-level placeholder: first allow both offline and realtime paths to register, send
    # description / parameters on the wire, receive a model tool call, and return a result.
    # The handler currently always returns "No relevant memories found"; when real memory retrieval is wired up, only
    # replace ``_handle_recall_memory_call`` without changing registration / synchronization.

    def _register_builtin_tools(self) -> None:
        """Re-register the built-in tools, with description / parameter docs in the current
        ``user_language``. Calls ``tool_registry.register(replace=True)`` directly
        rather than the public ``register_tool``, to avoid firing unnecessary
        ``_sync_tools_to_active_session`` on hot paths like __init__ /
        start_session — this method's callers decide whether to sync.

        Kill-switch: set ``NEKO_DISABLE_BUILTIN_TOOLS=1`` to make this method
        return early without writing any builtin into the registry. Intended for
        A/B debugging of "suspected tool-schema-induced voice stream stutter /
        StepFun-proxy compatibility issues" — flip the switch → restart → the same
        frontend code runs in a "no builtin tools at all" state, comparing which
        baseline (with vs. without) misbehaves. Effective when the value is
        ``1`` / ``true`` / ``yes``.
        """
        if os.environ.get("NEKO_DISABLE_BUILTIN_TOOLS", "").strip().lower() in ("1", "true", "yes"):
            logger.info(
                "[builtin tools] NEKO_DISABLE_BUILTIN_TOOLS set — skipping recall_memory registration"
            )
            return
        _lang = _normalize_memory_prompt_lang(self.user_language)
        recall_tool = ToolDefinition(
            name="recall_memory",
            description=_loc(RECALL_MEMORY_TOOL_DESCRIPTION, _lang),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": _loc(RECALL_MEMORY_TOOL_QUERY_DESCRIPTION, _lang),
                    },
                    "time": {
                        "type": "string",
                        "description": _loc(RECALL_MEMORY_TOOL_TIME_DESCRIPTION, _lang),
                    },
                },
                # At least one of query / time is required: time alone performs time-based recall (independent of
                # content); query alone performs semantic retrieval. If both are empty, the handler returns early with
                # "No relevant memories found." Keep required empty and let the handler validate.
                "required": [],
            },
            handler=self._handle_recall_memory_call,
            metadata={"source": "builtin"},
        )
        self.tool_registry.register(recall_tool, replace=True)
        self._register_public_knowledge_tool()
        self._register_self_settings_tool()
        self._register_toolkit_tool()
        self._register_task_tools()

    # ------------------------------------------------------------------
    # Built-in tool: self_settings (main_logic/self_settings/)
    # ------------------------------------------------------------------
    # Always offered regardless of whether NekoPower is switched on, so default
    # installations can view, adjust, and undo her own settings through dialogue.

    def _register_self_settings_tool(self) -> bool:
        """Register the built-in 2-param ``self_settings`` tool in the current session language.

        Returns whether the registry changed.
        """
        if os.environ.get("NEKO_DISABLE_BUILTIN_TOOLS", "").strip().lower() in ("1", "true", "yes"):
            return False
        try:
            from main_logic.self_settings import service as self_settings_service
        except ImportError:
            return False
        tool_name = str(getattr(self_settings_service, "TOOL_NAME", "self_settings") or "self_settings")
        current = self.tool_registry.get(tool_name)
        if current is not None and (current.metadata or {}).get("source") != "builtin":
            return False
        _lang = _normalize_memory_prompt_lang(self.user_language)
        definition = self_settings_service.build_tool_definition(_lang)
        metadata = dict(definition.metadata or {})
        metadata.setdefault("source", "builtin")
        bound = ToolDefinition(
            name=definition.name,
            description=definition.description,
            parameters=definition.parameters,
            handler=self._handle_self_settings_call,
            metadata=metadata,
        )
        if (
            current is not None
            and current.description == bound.description
            and current.parameters == bound.parameters
        ):
            return False
        self.tool_registry.register(bound, replace=True)
        return True

    async def _handle_self_settings_call(self, arguments: dict) -> object:
        """Execute ``self_settings`` in-process and mark ``_turn_acted_through_tools`` on authoritative outcomes.

        Card emission over ``self.websocket`` and ``CARD_SECONDS`` expiry withdrawal
        are owned by ``main_logic.self_settings.service.execute_tool_call``.
        Read-only queries (``list``/``get``) and error outcomes (``invalid``/``unavailable``/``failed``)
        do not set ``_turn_acted_through_tools`` so the turn-check sidecar still audits them.
        """
        try:
            from main_logic.self_settings import service as self_settings_service
        except ImportError:
            return {"output": "self_settings service is unavailable", "is_error": True}

        _lang = _normalize_memory_prompt_lang(self.user_language)
        args_dict = arguments if isinstance(arguments, dict) else {}
        # Fail closed on user-utterance provenance: unlike ``dispatch_task``,
        # ``self_settings`` uses ``raw_user_text`` to authorize direct auto-apply
        # for LOW-risk settings without a confirmation card. Realtime voice
        # ``ToolCall`` invocations intentionally carry ``reply_owner=None``
        # because ASR transcripts arrive asynchronously and ``_latest_user_utterance``
        # may still hold the previous turn's text; passing "" ensures voice-mode
        # LOW changes always fall back to an explicit confirmation card.
        owner = _reply_observation_owner.get()
        current_turn = str(getattr(self, "current_speech_id", "") or "")
        owner_speech_id = str(getattr(owner, "speech_id", "") or "") if owner is not None else ""
        fallback_turn_id = _tool_call_fallback_turn_id.get() or current_turn
        origin_turn_id = owner_speech_id or fallback_turn_id
        user_text = (
            getattr(self, "_latest_user_utterance", "")
            if owner is not None and owner_speech_id and owner_speech_id == current_turn
            else ""
        )

        def _is_turn_stale() -> bool:
            if not origin_turn_id:
                return False
            return str(getattr(self, "current_speech_id", "") or "") != origin_turn_id

        raw_result = await self_settings_service.execute_tool_call(
            lanlan_name=self.lanlan_name,
            lang=_lang,
            arguments=args_dict,
            raw_user_text=user_text or "",
            via="tool",
            websocket=getattr(self, "websocket", None),
            session_manager={self.lanlan_name: self},
            abort_if_stale=_is_turn_stale,
            return_result=True,
        )
        action_name = str(args_dict.get("action") or "").strip().lower()
        if isinstance(raw_result, dict):
            text = str(raw_result.get("text") or "")
            status = str(raw_result.get("status") or "").strip().lower()
            acted = bool(raw_result.get("acted"))
            definitive = acted or (
                action_name in ("set", "undo")
                and status in (
                    "applied",
                    "card_sent",
                    "rolled_back",
                    "unchanged",
                    "denied",
                    "guided",
                    "blocked",
                )
            )
        elif isinstance(raw_result, tuple) and len(raw_result) == 2:
            text, acted = raw_result
            definitive = bool(acted)
        else:
            text, definitive = raw_result, False
        if definitive and not _is_turn_stale():
            self._turn_acted_through_tools = True
        return text

    # ------------------------------------------------------------------
    # Built-in tool: toolkit (main_logic/toolkit/)
    # ------------------------------------------------------------------
    # One resident tool for what she can do herself (music for now). Offered
    # whether or not NekoPower is on; only a turn the user started may use
    # it, and proactive generation carries no tools at all.

    def _register_toolkit_tool(self) -> bool:
        """Register the built-in ``toolkit`` tool in the current session language.

        Returns whether the registry changed.
        """
        if os.environ.get("NEKO_DISABLE_BUILTIN_TOOLS", "").strip().lower() in ("1", "true", "yes"):
            return False
        from main_logic.toolkit import registry as toolkit_registry

        current = self.tool_registry.get(TOOLKIT_TOOL_NAME)
        if current is not None and (current.metadata or {}).get("source") != "builtin":
            return False
        realtime_def = ToolDefinition(
            name=TOOLKIT_TOOL_NAME,
            description=toolkit_registry.build_description(
                self.user_language, self, include_offline_only=False,
            ),
            parameters=toolkit_registry.build_parameters(
                self.user_language, self, include_offline_only=False,
            ),
            handler=self._handle_toolkit_call,
            metadata={"source": "builtin"},
        )
        bound = ToolDefinition(
            name=TOOLKIT_TOOL_NAME,
            description=toolkit_registry.build_description(
                self.user_language, self, include_offline_only=True,
            ),
            parameters=toolkit_registry.build_parameters(
                self.user_language, self, include_offline_only=True,
            ),
            handler=self._handle_toolkit_call,
            metadata={"source": "builtin", "realtime_definition": realtime_def},
        )
        current_rt = (current.metadata or {}).get("realtime_definition") if current is not None else None
        if (
            current is not None
            and current.description == bound.description
            and current.parameters == bound.parameters
            and isinstance(current_rt, ToolDefinition)
            and current_rt.description == realtime_def.description
            and current_rt.parameters == realtime_def.parameters
        ):
            return False
        self.tool_registry.register(bound, replace=True)
        return True

    def _toolkit_call_turn_id(self) -> str:
        """The host turn a running toolkit call belongs to ("" when unknown)."""
        owner = _reply_observation_owner.get()
        owner_speech_id = str(getattr(owner, "speech_id", "") or "") if owner is not None else ""
        if owner_speech_id:
            return owner_speech_id
        return _tool_call_fallback_turn_id.get() or ""

    def _toolkit_is_builtin(self) -> bool:
        definition = self.tool_registry.get(TOOLKIT_TOOL_NAME)
        return bool(definition is not None and (definition.metadata or {}).get("source") == "builtin")

    def _remember_bounded(self, attr: str, key: str, value) -> None:
        table = getattr(self, attr, None)
        if not isinstance(table, dict):
            table = {}
            setattr(self, attr, table)
        table.pop(key, None)
        table[key] = value
        # A few recent realtime turns are enough: a continuation follows its call within seconds.
        while len(table) > 32:
            table.pop(next(iter(table)))

    def _link_tool_continuation(self, previous_turn_id, new_turn_id) -> None:
        """Record that ``new_turn_id`` continues ``previous_turn_id`` after a tool call.

        A realtime provider without server VAD rotates the speech id at every
        response.done (``rotate_speech_id_for_response_done``), including the
        one of a response that called a tool and is answered by a follow-up
        response. Called under ``self.lock``; must not await.
        """
        previous = str(previous_turn_id or "")
        call_owners = getattr(self, "_tool_call_turn_ids", None) or {}
        if previous and previous in call_owners:
            self._remember_bounded("_tool_continued_from", str(new_turn_id or ""), previous)
            # The continuation answers the same user turn (as _carry_reply_turn).
            carry_user_turn_serial(
                self, previous, new_turn_id, pin_unknown=call_owners.get(previous) == "user",
            )

    def _toolkit_turn_lineage(self, turn_id: str) -> list[str]:
        """``turn_id`` and the turns it continues after tool calls, newest first."""
        lineage: list[str] = []
        links = getattr(self, "_tool_continued_from", None) or {}
        current = str(turn_id or "")
        while current and current not in lineage and len(lineage) <= 32:
            lineage.append(current)
            current = links.get(current, "")
        return lineage

    def _toolkit_call_is_user_turn(self, origin_turn_id: str, *, owner: str = "") -> bool:
        """Whether a call of turn ``origin_turn_id`` may use the toolkit.

        The user's turns may; a turn she started may only while a builtin
        post-turn follow-up grants it (main_logic.toolkit.turn_check).
        ``owner`` is the ownership decided when the call arrived ("user" /
        "her"); when given it stands, as an inject window opened or closed
        while the call waited does not change whose call it is.
        """
        if not origin_turn_id:
            return False
        if (owner or self._toolkit_turn_owner(origin_turn_id)) == "user":
            return True
        session = getattr(self, "session", None)
        realtime_inject = isinstance(session, OmniRealtimeClient) and (
            getattr(session, "_proactive_inject_awaiting_outcome", False)
            or str(getattr(session, "_proactive_inject_turn_id", "") or "") in self._toolkit_turn_lineage(origin_turn_id)
        )
        return self._toolkit_followup_granted(
            self._toolkit_turn_lineage(origin_turn_id), realtime_inject=bool(realtime_inject),
        )

    def _toolkit_turn_owner(self, origin_turn_id: str) -> str:
        """Who a call of turn ``origin_turn_id`` comes from: "user" or "her".

        Turns she starts herself rotate to an id recorded in
        ``_assistant_turn_speech_id``. A realtime proactive inject refuses
        calls while it awaits its outcome; with server VAD it keeps the id it
        speaks under (``_proactive_inject_turn_id``) for its whole reply, as
        only the user's words rotate it. A continuation after a tool call
        belongs to whoever made the call it continues (``_tool_call_turn_ids``),
        so a user's continuation under an id an inject once spoke under is
        the user's, and the inject's is hers even if its reply ran under
        another id than the one read when it was queued.
        """
        if not origin_turn_id:
            return "her"
        session = getattr(self, "session", None)
        realtime = isinstance(session, OmniRealtimeClient)
        if realtime and getattr(session, "_proactive_inject_awaiting_outcome", False):
            # An inject awaiting its outcome speaks now, even under an id a
            # user's call is being continued under (a nudge without server
            # VAD does not rotate it): checked before any inherited owner.
            return "her"
        links = getattr(self, "_tool_continued_from", None) or {}
        parent = links.get(origin_turn_id)
        if parent:
            owner = (getattr(self, "_tool_call_turn_ids", None) or {}).get(parent)
            if owner in ("user", "her"):
                return owner
        if origin_turn_id == str(getattr(self, "_assistant_turn_speech_id", "") or ""):
            return "her"
        if realtime:
            vad = getattr(session, "_has_server_vad", True)
            if vad and origin_turn_id == str(getattr(session, "_proactive_inject_turn_id", "") or ""):
                # Without server VAD the inject speaks under the id kept for
                # the user's next words, so past the outcome window that id
                # may be the user's turn.
                return "her"
        return "user"

    def _toolkit_followup_granted(self, lineage: list[str], *, realtime_inject: bool = False) -> bool:
        """Whether this turn she started delivers a builtin post-turn follow-up (main_logic.toolkit.turn_check)."""
        from main_logic.toolkit.turn_check import grant_allows

        return grant_allows(self, lineage, realtime_inject=realtime_inject)

    def _toolkit_call_is_stale(self, origin_turn_id: str) -> bool:
        """Whether the turn moved on since a call of ``origin_turn_id`` started.

        A rotation that only continues the same turn after a tool call (see
        ``_link_tool_continuation``) does not count.
        """
        current = str(getattr(self, "current_speech_id", "") or "")
        return origin_turn_id not in self._toolkit_turn_lineage(current)

    def _toolkit_result_expires(self, call, *, include_offline_only: bool | None = None) -> bool:
        from main_logic.toolkit import registry as toolkit_registry

        if include_offline_only is None:
            include_offline_only = not isinstance(getattr(self, "session", None), OmniRealtimeClient)
        _component, action, _params = toolkit_registry.resolve_call(
            toolkit_registry.clean_arguments(call.arguments),
            self,
            include_offline_only=include_offline_only,
        )
        return bool(action is not None and action.expires_with_reply)

    async def _run_toolkit_action(self, action, params, origin_turn_id, is_stale, record, choice):
        """Check that the call may run, run it, and mark its turn. None when refused."""
        from main_logic.toolkit import registry as toolkit_registry

        allowed = self._toolkit_call_is_user_turn(origin_turn_id, owner=_toolkit_call_arrival_owner.get())
        if not allowed or is_stale():
            logger.info("[%s] toolkit %s refused: not the user's current turn", self.lanlan_name, choice)
            # A call from a turn she started without a grant is no call of
            # the user's turn; one the user's newer words overtook is.
            record(choice, "stale" if allowed else NOT_COUNTED)
            return None
        try:
            outcome = await action.handler(self, params, is_stale)
        except Exception as e:
            logger.warning("[%s] toolkit %s failed: %s", self.lanlan_name, choice, type(e).__name__)
            if choice.startswith("screen."):
                from main_logic.screen_inspection import failure

                failed = failure(self, "capture_failed")
                outcome = toolkit_registry.ActionOutcome(
                    status="capture_failed",
                    output=failed["output"],
                    is_error=True,
                )
            else:
                outcome = toolkit_registry.ActionOutcome("unavailable")
        # Read by the builtin post-turn check of the call's own turn.
        record(choice, outcome.status)
        if not is_stale() and action.acts and outcome.definitive:
            self._turn_acted_through_tools = True
            from main_logic.toolkit.turn_check import consume_grant

            consume_grant(self)
        return outcome

    async def _handle_toolkit_call(self, arguments: dict) -> object:
        """Run one ``toolkit`` call and mark the turn acted on a definitive action.

        A call counts only for the turn the user started: its turn (the reply
        owner's speech id, or the id current when a realtime call arrived)
        must be the user's latest turn and still current. A call from an
        older turn, a proactive or avatar turn, or one overtaken while it ran
        does nothing; a turn she starts may use it only while a builtin
        post-turn follow-up grants it. Lookups and non-definitive outcomes never mark the turn,
        so the post-turn check still audits what she said.
        """
        from config.prompts.prompts_toolkit import toolkit_result_note
        from main_logic.toolkit import registry as toolkit_registry

        language = self.user_language
        # The entry this call put in its turn's record on arrival; filled in
        # on every way out, so a refused or invalid call still counts as called.
        entry = _toolkit_call_outcome_entry.get()

        args = toolkit_registry.clean_arguments(arguments)
        ctx_offline_only = _toolkit_include_offline_only.get()
        include_offline_only = (
            ctx_offline_only
            if ctx_offline_only is not None
            else not isinstance(getattr(self, "session", None), OmniRealtimeClient)
        )
        component, action, params = toolkit_registry.resolve_call(
            args, self, include_offline_only=include_offline_only,
        )
        origin_turn_id = self._toolkit_call_turn_id()

        def _is_stale() -> bool:
            return self._toolkit_call_is_stale(origin_turn_id)

        counts_component = component is None or component.counts_for_turn_check

        def _record(choice: str, status: str) -> None:
            if not counts_component:
                if entry is not None:
                    entry[:] = [choice, NOT_COUNTED]
                return
            if entry is not None:
                entry[:] = [choice, status]
            elif not _is_stale():
                outcomes = getattr(self, "_turn_toolkit_outcomes", None)
                if isinstance(outcomes, list):
                    outcomes.append(ToolkitCall(choice, status, user_turn_serial_of(self, origin_turn_id)))

        owner = _toolkit_call_arrival_owner.get()
        if action is None:
            # Malformed, but a call of the user's turn only if its turn could
            # use the toolkit at all (as a refused call, _run_toolkit_action).
            counts = self._toolkit_call_is_user_turn(origin_turn_id, owner=owner)
            _record(TOOLKIT_TOOL_NAME, "invalid_request" if counts else NOT_COUNTED)
            if component is not None and component.name == "screen":
                from main_logic.screen_inspection import failure

                return failure(self, "invalid_request")
            return {
                "status": "invalid_request",
                "note": toolkit_result_note(
                    "invalid_request", language,
                    actions=toolkit_registry.valid_combinations(
                        self, include_offline_only=include_offline_only,
                    ),
                ),
            }
        choice = f"{component.name}.{action.name}"
        if (owner or self._toolkit_turn_owner(origin_turn_id)) == "user":
            outcome = await self._run_toolkit_action(action, params, origin_turn_id, _is_stale, _record, choice)
        else:
            # A turn she started runs on a follow-up's one-use grant: the
            # check, the action and using up the grant go one call at a
            # time, or two calls of one reply could both pass the check.
            lock = getattr(self, "_toolkit_grant_lock", None)
            if lock is None:
                lock = asyncio.Lock()
                self._toolkit_grant_lock = lock
            async with lock:
                outcome = await self._run_toolkit_action(action, params, origin_turn_id, _is_stale, _record, choice)
        if outcome is None:
            if component.name == "screen":
                from main_logic.screen_inspection import failure

                return failure(self, "superseded" if _is_stale() else "not_user_turn")
            return {"status": "not_user_turn", "note": toolkit_result_note("not_user_turn", language)}
        logger.info(
            "[%s] toolkit %s.%s -> %s",
            self.lanlan_name, component.name, action.name, outcome.status,
        )
        if outcome.images or outcome.is_error:
            return {
                "output": outcome.output if outcome.output is not None else {"status": outcome.status},
                "images": outcome.images,
                "is_error": outcome.is_error,
            }
        if outcome.output is not None:
            return outcome.output
        output = {"status": outcome.status}
        note = toolkit_result_note(outcome.status, language, **outcome.values)
        if note:
            output["note"] = note
        return output

    # ------------------------------------------------------------------
    # Built-in tools: dispatch_task / query_tasks
    # ------------------------------------------------------------------
    # Her two task tools. They exist only while NekoPower is switched on for
    # this session (``_is_agent_enabled``), so a session without it does not
    # carry their definitions. Both take one sentence and no identifier: the
    # task brain in the agent process keeps the record and works out which
    # task a sentence is about. Proactive generation builds its own request
    # without any tool, so these never ride on it.

    def _register_task_tools(self) -> bool:
        """Register or remove the two task tools to match the switches. Returns whether anything changed."""
        enabled = False
        try:
            enabled = bool(self._is_agent_enabled())
        except Exception:
            enabled = False
        if os.environ.get("NEKO_DISABLE_BUILTIN_TOOLS", "").strip().lower() in ("1", "true", "yes"):
            # The kill-switch of ``_register_builtin_tools`` holds on this
            # path too (a switch update calls this directly).
            enabled = False
        changed = self._register_enable_nekopower_tool()
        if not enabled:
            for name in (DISPATCH_TOOL_NAME, QUERY_TOOL_NAME):
                current = self.tool_registry.get(name)
                if current is not None and current.metadata.get("source") == "builtin":
                    self.tool_registry.unregister(name)
                    changed = True
            return changed
        _lang = _normalize_memory_prompt_lang(self.user_language)
        definitions = (
            ToolDefinition(
                name=DISPATCH_TOOL_NAME,
                description=_loc(DISPATCH_TOOL_DESCRIPTION, _lang),
                parameters={
                    "type": "object",
                    "properties": {
                        "task": {"type": "string", "description": _loc(DISPATCH_TOOL_TASK_DESCRIPTION, _lang)},
                    },
                    "required": ["task"],
                },
                handler=self._handle_dispatch_task_call,
                metadata={"source": "builtin"},
            ),
            ToolDefinition(
                name=QUERY_TOOL_NAME,
                description=_loc(QUERY_TOOL_DESCRIPTION, _lang),
                parameters={
                    "type": "object",
                    "properties": {
                        "question": {"type": "string", "description": _loc(QUERY_TOOL_QUESTION_DESCRIPTION, _lang)},
                        "id": {"type": "string", "description": _loc(QUERY_TOOL_ID_DESCRIPTION, _lang)},
                    },
                },
                handler=self._handle_query_tasks_call,
                metadata={"source": "builtin"},
            ),
        )
        for definition in definitions:
            current = self.tool_registry.get(definition.name)
            if current is not None and current.metadata.get("source") != "builtin":
                # A tool of another source holds the name; it is left alone.
                continue
            if (
                current is not None
                and current.description == definition.description
                and current.parameters == definition.parameters
            ):
                # Registered already, in this language: nothing to do. Every
                # status push calls this, so it must not register (and log) again.
                continue
            changed = True
            self.tool_registry.register(definition, replace=True)
        return changed

    # ------------------------------------------------------------------
    # Built-in tool: enable_nekopower (main_logic/nekopower_enable.py)
    # ------------------------------------------------------------------
    # Offered while the NekoPower master switch is off: she asks the user, in a
    # NekoPower question card, to let her switch it on. The tool answers at
    # once; the user's answer reaches her later as a report. On "yes" the main
    # server switches NekoPower on as the panel switch does and the session is
    # renewed, so the new one opens with the NekoPower prompt and the task tools
    # (owner, 2026-11-27).

    def _nekopower_master_on(self) -> bool:
        return bool((getattr(self, "agent_flags", None) or {}).get("agent_enabled", False))

    def _enable_nekopower_lang(self) -> str:
        return _normalize_memory_prompt_lang(self.user_language)

    def _register_enable_nekopower_tool(self) -> bool:
        """Offer ``enable_nekopower`` while the master switch is off, take it back once it is on.

        Returns whether anything changed.
        """
        offered = not self._nekopower_master_on()
        if os.environ.get("NEKO_DISABLE_BUILTIN_TOOLS", "").strip().lower() in ("1", "true", "yes"):
            offered = False
        current = self.tool_registry.get(ENABLE_NEKOPOWER_TOOL_NAME)
        if current is not None and current.metadata.get("source") != "builtin":
            # A tool of another source holds the name; it is left alone.
            return False
        if not offered:
            # Switched on otherwise (the panel) while a card waits: the card goes too.
            withdrawn = nekopower_enable.withdraw(getattr(self, "lanlan_name", "")) if self._nekopower_master_on() else None
            if withdrawn:
                self._fire_task(self._close_enable_nekopower_card(withdrawn))
            if current is None:
                return False
            self.tool_registry.unregister(ENABLE_NEKOPOWER_TOOL_NAME)
            return True
        definition = ToolDefinition(
            name=ENABLE_NEKOPOWER_TOOL_NAME,
            description=_loc(ENABLE_NEKOPOWER_TOOL_DESCRIPTION, self._enable_nekopower_lang()),
            parameters={"type": "object", "properties": {}},
            handler=self._handle_enable_nekopower_call,
            metadata={"source": "builtin"},
        )
        if current is not None and current.description == definition.description:
            return False
        self.tool_registry.register(definition, replace=True)
        return True

    async def _handle_enable_nekopower_call(self, arguments: dict) -> object:
        lang = self._enable_nekopower_lang()
        if self._nekopower_master_on():
            return _loc(ENABLE_ALREADY_ON, lang)
        if is_remote_backend_deployment():
            # The main server turns agent commands down here (501): the card could not be answered.
            return {"output": _loc(ENABLE_REMOTE, lang), "is_error": True}
        websocket = getattr(self, "websocket", None)
        if websocket is None:
            return {"output": _loc(ENABLE_UNAVAILABLE, lang), "is_error": True}
        outcome, question_id = nekopower_enable.ask(self.lanlan_name, lang=lang, name=self.lanlan_name)
        if outcome == nekopower_enable.COOLING_DOWN:
            minutes = nekopower_enable.cooldown_minutes_left(self.lanlan_name)
            return {"output": _loc(ENABLE_COOLDOWN, lang).format(minutes=minutes), "is_error": True}
        if outcome == nekopower_enable.WAITING:
            return {"output": _loc(ENABLE_WAITING, lang), "is_error": True}
        sent = False
        try:
            await websocket.send_json(nekopower_enable.card_frame(self.lanlan_name))
            sent = True
        except Exception as e:
            logger.warning("[%s] enable_nekopower: card not sent: %s", self.lanlan_name, type(e).__name__)
            return {"output": _loc(ENABLE_UNAVAILABLE, lang), "is_error": True}
        finally:
            if not sent:
                # Taken down whatever stopped the sending, a cancelled tool call too (the user
                # speaking over her): a card left up with no expiry would block her for good.
                nekopower_enable.withdraw(self.lanlan_name, question_id)
        self._fire_task(self._expire_enable_nekopower_card(question_id))
        return _loc(ENABLE_ASKED, lang)

    async def _close_enable_nekopower_card(self, question_id: str) -> None:
        """Take the card down on the page (every window of it): answered, expired, or no longer needed."""
        websocket = getattr(self, "websocket", None)
        if websocket is None:
            return
        try:
            await websocket.send_json(nekopower_enable.closed_frame(self.lanlan_name, question_id))
        except Exception as e:
            # The page is gone: it reads the cards that wait when it comes back (/api/agent/questions).
            logger.debug("[%s] enable_nekopower: card not taken down on the page: %s", self.lanlan_name, type(e).__name__)

    async def _expire_enable_nekopower_card(self, question_id: str) -> None:
        await asyncio.sleep(nekopower_enable.CARD_SECONDS)
        if nekopower_enable.withdraw(self.lanlan_name, question_id) is None:
            return
        await self._close_enable_nekopower_card(question_id)
        self._report_enable_nekopower(_loc(ENABLE_REPORT_EXPIRED, self._enable_nekopower_lang()))

    def _report_enable_nekopower(self, text: str, note: str = "") -> None:
        """Hand her a report; what the user typed beside a click (``note``) goes with it."""
        lang = self._enable_nekopower_lang()
        if (note or "").strip():
            text = text + _loc(ENABLE_REPORT_NOTE, lang).format(text=note.strip())
        self.submit_proactive_callback(nekopower_enable.report(self.lanlan_name, text, lang=lang))

    def _renew_for_nekopower_on(self) -> "asyncio.Task":
        """The one renewal for NekoPower coming on: the panel switch and the card share it.

        ``update_agent_flags`` starts it as the master switch comes on mid-session and
        counts each time it comes on; ``after_nekopower_enabled`` waits for the renewal of
        the same coming on (under way or done) instead of renewing again.
        """
        count = getattr(self, "_nekopower_on_count", 0)
        held = getattr(self, "_nekopower_renewal", None)
        if held is not None and held[0] == count:
            return held[1]
        task = self._fire_task(self._renew_once_dropped())
        self._nekopower_renewal = (count, task)
        return task

    async def _renew_once_dropped(self) -> bool:
        """Renew, once an earlier renewal's dropping is over: its cleanup must not take this one's preparation."""
        dropping = getattr(self, "_nekopower_dropping", None)
        if dropping is not None and not dropping.done():
            await asyncio.wait({dropping}, timeout=nekopower_enable.RENEWAL_WAIT_SECONDS)
        return await self.renew_session_now()

    def _drop_nekopower_renewal(self) -> None:
        """NekoPower went off again (a command taken back, the panel): a renewal under way for it is dropped.

        The session it prepared goes too, or the end of a turn would swap it in with
        the NekoPower opening while NekoPower is off.
        """
        held = getattr(self, "_nekopower_renewal", None)
        if held is None:
            return
        self._nekopower_renewal = None
        renewal = held[1]
        if renewal.done():
            # Swapped in already: nothing of it is left to drop. Not swapped in (it gave up
            # waiting): the session it prepared may still be swapped in later, and goes.
            swapped = not renewal.cancelled() and renewal.exception() is None and renewal.result() is True
            if swapped:
                return
        else:
            renewal.cancel()
        self._nekopower_dropping = self._fire_task(self._drop_prepared_session())

    async def _drop_prepared_session(self) -> None:
        # A swap under way is let finish (cut short, it could leave no session at all); a
        # close that hangs is left to finish by itself, and nothing is reset after it, or a
        # late reset could take the preparation of NekoPower coming on again.
        await self._drop_renewal_preparation(closing_within=nekopower_enable.RENEWAL_WAIT_SECONDS)

    async def answer_enable_nekopower_card(self, question_id: str, *, choice: str = "", text: str = "") -> str:
        """The user answered the card.

        On "yes" the caller switches NekoPower on, then calls ``after_nekopower_enabled``.
        """
        outcome = nekopower_enable.answer(self.lanlan_name, question_id, choice=choice, text=text)
        if outcome == nekopower_enable.STALE:
            return outcome
        await self._close_enable_nekopower_card(question_id)
        lang = self._enable_nekopower_lang()
        if outcome == nekopower_enable.DECLINED:
            # The second "no" in a row: she is told she may not ask again for a while.
            cooled = nekopower_enable.cooling_down(self.lanlan_name)
            self._report_enable_nekopower(
                _loc(ENABLE_REPORT_DECLINED_COOLDOWN if cooled else ENABLE_REPORT_DECLINED, lang), note=text,
            )
        elif outcome == nekopower_enable.WORDS:
            self._report_enable_nekopower(_loc(ENABLE_REPORT_WORDS, lang).format(text=(text or "").strip()))
        return outcome

    async def after_nekopower_enabled(self, failure: str = "", *, note: str = "") -> None:
        """After a "yes": renew the session so it opens with NekoPower on, then tell her (owner, 2026-11-27).

        ``failure`` says why switching it on failed (a key of ``ENABLE_FAILURE_REASONS``);
        empty when it came on. ``note``: what the user typed beside the click.
        """
        lang = self._enable_nekopower_lang()
        if failure:
            reason = _loc(ENABLE_FAILURE_REASONS.get(failure) or ENABLE_FAILURE_REASONS["unknown"], lang)
            self._report_enable_nekopower(_loc(ENABLE_REPORT_FAILED, lang).format(reason=reason), note=note)
            return
        if not self._nekopower_master_on():
            # Switched off again on the panel while the command was on its way: the newer
            # switch stands (_Unconfirmed), and she is not told it is on.
            self._report_enable_nekopower(_loc(ENABLE_REPORT_OFF_AGAIN, lang), note=note)
            return
        renewal = self._renew_for_nekopower_on()
        # Waited for without taking on its fate: a renewal dropped because NekoPower went off
        # again is not this report's cancellation.
        await asyncio.wait({renewal}, timeout=nekopower_enable.RENEWAL_WAIT_SECONDS)
        renewed = False
        if renewal.done() and not renewal.cancelled():
            if renewal.exception() is not None:
                logger.warning(
                    "[%s] enable_nekopower: session not renewed: %s",
                    self.lanlan_name, type(renewal.exception()).__name__,
                )
            else:
                renewed = bool(renewal.result())
        if not self._nekopower_master_on():
            # Switched off while the session was being renewed: as above.
            self._report_enable_nekopower(_loc(ENABLE_REPORT_OFF_AGAIN, lang), note=note)
            return
        if not renewed:
            # The tools reached the live session all the same (update_agent_flags), save on
            # Gemini Live, which takes them at connect: she is told to look before she acts.
            logger.info("[%s] enable_nekopower: reporting without a renewed session", self.lanlan_name)
        self._report_enable_nekopower(
            _loc(ENABLE_REPORT_ACCEPTED if renewed else ENABLE_REPORT_ACCEPTED_NOT_RENEWED, lang), note=note,
        )

    async def _post_to_task_system(self, path: str, body: dict) -> tuple[dict | None, bool]:
        """POST one request of a task tool to the agent process.

        Returns ``(answer, may_have_arrived)``. ``answer`` is None when no
        usable answer came back. ``may_have_arrived`` then tells the two ways
        of failing apart: False when the request was never delivered or was
        turned down before anything was done with it (no connection, a 4xx
        status), True when it went out and the answer did not come back in
        time, could not be read, or was an error of the agent process's own
        (any other status). In the second case the agent process may be
        carrying it out all the same.

        ``TASK_TOOL_TIMEOUT_SECONDS`` is the limit on the whole request. The
        HTTP client applies its timeout to connecting, sending and reading
        each on their own, which could add up to several times that.
        """
        import httpx

        from config import TOOL_SERVER_PORT
        from config.nekopower_settings import TASK_TOOL_TIMEOUT_SECONDS
        from utils.internal_http_client import InternalServiceSigningError, get_internal_http_client

        try:
            client = get_internal_http_client()
            resp = await asyncio.wait_for(
                client.post(
                    f"http://127.0.0.1:{TOOL_SERVER_PORT}{path}",
                    json=body,
                    timeout=TASK_TOOL_TIMEOUT_SECONDS,
                ),
                TASK_TOOL_TIMEOUT_SECONDS,
            )
        except (
            httpx.ConnectError,
            httpx.ConnectTimeout,
            httpx.PoolTimeout,
            InternalServiceSigningError,
        ) as exc:
            logger.warning("[task tools] %s not delivered (%s)", path, type(exc).__name__)
            return None, False
        except Exception as exc:
            # Running out of the overall limit lands here as well: which
            # phase it was in is not known, so neither is whether it arrived.
            logger.warning("[task tools] %s sent, no answer (%s)", path, type(exc).__name__)
            return None, True
        if not resp.is_success:
            logger.warning("[task tools] %s returned status=%s", path, resp.status_code)
            # A 4xx is the agent process turning the request down before it
            # did anything with it. Any other status can come after the task
            # was taken on (an error while its receipt was being written).
            return None, not 400 <= resp.status_code < 500
        try:
            data = resp.json()
        except Exception as exc:
            logger.warning("[task tools] %s answered with something unreadable (%s)", path, type(exc).__name__)
            return None, True
        if not isinstance(data, dict):
            return None, True
        return data, True

    async def _handle_dispatch_task_call(self, arguments: dict) -> str:
        """Handler for ``dispatch_task``: hand her sentence to the task brain and return its receipt.

        The receipt is the conclusion of the task brain's first round (already
        under way / nothing can do this / accepted, or what became of a stop,
        an addition or an answer). It does not wait for the work itself.

        Logging follows ``recall_memory``: INFO carries names and outcome
        only, never what she or the user said.
        """
        _lang = _normalize_memory_prompt_lang(self.user_language)
        args_dict = arguments if isinstance(arguments, dict) else {}
        task = args_dict.get("task")
        task = task.strip() if isinstance(task, str) else ""
        if not task:
            return _loc(TASK_TOOL_EMPTY, _lang)
        owner = _reply_observation_owner.get()
        input_id = getattr(owner, "observation_input_id", None)
        current_turn = str(getattr(self, "current_speech_id", "") or "")
        dispatch_turn = getattr(owner, "speech_id", None) or current_turn
        user_text = getattr(owner, "user_input_text", None)
        if user_text is None:
            user_text = getattr(self, "_latest_user_utterance", "") if dispatch_turn == current_turn else ""
        input_mode = str(getattr(self, "input_mode", "") or "").strip().lower()
        data, may_have_arrived = await self._post_to_task_system(
            "/nekopower/dispatch",
            {
                "text": task,
                "lanlan_name": self.lanlan_name,
                # The user's own words of this turn, as far as they are known
                # by now; plugins get them as ``_ctx.latest_user_request``.
                "user_text": user_text or "",
                **({"source_message_ref": f"conversation_input:{input_id}"} if input_id else {}),
                "conversation_id": dispatch_turn,
                "language": self.user_language,
                **({"input_mode": input_mode} if input_mode in ("audio", "voice") else {}),
            },
        )
        text = str((data or {}).get("text") or "").strip()
        logger.info(
            "[dispatch_task] called by name=%s mode=%s lang=%s → kind=%s",
            self.lanlan_name, self.input_mode, _lang,
            (data or {}).get("kind") or ("uncertain" if may_have_arrived else "unreachable"),
        )
        if text:
            return text
        return _loc(TASK_TOOL_UNCERTAIN if may_have_arrived else TASK_TOOL_UNREACHABLE, _lang)

    async def _handle_query_tasks_call(self, arguments: dict) -> str:
        """Handler for ``query_tasks``: ask the task brain what is under way or whether something can be done."""
        _lang = _normalize_memory_prompt_lang(self.user_language)
        args_dict = arguments if isinstance(arguments, dict) else {}
        question = args_dict.get("question")
        question = question.strip() if isinstance(question, str) else ""
        task_id = args_dict.get("id")
        task_id = task_id.strip() if isinstance(task_id, str) else ""
        payload = {"text": question, "lanlan_name": self.lanlan_name, "language": self.user_language}
        if task_id:
            payload["id"] = task_id
        data, _may_have_arrived = await self._post_to_task_system("/nekopower/query", payload)
        text = str((data or {}).get("text") or "").strip()
        logger.info(
            "[query_tasks] called by name=%s mode=%s lang=%s → %s",
            self.lanlan_name, self.input_mode, _lang, "answered" if text else "unreachable",
        )
        return text or _loc(TASK_TOOL_QUERY_UNREACHABLE, _lang)

    # ------------------------------------------------------------------
    # Built-in tool: query_public_knowledge
    # ------------------------------------------------------------------
    # Public knowledge lives in Memory Server (/internal/knowledge/*); Main only provides the HTTP
    # client. Register this tool only when a usable knowledge package exists, so users who imported none do not need to
    # include its schema in every turn. Availability is cached in main_logic.public_knowledge; when it changes, callback _on_public_knowledge_availability re-registers and syncs it to the session.
    #

    def _register_public_knowledge_tool(self) -> None:
        # This optional tool must not affect recall_memory registration if anything goes wrong.
        try:
            public_knowledge.add_availability_listener(self)
            port = getattr(self, "memory_server_port", None)
            if port is not None:
                public_knowledge.schedule_availability_refresh(port)
            # If a plugin or other source registered a tool with the same name, do not overwrite or delete it.
            current = self.tool_registry.get(public_knowledge.TOOL_NAME)
            ours = current is None or public_knowledge.is_builtin_definition(current)
            if not ours:
                return
            if public_knowledge.tool_available():
                self.tool_registry.register(
                    public_knowledge.build_tool_definition(
                        self.user_language, self._handle_public_knowledge_call,
                    ),
                    replace=True,
                )
            elif current is not None:
                self.tool_registry.unregister(public_knowledge.TOOL_NAME)
        except Exception as e:
            logger.warning(
                "[public-knowledge] builtin tool registration failed: %s",
                type(e).__name__,
            )

    def _yielding_builtin_holders(self) -> dict[str, ToolDefinition | None]:
        """The tools holding the names of the builtins that yield to other sources, before a removal."""
        return {
            name: self.tool_registry.get(name)
            for name in (
                public_knowledge.TOOL_NAME,
                self._self_settings_tool_name(),
                TOOLKIT_TOOL_NAME,
                DISPATCH_TOOL_NAME,
                QUERY_TOOL_NAME,
                ENABLE_NEKOPOWER_TOOL_NAME,
            )
        }

    def _refill_vacated_builtins(self, previous_holders: dict[str, ToolDefinition | None] | None) -> None:
        """Take a builtin's name back from another source's tool just removed.

        Only for builtins that yield to same-name tools of other sources
        (``query_public_knowledge``, ``self_settings``, ``toolkit``, the two task tools and ``enable_nekopower``): when such a tool
        goes away neither the availability flag nor a switch changes, so
        nothing else would restore the builtin. Removing the builtin itself
        (e.g. clearing the "builtin" source) is respected: nothing is put back.
        """
        if os.environ.get("NEKO_DISABLE_BUILTIN_TOOLS", "").strip().lower() in ("1", "true", "yes"):
            return
        previous_holders = previous_holders or {}

        def vacated(name: str) -> bool:
            held = previous_holders.get(name)
            return (
                held is not None
                and (held.metadata or {}).get("source") != "builtin"
                and self.tool_registry.get(name) is None
            )

        if vacated(public_knowledge.TOOL_NAME) and public_knowledge.tool_available():
            self._register_public_knowledge_tool()
        if vacated(self._self_settings_tool_name()):
            self._register_self_settings_tool()
        if vacated(TOOLKIT_TOOL_NAME):
            self._register_toolkit_tool()
        if vacated(DISPATCH_TOOL_NAME) or vacated(QUERY_TOOL_NAME) or vacated(ENABLE_NEKOPOWER_TOOL_NAME):
            # Registers what the switches call for and leaves the rest alone
            # (enable_nekopower is registered on the same path).
            self._register_task_tools()

    def _on_public_knowledge_availability(self) -> None:
        """Availability flipped: re-register and push to live sessions."""
        if os.environ.get("NEKO_DISABLE_BUILTIN_TOOLS", "").strip().lower() in ("1", "true", "yes"):
            return
        self._register_public_knowledge_tool()
        self._fire_task(self._sync_tools_to_active_session())

    async def _handle_public_knowledge_call(self, arguments: dict) -> str:
        return await public_knowledge.query_public_knowledge(
            arguments,
            memory_server_port=self.memory_server_port,
            language=self.user_language,
        )

    async def _handle_recall_memory_call(self, arguments: dict) -> str | dict:
        """Handler for ``recall_memory`` — calls memory_server's
        ``/query_memory/{lanlan_name}`` over HTTP to run hybrid BM25 + cosine
        recall, formats the results as markdown bullets and returns them to the
        model.

        Logging is split into two tiers (privacy):
        - **INFO**: only reports name / mode / session / lang / hit count /
          elapsed ms. *No raw query text / no raw recalled text*.
          INFO persists to ``D:/Documents/N.E.K.O/logs/N.E.K.O_Main_<date>.log``
          and may be bundled and shipped out; raw memory text (containing user
          privacy) must not appear there.
        - **DEBUG**: only here do the raw query / recalled id list / full args
          land. DEBUG is hidden from the console by default and only goes to the
          project-dir _debug_ file, never shipped out.

        Failure fallback: if HTTP dies at any stage → return "no relevant
        memories found" as an empty result, letting the model continue the
        conversation flow. Never raise to the upstream wire, or one failed tool
        call would stall the model's whole turn.
        """
        if not self._is_dialogue_tool_allowed("recall_memory"):
            return {"error": "dialogue_tool_not_allowed", "is_error": True}
        _lang = _normalize_memory_prompt_lang(self.user_language)
        args_dict = arguments if isinstance(arguments, dict) else {}
        query = ""
        raw_query = args_dict.get("query")
        if isinstance(raw_query, str):
            query = raw_query.strip()
        time_arg = ""
        raw_time = args_dict.get("time")
        if isinstance(raw_time, str):
            time_arg = raw_time.strip()
        session_ref = self.session
        session_kind = type(session_ref).__name__ if session_ref is not None else "no-session"

        # Return early on empty input: the model sometimes sends empty args to "check whether the tool is available," avoiding an HTTP call.
        # But input with time (time-based recall does not require query) is not empty.
        if not query and not time_arg:
            logger.info(
                "[recall_memory] called by name=%s mode=%s session=%s lang=%s "
                "→ empty query, no fetch",
                self.lanlan_name, self.input_mode, session_kind, _lang,
            )
            logger.debug("[recall_memory] empty-query args=%s", args_dict)
            return _loc(RECALL_MEMORY_TOOL_NO_RESULT, _lang)

        # POST to memory_server. Always forward query unchanged; do not clear it when time is present
        # — downstream routing: query + time → hybrid_recall(query, time_window=...) performs
        # joint "semantic + temporal" retrieval (rank by query within the window while retaining semantic matches); time alone
        # → pure time-proximity recall; if time parsing fails, query still enables semantic-retrieval fallback.
        post_body = {
            "query": query,
            "language": self.user_language,
            # If the server exceeds this budget, use keyword results only instead of timing out completely and reporting "not found."
            "budget_ms": RECALL_MEMORY_TOOL_BUDGET_MS,
            # An entry that replaced an earlier wording brings that wording
            # and the day it was replaced; the renderer shows it under the
            # entry, inside the entry's own token allowance.
            "with_prior": True,
        }
        if time_arg:
            post_body["time"] = time_arg
            # A small window comes back whole, oldest first: asked "what did
            # I do that evening", the query has no words to rank the day by.
            post_body["list_window"] = True
        result_payload: dict = {}
        recall_request_ok = False  # Set true only when Memory Server actually returns successfully
        try:
            from utils.internal_http_client import get_internal_http_client
            client = get_internal_http_client()
            resp = await client.post(
                f"http://127.0.0.1:{self.memory_server_port}/query_memory/{self.lanlan_name}",
                json=post_body,
                timeout=RECALL_MEMORY_TOOL_TIMEOUT_SECONDS,
            )
            if not resp.is_success:
                # WARNING logs include only status + body length (non-sensitive metadata); the raw body
                # is a string returned across a process boundary and may include echoed query / error details
                # or other contextual content, so log it at DEBUG under the privacy-tier policy established by PR #1384.
                body_text = resp.text or ""
                logger.warning(
                    "[recall_memory] memory_server returned status=%s body_len=%d",
                    resp.status_code, len(body_text),
                )
                logger.debug(
                    "[recall_memory] non-success response body=%r",
                    body_text[:500],
                )
            else:
                result_payload = resp.json()
                recall_request_ok = True
        except Exception as exc:
            logger.warning(
                "[recall_memory] memory_server call failed (%s: %s); "
                "returning empty result",
                type(exc).__name__, exc,
            )

        if not self._is_dialogue_tool_allowed("recall_memory"):
            return {"error": "dialogue_tool_not_allowed", "is_error": True}
        results = result_payload.get("results") if isinstance(result_payload, dict) else None
        results = results if isinstance(results, list) else []
        elapsed_ms = result_payload.get("elapsed_ms", 0) if isinstance(result_payload, dict) else 0

        # INFO records only has_time (boolean), never the original time_arg — time_arg is raw user
        # input, and under the privacy-tier policy documented in this function's docstring (INFO may be packaged and sent externally)
        # The raw text goes only to DEBUG below.
        logger.info(
            "[recall_memory] called by name=%s mode=%s session=%s lang=%s "
            "has_time=%s → hits=%d elapsed=%.0fms",
            self.lanlan_name, self.input_mode, session_kind, _lang,
            bool(time_arg), len(results), elapsed_ms,
        )
        logger.debug(
            "[recall_memory] args=%s query=%r time=%r ids=%s",
            args_dict, query, time_arg,
            [r.get("id") for r in results],
        )

        if not results:
            # Both query and time were provided but there were zero hits: likely the filters were too narrow together
            # (no semantically matching entries inside the time window). Do not simply report "no memories found" and make the model give up;
            # prompt it to broaden the search — retry with only time or only query.
            # Show the broader-search hint only when the request **actually succeeded**: non-2xx / exceptions also become
            # results=[], but that indicates a temporary Memory Server failure; do not mislead the model into "retrying with different filters"
            # and wasting the tool-iteration budget that was just tightened.
            if recall_request_ok and query and time_arg:
                return _loc(RECALL_MEMORY_TOOL_NO_RESULT_LOOSEN, _lang).format(query=query)
            return _loc(RECALL_MEMORY_TOOL_NO_RESULT, _lang)

        # Render the entire section in a worker thread: truncate_to_tokens encodes the **pre-truncation**
        # raw text, and this path exists specifically because "upstream may return one extremely long merged
        # reflection." tiktoken has quadratic fallback on chunks it cannot split; running it synchronously on
        # the event loop could also stall voice sessions. Keep rendering itself a synchronous function (matching
        # memory_bridge.render_relevant_memory on the plugin side and directly testable); offload
        # only at this sole async call site.
        fallback_nearest = (
            bool(result_payload.get("fallback_nearest"))
            if isinstance(result_payload, dict)
            else False
        )
        window_listing = (
            bool(result_payload.get("window_listing"))
            if isinstance(result_payload, dict)
            else False
        )
        rendered_text, kept_ids = await asyncio.to_thread(
            self._render_recall_block_with_ids,
            results,
            _lang,
            fallback_nearest=fallback_nearest,
            window_listing=window_listing,
        )
        if not self._is_dialogue_tool_allowed("recall_memory"):
            return {"error": "dialogue_tool_not_allowed", "is_error": True}
        if recall_request_ok and kept_ids:
            sink = _recall_memory_ids_sink.get()
            if sink is not None:
                sink.extend(kept_ids)
            elif (
                session_ref is not None
                and self.session is session_ref
                and hasattr(session_ref, "record_recalled_memory_ids")
            ):
                session_ref.record_recalled_memory_ids(kept_ids)
        return rendered_text

    @staticmethod
    def _render_recall_block_with_ids(
        results: list,
        _lang: str,
        *,
        fallback_nearest: bool = False,
        window_listing: bool = False,
    ) -> tuple[str, list[str]]:
        """Render recall hits through the shared entry point and return the ids
        that survived the token budget (so passive turn context only excludes
        memories the model actually received).

        ``window_listing``: the results are a whole time window, oldest first
        (the memory server checked it fits); it gets its own overview line and
        ``RECALL_RENDER_WINDOW_LIST_MAX_TOKENS``."""
        from config import RECALL_RENDER_TOTAL_MAX_TOKENS, RECALL_RENDER_WINDOW_LIST_MAX_TOKENS
        from memory.recall_render import render_recall_block

        if window_listing:
            header_table = RECALL_MEMORY_WINDOW_LIST_HEADER
            budget = RECALL_RENDER_WINDOW_LIST_MAX_TOKENS
        else:
            header_table = (
                RECALL_MEMORY_TIME_FALLBACK_HEADER
                if fallback_nearest
                else RECALL_MEMORY_TOOL_FOUND_HEADER
            )
            budget = RECALL_RENDER_TOTAL_MAX_TOKENS
        block = render_recall_block(
            results, _lang,
            header_template=_loc(header_table, _lang),
            total_max_tokens=budget,
        )
        if window_listing and block.dropped:
            # The memory server checked the listing fits; should a line still
            # fall out (a relative-date label changing in between), the block
            # must not claim to be the whole window.
            block = render_recall_block(
                results, _lang,
                header_template=_loc(RECALL_MEMORY_TOOL_FOUND_HEADER, _lang),
                total_max_tokens=budget,
            )
        if block.dropped:
            logger.info(
                "[recall_memory] rendered block over %d tok budget; dropped "
                "trailing %d entries", budget, block.dropped,
            )
        rendered_candidates = [
            item for item in (results or [])
            if isinstance(item, dict) and str(item.get("text") or "").strip()
        ]
        kept_ids = [
            str(item.get("id") or "").strip()
            for item in rendered_candidates[:block.kept]
            if str(item.get("id") or "").strip()
        ]
        return block.text, kept_ids

    @classmethod
    def _render_recall_block(
        cls,
        results: list,
        _lang: str,
        *,
        fallback_nearest: bool = False,
        window_listing: bool = False,
    ) -> str:
        """Render recall hits through the shared entry point, with a header.

        Format: ``1. [fact/about user] text  (2026-05-01, 23 days ago)``, under an
        i18n overview line.

        No line building happens here. ``memory.recall_render`` is the one
        place recall results become prompt text — it owns the label table,
        the time anchor and the token budgets, and it owns them once so
        this side and the QQ plugin's ``render_relevant_memory`` cannot
        drift apart (issue #2588; the two used to be hand-written twins).
        This method supplies the locale and the overview line, which the
        entry point charges to the same budget because it lands in the same
        string the model reads.

        Entry count here comes from hybrid_recall's fusion cap rather than
        the plugin's limit=5, so this is the side where the block cap
        actually binds.

        Deliberately synchronous, and called through ``asyncio.to_thread``
        — see the caller.
        """  # noqa: DOCSTRING_CJK
        text, _kept_ids = cls._render_recall_block_with_ids(
            results, _lang, fallback_nearest=fallback_nearest,
            window_listing=window_listing,
        )
        return text

    async def _sync_tools_to_active_session(self, *, raise_on_failure: bool = False) -> None:
        """Sync the registry's current state to all active clients.

        Covers:
        - ``self.session``: the currently active main session
        - ``self.pending_session``: the session prewarming during hot-swap (the
          window where the new neko is built but not yet formally swapped).
          Without syncing it, tools registered via register_tool before
          pending_session takes over would be lost after the hot-swap completes.

        ``apply_tools_to_session`` is only meaningful for ``OmniRealtimeClient``
        instances with a live ws connection; offline clients just rely on
        ``set_tools`` picking up the new snapshot at the next ``stream_text``.

        ⚠️ Serialization: ``_tool_sync_lock`` guarantees that concurrent calls
        push session.update one by one in call order. Otherwise the wire events
        from back-to-back ``register_tool / unregister_tool / clear_tools`` could
        arrive out of order, and the last snapshot might not match the registry's
        final state.
        """
        async with self._tool_sync_lock:
            # Read registry only inside the lock to ensure the snapshot is the actual value while the lock is held
            # (not the stale value from when the item was queued).
            targets = []
            if self.session is not None:
                targets.append(self.session)
            if self.pending_session is not None and self.pending_session is not self.session:
                targets.append(self.pending_session)
            if not targets:
                return
            errors: list[str] = []
            for sess in targets:
                role = "pending" if sess is self.pending_session else "active"
                try:
                    if hasattr(sess, "set_tools"):
                        # Recheck per target: realtime sync above may await.
                        sess.set_tools(self._dialogue_tool_definitions(session_snapshot=True))
                    if hasattr(sess, "set_tool_call_handler"):
                        sess.set_tool_call_handler(
                            self._make_tool_call_handler(sess)
                        )
                    if isinstance(sess, OmniRealtimeClient) and sess.ws is not None:
                        await sess.apply_tools_to_session()
                except Exception as e:
                    err_text = f"{role}: {type(e).__name__}: {e}"
                    logger.warning("⚠️ Tool sync to %s session failed: %s", role, e)
                    errors.append(err_text)
            if errors and raise_on_failure:
                # Give ``*_and_sync`` callers an explicit signal that the change did not take effect on the wire,
                # so HTTP /api/tools does not return a false ok=true success.
                raise RuntimeError("tool sync failed: " + "; ".join(errors))
