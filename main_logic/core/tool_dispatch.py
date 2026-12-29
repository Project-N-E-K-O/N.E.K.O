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
"""Tool dispatch shared by live, pending and retired session callbacks.

The registry is manager-scoped. Dispatch preserves the invoking session and
turn, including while awaiting permission checks, toolkit results and images.
"""

import asyncio

from main_logic.tool_calling import ToolCall, ToolResult

from ._collaborator import SessionCollaborator
from ._shared import logger


def _note_wait_bubble(host, call: ToolCall) -> None:
    """Record who lit the "…" bubble: one call, or nobody once it is shared.

    A background lookup that ends without a reply may only put out a bubble
    it alone is waiting under (``main_logic.live_lookup``).
    """
    shared = (
        getattr(host, "_tool_wait_bubble", False) is True
        or getattr(host, "_focus_thinking_active", False) is True
    )
    host._tool_wait_bubble_call = None if shared else call.call_id
    host._tool_wait_bubble = True


def _toolkit_call_serial(host, session, call: ToolCall, arrival_turn: str, *, user_owned: bool):
    """Attribute the lookup on arrival without changing which tools can run."""
    from main_logic.toolkit.turn_check import tool_input_key, user_turn_serial_is_noted, user_turn_serial_of

    if call.reply_owner is None:
        submitted = call.provider_meta.get("submitted_speech_id")
        if submitted:
            # A newer utterance may already own the host ID or pending transcript.
            # An evicted ID must not be pinned to the latest serial either.
            if submitted != arrival_turn and not user_turn_serial_is_noted(host, submitted):
                return tool_input_key(host, None).provisional_serial
            arrival_turn = submitted
        elif user_owned and session is getattr(host, "session", None):
            from main_logic.omni_realtime_client import TranscriptRotation

            # Native tools can precede both admission and speech-ID rotation.
            pending = TranscriptRotation.pending(session)
            if pending is not None:
                if pending.registration is not None:
                    return pending.registration.serial
                return tool_input_key(host, pending).provisional_serial
    return user_turn_serial_of(host, arrival_turn, pin=user_owned)


class ToolDispatchCoordinator(SessionCollaborator):
    """Tool invocation, result routing and registry synchronization."""

    __slots__ = ()
    _slot = "_tool_dispatch"

    @staticmethod
    def _held_by_builtin(registry, name: str) -> bool:
        """Whether ``name`` is held by the built-in tool (or by nothing yet)."""
        held = registry.get(name) if registry is not None else None
        return held is None or (held.metadata or {}).get("source") == "builtin"

    def _make_tool_call_handler(self, session):
        host = self._host

        async def _handle(call: ToolCall) -> ToolResult:
            if getattr(session, "_is_gemini_duplex", False) is True:
                from main_logic.duplex_tools import dispatch

                return await dispatch(host, session, call)
            return await host._on_tool_call(call, invoking_session=session)

        return _handle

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
        from . import tool_calling as bridge

        host = self._host
        # A registration can have changed before dispatch even starts.
        # Reject stale targets before booking work or lighting a wait bubble.
        # ToolRegistry.execute still rechecks after any intervening awaits.
        matches = getattr(call, "matches_definition", None)
        if matches is not None:
            target = host.tool_registry.get(call.name)
            if target is None or not matches(target):
                call.mark_never_ran()
                return ToolResult(
                    call.call_id, call.name, {"error": "tool_unavailable", "retry": False}, is_error=True,
                )
        # Only the built-in toolkit's ``screen`` component (on offline sessions)
        # gets screen-capture gates and tracking: realtime sessions do not offer
        # ``screen``, and other toolkit components (e.g. ``music``) or a plugin
        # tool registered under the name take the ordinary path.
        current_session = getattr(host, "session", None)
        turn_session = invoking_session if invoking_session is not None else current_session
        include_offline_only = not isinstance(turn_session, bridge.OmniRealtimeClient)
        screen_toolkit_call = host._is_screen_toolkit_call(call) and include_offline_only
        builtin_screen_reader = screen_toolkit_call and bridge.ToolCallingMixin._held_by_builtin(
            host.tool_registry, bridge.TOOLKIT_TOOL_NAME
        )
        if builtin_screen_reader:
            from main_logic.screen_inspection import failure

            if (invoking_session is not None and invoking_session is not current_session) or (
                call.reply_owner is not None
                and call.reply_owner != getattr(current_session, "_active_reply_owner", None)
            ):
                rejected = failure(host, "superseded")
                return bridge.ToolResult(call_id=call.call_id, name=call.name,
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
                rejected = failure(host, "not_user_turn")
                return bridge.ToolResult(call_id=call.call_id, name=call.name,
                                  output=rejected["output"], is_error=True,
                                  screen_evidence=True)
        # A wait bubble may yield to another input or connection. Capture
        # ownership on arrival and expose it only inside the built-in handler.
        enable_call = call.name == bridge.ENABLE_NEKOPOWER_TOOL_NAME
        builtin_enable = enable_call and bridge.ToolCallingMixin._held_by_builtin(host.tool_registry, call.name)
        if builtin_enable:
            enable_binding = bridge.nekopower_enable.capture_call(host, turn_session, call)
        # Capture the current speech_id BEFORE the first await (light_bubble) so
        # unowned calls (reply_owner=None) still detect a turn switch that happens
        # while the wait-bubble send is in flight.
        fallback_turn_id = str(getattr(host, "current_speech_id", "") or "")
        builtin_toolkit = False
        arrival_owner = ""
        arrival_turn = fallback_turn_id
        if call.reply_owner is None and fallback_turn_id:
            # A realtime response that called a tool is continued after its
            # response.done (see _link_tool_continuation); the continuation
            # belongs to whoever made this call.
            arrival_owner = host._toolkit_turn_owner(fallback_turn_id)
            host._remember_bounded("_tool_call_turn_ids", fallback_turn_id, arrival_owner)
        elif call.name == bridge.TOOLKIT_TOOL_NAME:
            # A call with a reply owner keeps the ownership of its turn as it
            # is now, whatever a session swap opens while it waits.
            arrival_turn = str(getattr(call.reply_owner, "speech_id", "") or "") or fallback_turn_id
            arrival_owner = host._toolkit_turn_owner(arrival_turn)
        from main_logic.role_runtime import settings

        use_runtime = settings.enabled()
        invoke_plugin = None
        invoke_query = None
        native_query_guard = None
        action = None
        if use_runtime:
            initial_tool = host.tool_registry.get(call.name)
            builtin = initial_tool is not None and (initial_tool.metadata or {}).get("source") == "builtin"
            if builtin and call.name in (bridge.DISPATCH_TOOL_NAME, host._self_settings_tool_name()):
                from main_logic.role_runtime.execution import capture_tool_action, tool_action

                args = call.arguments if isinstance(call.arguments, dict) else {}
                operation = str(args.get("action") or "").strip().lower()
                dispatch = call.name == bridge.DISPATCH_TOOL_NAME
                if dispatch or operation in ("set", "undo"):
                    capability = call.name if dispatch else f"{call.name}.{operation}"
                    try:
                        action = capture_tool_action(host, call, capability)
                    except Exception:
                        call.mark_never_ran()
                        return ToolResult(call.call_id, call.name, {"error": "tool_unavailable", "retry": False}, is_error=True)
            elif builtin and call.name == bridge.QUERY_TOOL_NAME:
                from main_logic.role_runtime import execution

                if include_offline_only or settings.full_enabled():
                    invoke_query = execution.capture_query(host, turn_session, call, native=not include_offline_only)
                else:
                    # Keep native queries on the original transport by default. The
                    # client already cancels its tools on a new utterance.
                    native_query_guard = execution.guard_native_query(host, turn_session, call)
            else:
                from main_logic.role_runtime.plugin_call import capture

                invoke_plugin = capture(host, turn_session, call, native=not include_offline_only)
        # A captured plugin only acts on admission. Other tools still count
        # at turn close, but keep their own removable mark while the holder
        # may change. A rejected call must not undo another tool's action.
        self_marking_names = (host._self_settings_tool_name(), bridge.TOOLKIT_TOOL_NAME)
        # The enable tool rechecks its holder after the wait in both modes.
        # Its mark must be removable until that check admits this call.
        check_holder = use_runtime or enable_call
        provisional_entry = None
        if invoke_plugin is None and not host._only_looks_up(call.name) and not host._defers_acted_mark(call.name):
            if check_holder or call.name in self_marking_names:
                provisional_entry = object()
                provisional = getattr(host, "_turn_provisional_acts", None)
                if not isinstance(provisional, set):
                    provisional = set()
                    host._turn_provisional_acts = provisional
                provisional.add(provisional_entry)
            else:
                host._turn_acted_through_tools = True
        if check_holder:
            action_turn = getattr(host, "_turn_provisional_acts", None)

            def turn_open():
                current = str(getattr(host, "current_speech_id", "") or "")
                return action_turn is getattr(host, "_turn_provisional_acts", None) and (
                    current == fallback_turn_id or fallback_turn_id in host._toolkit_turn_lineage(current)
                )

        # The built-in toolkit's calls go in their turn's record on arrival,
        # before any await: a realtime turn can close while the call still
        # runs, and the post-turn check must still see that she called it.
        # The handler fills in the outcome (main_logic.toolkit.turn_check).
        toolkit_entry = None
        if call.name == bridge.TOOLKIT_TOOL_NAME and host._toolkit_is_builtin() and not builtin_screen_reader:
            serial = _toolkit_call_serial(
                host, turn_session, call, arrival_turn, user_owned=arrival_owner == "user",
            )
            toolkit_entry = bridge.ToolkitCall(bridge.TOOLKIT_TOOL_NAME, bridge.PENDING, serial)
            outcomes = getattr(host, "_turn_toolkit_outcomes", None)
            if not isinstance(outcomes, list):
                outcomes = []
                host._turn_toolkit_outcomes = outcomes
            outcomes.append(toolkit_entry)
        light_bubble = getattr(host, "_push_focus_thinking", None)
        # A realtime response can finish while a websocket write is pending.
        # Admit the plugin first and let only a still-running call light the UI.
        realtime_plugin = invoke_plugin is not None and not include_offline_only
        if not realtime_plugin and light_bubble is not None and not getattr(host, "_turn_has_spoken", False):
            # She called a tool before saying anything this turn: the chat
            # shows the "…" bubble until her first words arrive
            # (send_character_response clears it) or the turn ends.
            _note_wait_bubble(host, call)
            try:
                await light_bubble(True)
            except asyncio.CancelledError:
                if toolkit_entry is not None and toolkit_entry[1] == bridge.PENDING:
                    # Called, but it never ran: nor did it act.
                    toolkit_entry[1] = bridge.INTERRUPTED
                # Nor did a call some other source would have run.
                provisional = getattr(host, "_turn_provisional_acts", None)
                if provisional_entry is not None and isinstance(provisional, set):
                    provisional.discard(provisional_entry)
                raise
            except Exception:
                logger.debug("[%s] lighting the tool-wait bubble failed", host.lanlan_name, exc_info=True)
        if enable_call and bridge.ToolCallingMixin._held_by_builtin(host.tool_registry, call.name) != builtin_enable:
            # Neither a newly registered plugin nor a new built-in may
            # inherit a pending call from the previous holder.
            if provisional_entry is not None:
                provisional.discard(provisional_entry)
            call.mark_never_ran()
            return ToolResult(call.call_id, call.name, {"error": "tool_unavailable", "retry": False}, is_error=True)
        if use_runtime and invoke_plugin is None:
            # A built-in or missing entry cannot hand off to a plugin that
            # registered while the wait bubble was being sent.
            current_tool = host.tool_registry.get(call.name)
            if current_tool is not initial_tool and current_tool is not None and str(
                (current_tool.metadata or {}).get("source", "")
            ).startswith("plugin:"):
                from main_logic.role_runtime.plugin_call import unavailable

                if provisional_entry is not None:
                    provisional.discard(provisional_entry)
                if toolkit_entry is not None and toolkit_entry[1] == bridge.PENDING:
                    toolkit_entry[1] = bridge.NOT_COUNTED
                return unavailable(call)
            if action is not None and (
                turn_session is not getattr(host, "session", None)
                or current_tool is not initial_tool
                or not action[0].current()
            ):
                if provisional_entry is not None:
                    provisional.discard(provisional_entry)
                call.mark_never_ran()
                return ToolResult(call.call_id, call.name, {"error": "tool_unavailable", "retry": False}, is_error=True)
        if call.reply_owner is not None:
            from main_logic.reply_tail import reply_tail_registry

            tool = host.tool_registry.get(call.name)
            if tool is not None and tool.handler is None and tool.metadata.get("reply_tail") is True:
                call.host_reply = reply_tail_registry.tool_context(
                    host, call.reply_owner, call.call_id, str(tool.metadata.get("source", "")),
                )
        # Lighting the bubble can yield to a replacement session or reply.
        # Recheck immediately before capture, with no intervening await.
        capture_owner = None
        if screen_toolkit_call and bridge.ToolCallingMixin._held_by_builtin(
            host.tool_registry, bridge.TOOLKIT_TOOL_NAME
        ) != builtin_screen_reader:
            # Another registration took ``toolkit`` meanwhile: the screen gates
            # applied (or skipped) above were for the other holder, so this call is void.
            from main_logic.screen_inspection import failure

            provisional = getattr(host, "_turn_provisional_acts", None)
            if provisional_entry is not None and isinstance(provisional, set):
                provisional.discard(provisional_entry)
            if toolkit_entry is not None and toolkit_entry[1] == bridge.PENDING:
                toolkit_entry[1] = bridge.NOT_COUNTED
            rejected = failure(host, "superseded")
            return bridge.ToolResult(call_id=call.call_id, name=call.name,
                              output=rejected["output"], is_error=True,
                              screen_evidence=builtin_screen_reader,
                              not_screen_evidence=not builtin_screen_reader)
        if builtin_screen_reader:
            from main_logic.screen_inspection import _owner, failure

            current_session = getattr(host, "session", None)
            if (invoking_session is not None and invoking_session is not current_session) or (
                call.reply_owner is not None
                and call.reply_owner != getattr(current_session, "_active_reply_owner", None)
            ):
                if toolkit_entry is not None and toolkit_entry[1] == bridge.PENDING:
                    toolkit_entry[1] = bridge.NOT_COUNTED
                rejected = failure(host, "superseded")
                return bridge.ToolResult(call_id=call.call_id, name=call.name,
                                  output=rejected["output"], is_error=True,
                                  screen_evidence=True)
            capture_owner = _owner(host)
            if isinstance(invoking_session, bridge.OmniOfflineClient):
                async def screen_capture_still_valid(owner):
                    from main_logic.screen_inspection import _check_permission, InspectionError

                    def clear_owned_snapshot():
                        state = getattr(host, "_screen_inspection_state", None)
                        if isinstance(state, dict) and state.get("owner") == owner:
                            images = state.get("images")
                            if isinstance(images, dict):
                                images.clear()

                    try:
                        await _check_permission(host, owner)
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
        if invoke_query is not None:
            return await invoke_query()
        if invoke_plugin is not None:
            if not turn_open():
                from main_logic.role_runtime.plugin_call import unavailable

                return unavailable(call)
            bubble_task = None
            pending = True

            async def show_waiting():
                if pending and turn_open() and not getattr(host, "_turn_has_spoken", False):
                    _note_wait_bubble(host, call)
                    await light_bubble(True)

            def mark_plugin_action():
                nonlocal bubble_task
                host._turn_acted_through_tools = True
                if realtime_plugin and light_bubble is not None:
                    bubble = show_waiting()
                    try:
                        bubble_task = host._fire_task(bubble)
                    except Exception:
                        bubble.close()
                        logger.debug("Skipped tool-wait bubble", exc_info=True)

            try:
                result = await invoke_plugin(on_attempt=mark_plugin_action)
            finally:
                pending = False
                if isinstance(bubble_task, asyncio.Future):
                    bubble_task.cancel()
            if screen_toolkit_call:
                result.not_screen_evidence = True
            return result
        if check_holder and provisional_entry is not None and call.name not in self_marking_names:
            provisional.discard(provisional_entry)
            if turn_open():
                host._turn_acted_through_tools = True
        if call.name in (bridge.DISPATCH_TOOL_NAME, host._self_settings_tool_name(), bridge.TOOLKIT_TOOL_NAME):
            # The reply that emitted the call may finish after a new user input.
            # A provider without reply ownership has no attributable input here.
            owner_token = bridge._reply_observation_owner.set(call.reply_owner)
            turn_token = bridge._tool_call_fallback_turn_id.set(fallback_turn_id)
            # A plugin may hold the name "toolkit"; only the built-in one's
            # results expire. Read with no await before execute(), which looks
            # the definition up before its own first await: the one read here
            # is the one that runs.
            builtin_toolkit = call.name == bridge.TOOLKIT_TOOL_NAME and host._toolkit_is_builtin()
            # Still this call's turn, also when a hot swap or truncation
            # recovery carried the reply to a new id (_carry_reply_turn).
            same_turn = fallback_turn_id in host._toolkit_turn_lineage(
                str(getattr(host, "current_speech_id", "") or "")
            )
            if call.name in self_marking_names:
                runs_builtin = host._defers_acted_mark(call.name)
                provisional = getattr(host, "_turn_provisional_acts", None)
                if provisional_entry is not None and isinstance(provisional, set):
                    # Taken back either way: a built-in call marks the turn
                    # itself, another source's call becomes a mark below.
                    provisional.discard(provisional_entry)
                if not runs_builtin and same_turn:
                    # Another source holds the name now (or still): its call
                    # is an action of this turn, never of one started since.
                    host._turn_acted_through_tools = True
            # The handler keeps the ownership decided on arrival: an inject's
            # call that waited out its outcome window above is still hers.
            owner_at_arrival_token = bridge._toolkit_call_arrival_owner.set(arrival_owner)
            entry_token = bridge._toolkit_call_outcome_entry.set(toolkit_entry)
            offline_only_token = bridge._toolkit_include_offline_only.set(include_offline_only)
            action_token = tool_action.set(action) if action is not None else None
            try:
                result = await host.tool_registry.execute(call)
            finally:
                if action_token is not None:
                    tool_action.reset(action_token)
                if toolkit_entry is not None and toolkit_entry[1] == bridge.PENDING:
                    if not builtin_toolkit:
                        # Another source ran the call after all: not a toolkit call of the turn.
                        toolkit_entry[1] = bridge.NOT_COUNTED
                    else:
                        # Cancelled (or failed) before the handler filled it in:
                        # called, but it did not act.
                        toolkit_entry[1] = bridge.INTERRUPTED
                bridge._toolkit_include_offline_only.reset(offline_only_token)
                bridge._toolkit_call_outcome_entry.reset(entry_token)
                bridge._toolkit_call_arrival_owner.reset(owner_at_arrival_token)
                bridge._tool_call_fallback_turn_id.reset(turn_token)
                bridge._reply_observation_owner.reset(owner_token)
        elif call.name == "recall_memory":
            recalled_ids: list[str] = []
            recall_token = bridge._recall_memory_ids_sink.set(recalled_ids)
            try:
                result = await host.tool_registry.execute(call)
            finally:
                bridge._recall_memory_ids_sink.reset(recall_token)
            if recalled_ids:
                result.recalled_memory_ids = tuple(recalled_ids)
        else:
            if native_query_guard is not None and (declined := native_query_guard()) is not None:
                return declined
            enable_token = bridge.nekopower_enable.enable_call.set(enable_binding) if builtin_enable else None
            try:
                result = await host.tool_registry.execute(call)
            finally:
                if enable_token is not None:
                    bridge.nekopower_enable.enable_call.reset(enable_token)
            if native_query_guard is not None:
                if (declined := native_query_guard()) is not None:
                    return declined
                result.delivery_check = native_query_guard
        if call.name == bridge.TOOLKIT_TOOL_NAME and builtin_toolkit and not builtin_screen_reader and host._toolkit_result_expires(call, include_offline_only=include_offline_only):
            result.expires_with_reply = True
        def capture_rejection():
            # Keep the capture's original revocation epoch, even if consent
            # is enabled again.
            if getattr(host, "_proactive_vision_enabled", None) is False:
                return "disabled"
            if capture_owner != _owner(host) or (
                call.reply_owner is not None
                and call.reply_owner != getattr(getattr(host, "session", None), "_active_reply_owner", None)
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
            await host._route_tool_images(
                result, invoking_session=invoking_session,
                abandon_if=(
                    (lambda: capture_rejection() is not None)
                    if capture_owner is not None else None
                ),
            )
        # Preparing the vision route can yield after capture's final check.
        if capture_owner is not None:
            reason = capture_rejection()
            # The handler's own report that consent or the shared source is
            # gone moved the owner itself (earlier evidence is void); it
            # reaches the model as is, with its own guidance.
            # Only that move: a replaced session or reply still wins.
            if reason == "superseded" and result.is_error and isinstance(result.output, dict) and (
                result.output.get("reason") in ("disabled", "scope_changed")
            ) and capture_owner[:-1] == _owner(host)[:-1] and (
                call.reply_owner is None
                or call.reply_owner == getattr(getattr(host, "session", None), "_active_reply_owner", None)
            ):
                reason = None
            if reason:
                rejected = failure(host, reason)
                return bridge.ToolResult(call_id=call.call_id, name=call.name,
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
        from . import tool_calling as bridge

        host = self._host
        session = invoking_session if invoking_session is not None else getattr(host, "session", None)
        if isinstance(session, bridge.OmniRealtimeClient):
            reason = "a realtime session can only hand a tool result back as text"
        elif not isinstance(session, bridge.OmniOfflineClient):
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

    def _toolkit_call_turn_id(self) -> str:
        """The host turn a running toolkit call belongs to ("" when unknown)."""
        from . import tool_calling as bridge

        owner = bridge._reply_observation_owner.get()
        owner_speech_id = str(getattr(owner, "speech_id", "") or "") if owner is not None else ""
        if owner_speech_id:
            return owner_speech_id
        return bridge._tool_call_fallback_turn_id.get() or ""

    def _toolkit_is_builtin(self) -> bool:
        from . import tool_calling as bridge

        host = self._host

        definition = host.tool_registry.get(bridge.TOOLKIT_TOOL_NAME)
        return bool(definition is not None and (definition.metadata or {}).get("source") == "builtin")

    def _toolkit_call_is_user_turn(self, origin_turn_id: str, *, owner: str = "") -> bool:
        """Whether a call of turn ``origin_turn_id`` may use the toolkit.

        The user's turns may; a turn she started may only while a builtin
        post-turn follow-up grants it (main_logic.toolkit.turn_check).
        ``owner`` is the ownership decided when the call arrived ("user" /
        "her"); when given it stands, as an inject window opened or closed
        while the call waited does not change whose call it is.
        """
        from . import tool_calling as bridge

        host = self._host
        if not origin_turn_id:
            return False
        if (owner or host._toolkit_turn_owner(origin_turn_id)) == "user":
            return True
        session = getattr(host, "session", None)
        realtime_inject = isinstance(session, bridge.OmniRealtimeClient) and (
            getattr(session, "_proactive_inject_awaiting_outcome", False)
            or str(getattr(session, "_proactive_inject_turn_id", "") or "") in host._toolkit_turn_lineage(origin_turn_id)
        )
        return host._toolkit_followup_granted(
            host._toolkit_turn_lineage(origin_turn_id), realtime_inject=bool(realtime_inject),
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
        from . import tool_calling as bridge

        host = self._host
        if not origin_turn_id:
            return "her"
        session = getattr(host, "session", None)
        realtime = isinstance(session, bridge.OmniRealtimeClient)
        if realtime and getattr(session, "_proactive_inject_awaiting_outcome", False):
            # An inject awaiting its outcome speaks now, even under an id a
            # user's call is being continued under (a nudge without server
            # VAD does not rotate it): checked before any inherited owner.
            return "her"
        links = getattr(host, "_tool_continued_from", None) or {}
        parent = links.get(origin_turn_id)
        if parent:
            owner = (getattr(host, "_tool_call_turn_ids", None) or {}).get(parent)
            if owner in ("user", "her"):
                return owner
        if origin_turn_id == str(getattr(host, "_assistant_turn_speech_id", "") or ""):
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
        host = self._host
        from main_logic.toolkit.turn_check import grant_allows

        return grant_allows(host, lineage, realtime_inject=realtime_inject)

    def _toolkit_call_is_stale(self, origin_turn_id: str) -> bool:
        """Whether the turn moved on since a call of ``origin_turn_id`` started.

        A rotation that only continues the same turn after a tool call (see
        ``_link_tool_continuation``) does not count.
        """
        host = self._host
        current = str(getattr(host, "current_speech_id", "") or "")
        return origin_turn_id not in host._toolkit_turn_lineage(current)

    def _toolkit_result_expires(self, call, *, include_offline_only: bool | None = None) -> bool:
        from . import tool_calling as bridge

        host = self._host
        from main_logic.toolkit import registry as toolkit_registry

        if include_offline_only is None:
            include_offline_only = not isinstance(getattr(host, "session", None), bridge.OmniRealtimeClient)
        _component, action, _params = toolkit_registry.resolve_call(
            toolkit_registry.clean_arguments(call.arguments),
            host,
            include_offline_only=include_offline_only,
        )
        return bool(action is not None and action.expires_with_reply)

    async def _run_toolkit_action(self, action, params, origin_turn_id, is_stale, record, choice):
        """Check that the call may run, run it, and mark its turn. None when refused."""
        from . import tool_calling as bridge

        host = self._host
        from main_logic.toolkit import registry as toolkit_registry

        allowed = host._toolkit_call_is_user_turn(origin_turn_id, owner=bridge._toolkit_call_arrival_owner.get())
        if not allowed or is_stale():
            logger.info("[%s] toolkit %s refused: not the user's current turn", host.lanlan_name, choice)
            # A call from a turn she started without a grant is no call of
            # the user's turn; one the user's newer words overtook is.
            record(choice, "stale" if allowed else bridge.NOT_COUNTED)
            return None
        try:
            outcome = await action.handler(host, params, is_stale)
        except Exception as e:
            logger.warning("[%s] toolkit %s failed: %s", host.lanlan_name, choice, type(e).__name__)
            if choice.startswith("screen."):
                from main_logic.screen_inspection import failure

                failed = failure(host, "capture_failed")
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
            host._turn_acted_through_tools = True
            from main_logic.toolkit.turn_check import consume_grant

            consume_grant(host)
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
        from . import tool_calling as bridge

        host = self._host
        from config.prompts.prompts_toolkit import toolkit_result_note
        from main_logic.toolkit import registry as toolkit_registry

        language = host.user_language
        # The entry this call put in its turn's record on arrival; filled in
        # on every way out, so a refused or invalid call still counts as called.
        entry = bridge._toolkit_call_outcome_entry.get()

        args = toolkit_registry.clean_arguments(arguments)
        ctx_offline_only = bridge._toolkit_include_offline_only.get()
        include_offline_only = (
            ctx_offline_only
            if ctx_offline_only is not None
            else not isinstance(getattr(host, "session", None), bridge.OmniRealtimeClient)
        )
        component, action, params = toolkit_registry.resolve_call(
            args, host, include_offline_only=include_offline_only,
        )
        origin_turn_id = host._toolkit_call_turn_id()

        def _is_stale() -> bool:
            return host._toolkit_call_is_stale(origin_turn_id)

        counts_component = component is None or component.counts_for_turn_check

        def _record(choice: str, status: str) -> None:
            if not counts_component:
                if entry is not None:
                    entry[:] = [choice, bridge.NOT_COUNTED]
                return
            if entry is not None:
                entry[:] = [choice, status]
            elif not _is_stale():
                outcomes = getattr(host, "_turn_toolkit_outcomes", None)
                if isinstance(outcomes, list):
                    outcomes.append(bridge.ToolkitCall(choice, status, bridge.user_turn_serial_of(host, origin_turn_id)))

        owner = bridge._toolkit_call_arrival_owner.get()
        if action is None:
            # Malformed, but a call of the user's turn only if its turn could
            # use the toolkit at all (as a refused call, _run_toolkit_action).
            counts = host._toolkit_call_is_user_turn(origin_turn_id, owner=owner)
            _record(bridge.TOOLKIT_TOOL_NAME, "invalid_request" if counts else bridge.NOT_COUNTED)
            if component is not None and component.name == "screen":
                from main_logic.screen_inspection import failure

                return failure(host, "invalid_request")
            return {
                "status": "invalid_request",
                "note": toolkit_result_note(
                    "invalid_request", language,
                    actions=toolkit_registry.valid_combinations(
                        host, include_offline_only=include_offline_only,
                    ),
                ),
            }
        choice = f"{component.name}.{action.name}"
        if (owner or host._toolkit_turn_owner(origin_turn_id)) == "user":
            outcome = await host._run_toolkit_action(action, params, origin_turn_id, _is_stale, _record, choice)
        else:
            # A turn she started runs on a follow-up's one-use grant: the
            # check, the action and using up the grant go one call at a
            # time, or two calls of one reply could both pass the check.
            lock = getattr(host, "_toolkit_grant_lock", None)
            if lock is None:
                lock = asyncio.Lock()
                host._toolkit_grant_lock = lock
            async with lock:
                outcome = await host._run_toolkit_action(action, params, origin_turn_id, _is_stale, _record, choice)
        if outcome is None:
            if component.name == "screen":
                from main_logic.screen_inspection import failure

                return failure(host, "superseded" if _is_stale() else "not_user_turn")
            return {"status": "not_user_turn", "note": toolkit_result_note("not_user_turn", language)}
        logger.info(
            "[%s] toolkit %s.%s -> %s",
            host.lanlan_name, component.name, action.name, outcome.status,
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

    async def _sync_tools_to_active_session(self, *, raise_on_failure: bool = False) -> None:
        """Sync the registry's current state to all active clients.

        Covers:
        - ``host.session``: the currently active main session
        - ``host.pending_session``: the session prewarming during hot-swap (the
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
        from . import tool_calling as bridge

        host = self._host
        async with host._tool_sync_lock:
            # Read registry only inside the lock to ensure the snapshot is the actual value while the lock is held
            # (not the stale value from when the item was queued).
            defs = host.tool_registry.all()
            targets = []
            if host.session is not None:
                targets.append(host.session)
            if host.pending_session is not None and host.pending_session is not host.session:
                targets.append(host.pending_session)
            if not targets:
                return
            errors: list[str] = []
            for sess in targets:
                role = "pending" if sess is host.pending_session else "active"
                try:
                    if hasattr(sess, "set_tools"):
                        sess.set_tools(defs)
                    if hasattr(sess, "set_tool_call_handler"):
                        sess.set_tool_call_handler(
                            host._make_tool_call_handler(sess)
                        )
                    if getattr(sess, "_is_openai_live", False) is True:
                        # No remote tool surface. A local removal or built-in
                        # refresh has nothing to publish to this transport.
                        continue
                    if isinstance(sess, bridge.OmniRealtimeClient) and sess.ws is not None:
                        await sess.apply_tools_to_session()
                except Exception as e:
                    err_text = f"{role}: {type(e).__name__}: {e}"
                    logger.warning("⚠️ Tool sync to %s session failed: %s", role, e)
                    errors.append(err_text)
            if errors and raise_on_failure:
                # Give ``*_and_sync`` callers an explicit signal that the change did not take effect on the wire,
                # so HTTP /api/tools does not return a false ok=true success.
                raise RuntimeError("tool sync failed: " + "; ".join(errors))
