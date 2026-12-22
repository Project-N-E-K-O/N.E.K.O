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
and the task tools ``dispatch_task`` / ``query_tasks`` / ``ask_task_agent``), and tool-call
dispatch.

Method-only mixin: every instance attribute is assigned in
``LLMSessionManager.__init__`` (``main_logic.core.manager``).
"""

import asyncio
import os
import time

from main_logic import public_knowledge
from main_logic import nekopower_enable
from main_logic.activity.system_signals import is_remote_backend_deployment
from ._shared import (
    logger,
    _recall_memory_ids_sink,
    _reply_observation_owner,
    _tool_call_fallback_turn_id,
    _toolkit_call_arrival_owner,  # noqa: F401 - late-bound by tool_dispatch
    _toolkit_call_outcome_entry,  # noqa: F401 - late-bound by tool_dispatch
    _toolkit_include_offline_only,  # noqa: F401 - late-bound by tool_dispatch
)
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolOwnerCheck, ToolResult
# Dispatch and reply continuations resolve these hooks through this module.
from main_logic.omni_offline_client import OmniOfflineClient  # noqa: F401
from main_logic.omni_realtime_client import OmniRealtimeClient  # noqa: F401
from main_logic.toolkit.turn_check import (  # noqa: F401
    carry_user_turn_serial,
    INTERRUPTED,
    NOT_COUNTED,
    PENDING,
    ToolkitCall,
    user_turn_serial_of,
)
from config.prompts.prompts_sys import _loc
from config.turn_context_settings import (
    RECALL_MEMORY_TOOL_BUDGET_MS,
    RECALL_MEMORY_TOOL_TIMEOUT_SECONDS,
)
from config.prompts.prompts_task_tools import (
    ASK_TOOL_DESCRIPTION,
    ASK_TOOL_DISPATCH_HELD,
    ASK_TOOL_NAME,
    ASK_TOOL_NO_ANSWER_IN_TIME,
    ASK_TOOL_QUESTION_DESCRIPTION,
    ASK_TOOL_TARGET_DESCRIPTION,
    ASK_TOOL_UNREACHABLE,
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
from .reply_turn import ReplyTurnCoordinator
from .tool_dispatch import ToolDispatchCoordinator


class ToolCallingMixin:
    """Tool-calling surface methods (see module docstring)."""

    @property
    def tool_dispatch_coordinator(self) -> ToolDispatchCoordinator:
        return ToolDispatchCoordinator.for_manager(self)

    @property
    def _tool_continued_from(self) -> dict[str, str]:
        return ReplyTurnCoordinator.for_manager(self).continuations

    @_tool_continued_from.setter
    def _tool_continued_from(self, links: dict[str, str]) -> None:
        ReplyTurnCoordinator.for_manager(self).continuations = links

    @staticmethod
    def _held_by_builtin(registry, name: str) -> bool:
        return ToolDispatchCoordinator._held_by_builtin(registry, name)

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
            "recall_memory", public_knowledge.TOOL_NAME, QUERY_TOOL_NAME, ASK_TOOL_NAME,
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
        return ToolDispatchCoordinator.for_manager(self)._make_tool_call_handler(session)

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
        return await ToolDispatchCoordinator.for_manager(self)._on_tool_call(
            call,
            invoking_session=invoking_session,
        )

    async def _route_tool_images(
        self,
        result: ToolResult,
        *,
        invoking_session=None,
        abandon_if=None,
    ) -> None:
        return await ToolDispatchCoordinator.for_manager(self)._route_tool_images(
            result,
            invoking_session=invoking_session,
            abandon_if=abandon_if,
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
            character_name=self.lanlan_name,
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
        return ToolDispatchCoordinator.for_manager(self)._toolkit_call_turn_id()

    def _toolkit_is_builtin(self) -> bool:
        return ToolDispatchCoordinator.for_manager(self)._toolkit_is_builtin()

    def _remember_bounded(self, attr: str, key: str, value) -> None:
        return ReplyTurnCoordinator.for_manager(self)._remember_bounded(attr, key, value)

    def _link_tool_continuation(self, previous_turn_id, new_turn_id) -> None:
        return ReplyTurnCoordinator.for_manager(self)._link_tool_continuation(
            previous_turn_id, new_turn_id,
        )

    def _toolkit_turn_lineage(self, turn_id: str) -> list[str]:
        return ReplyTurnCoordinator.for_manager(self)._toolkit_turn_lineage(turn_id)

    def _toolkit_call_is_user_turn(self, origin_turn_id: str, *, owner: str = "") -> bool:
        return ToolDispatchCoordinator.for_manager(self)._toolkit_call_is_user_turn(
            origin_turn_id,
            owner=owner,
        )

    def _toolkit_turn_owner(self, origin_turn_id: str) -> str:
        return ToolDispatchCoordinator.for_manager(self)._toolkit_turn_owner(origin_turn_id)

    def _toolkit_followup_granted(self, lineage: list[str], *, realtime_inject: bool = False) -> bool:
        return ToolDispatchCoordinator.for_manager(self)._toolkit_followup_granted(
            lineage,
            realtime_inject=realtime_inject,
        )

    def _toolkit_call_is_stale(self, origin_turn_id: str) -> bool:
        return ToolDispatchCoordinator.for_manager(self)._toolkit_call_is_stale(origin_turn_id)

    def _toolkit_result_expires(self, call, *, include_offline_only: bool | None = None) -> bool:
        return ToolDispatchCoordinator.for_manager(self)._toolkit_result_expires(
            call,
            include_offline_only=include_offline_only,
        )

    async def _run_toolkit_action(self, action, params, origin_turn_id, is_stale, record, choice):
        return await ToolDispatchCoordinator.for_manager(self)._run_toolkit_action(
            action, params, origin_turn_id, is_stale, record, choice,
        )

    async def _handle_toolkit_call(self, arguments: dict) -> object:
        return await ToolDispatchCoordinator.for_manager(self)._handle_toolkit_call(arguments)

    # ------------------------------------------------------------------
    # Built-in tools: dispatch_task / query_tasks / ask_task_agent
    # ------------------------------------------------------------------
    # Her task tools. They exist only while NekoPower is switched on for
    # this session (``_is_agent_enabled``), so a session without it does not
    # carry their definitions. Dispatch and query take one sentence and no
    # identifier: the task brain in the agent process keeps the record and
    # works out which task a sentence is about. ``ask_task_agent`` asks one
    # session a read-only question; which session is worked out by the host
    # from an id, a name or a few words (``nekopower/host/main_ask.py``).
    # Proactive generation builds its own request without any tool, so these
    # never ride on it.

    def _register_task_tools(self) -> bool:
        """Register or remove the task tools to match the switches. Returns whether anything changed."""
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
            for name in (DISPATCH_TOOL_NAME, QUERY_TOOL_NAME, ASK_TOOL_NAME):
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
            ToolDefinition(
                name=ASK_TOOL_NAME,
                description=_loc(ASK_TOOL_DESCRIPTION, _lang),
                parameters={
                    "type": "object",
                    "properties": {
                        "target": {"type": "string", "description": _loc(ASK_TOOL_TARGET_DESCRIPTION, _lang)},
                        "question": {"type": "string", "description": _loc(ASK_TOOL_QUESTION_DESCRIPTION, _lang)},
                    },
                    "required": ["target", "question"],
                },
                handler=self._handle_ask_task_agent_call,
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
        outcome, question_id = nekopower_enable.ask(self.lanlan_name, lang=lang, name=self.lanlan_name, manager=self)
        if outcome == nekopower_enable.STALE:
            return {"output": _loc(ENABLE_UNAVAILABLE, lang), "is_error": True}
        if outcome == nekopower_enable.COOLING_DOWN:
            minutes = nekopower_enable.cooldown_minutes_left(self.lanlan_name)
            return {"output": _loc(ENABLE_COOLDOWN, lang).format(minutes=minutes), "is_error": True}
        if outcome == nekopower_enable.WAITING:
            return {"output": _loc(ENABLE_WAITING, lang), "is_error": True}
        card = nekopower_enable.confirmation(self.lanlan_name, question_id)
        if card is None:
            return {"output": _loc(ENABLE_UNAVAILABLE, lang), "is_error": True}
        sent = False
        try:
            await websocket.send_json(card.frame())
            sent = True
        except Exception as e:
            logger.warning("[%s] enable_nekopower: card not sent: %s", self.lanlan_name, type(e).__name__)
            return {"output": _loc(ENABLE_UNAVAILABLE, lang), "is_error": True}
        finally:
            if not sent:
                # Taken down whatever stopped the sending, a cancelled tool call too (the user
                # speaking over her): a card left up with no expiry would block her for good.
                nekopower_enable.withdraw(card.lanlan_name, question_id)
        self._fire_task(self._expire_enable_nekopower_card(card, websocket))
        return _loc(ENABLE_ASKED, lang)

    async def _close_enable_nekopower_card(self, question_id: str, *, name=None, original=None) -> None:
        """One frame on the controller is mirrored to all read-only displays."""
        name = name or self.lanlan_name
        websocket = getattr(self, "websocket", None) if self.lanlan_name == name else None
        if websocket is None:
            websocket = original
        if websocket is None:
            return
        try:
            await websocket.send_json(nekopower_enable.closed_frame(name, question_id))
        except Exception as e:
            # The page is gone: it reads the cards that wait when it comes back (/api/agent/questions).
            logger.debug("[%s] enable_nekopower: card not taken down on the page: %s", self.lanlan_name, type(e).__name__)

    async def _expire_enable_nekopower_card(self, card, websocket) -> None:
        if not await card.wait_for_expiry():
            return
        await self._close_enable_nekopower_card(card.question_id, name=card.lanlan_name, original=websocket)
        # The report says two full minutes passed and the switch is still off.
        # A reload or replacement question during the send must not inherit it.
        if self.lanlan_name == card.lanlan_name and card.can_report_expiry() and not self._nekopower_master_on():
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
        session = getattr(self, "session", None)
        if getattr(session, "_is_gemini_duplex", False) is True:
            # The interaction's tools are immutable. Panel and card share
            # one notice, without starting a second paid connection.
            async def deferred():
                if (self.session is session and self.is_active and self._nekopower_master_on()
                        and getattr(self, "_nekopower_on_count", 0) == count
                        and getattr(session, "waiting_for_voice_activation", False) is not True):
                    await self.send_status('{"code":"GEMINI_DUPLEX_TOOLS_DEFERRED"}')
                return False

            task = self._fire_task(deferred())
        else:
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
        outcome = nekopower_enable.answer(self.lanlan_name, question_id, choice=choice, text=text, manager=self)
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

    async def after_nekopower_enabled(self, failure: str = "", *, note: str = "", still_current=None) -> None:
        """After a "yes": renew the session so it opens with NekoPower on, then tell her (owner, 2026-11-27).

        ``failure`` says why switching it on failed (a key of ``ENABLE_FAILURE_REASONS``);
        empty when it came on. ``note``: what the user typed beside the click.
        """
        if still_current and not still_current():
            return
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
        if still_current and not still_current():
            return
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

    async def _post_to_task_system(
        self, path: str, body: dict, *, timeout: float | None = None,
    ) -> tuple[dict | None, bool]:
        """POST one request of a task tool to the agent process.

        Returns ``(answer, may_have_arrived)``. ``answer`` is None when no
        usable answer came back. ``may_have_arrived`` then tells the two ways
        of failing apart: False when the request was never delivered or was
        turned down before anything was done with it (no connection, a 4xx
        status), True when it went out and the answer did not come back in
        time, could not be read, or was an error of the agent process's own
        (any other status). In the second case the agent process may be
        carrying it out all the same.

        ``TASK_TOOL_TIMEOUT_SECONDS`` (or ``timeout`` where given) is the
        limit on the whole request. The HTTP client applies its timeout to
        connecting, sending and reading each on their own, which could add
        up to several times that.
        """
        import httpx2 as httpx

        from config import TOOL_SERVER_PORT
        from config.nekopower_settings import TASK_TOOL_TIMEOUT_SECONDS
        from utils.internal_http_client import InternalServiceSigningError, get_internal_http_client

        limit = TASK_TOOL_TIMEOUT_SECONDS if timeout is None else float(timeout)
        try:
            client = get_internal_http_client()
            resp = await asyncio.wait_for(
                client.post(
                    f"http://127.0.0.1:{TOOL_SERVER_PORT}{path}",
                    json=body,
                    timeout=limit,
                ),
                limit,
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

    def _dispatch_held_reply(self) -> str | None:
        """What ``dispatch_task`` returns while an external answer holds it, or None.

        What outsiders said in a chat she was just told about does not set
        work going in the same breath: nothing is sent, nothing counted.
        """
        if not self._asked_external_this_input():
            return None
        _lang = _normalize_memory_prompt_lang(self.user_language)
        logger.info(
            "[dispatch_task] held by name=%s mode=%s lang=%s: an external chat was asked in this input",
            self.lanlan_name, self.input_mode, _lang,
        )
        return _loc(ASK_TOOL_DISPATCH_HELD, _lang)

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
        held = self._dispatch_held_reply()
        if held is not None:
            return held
        owner = _reply_observation_owner.get()
        input_id = getattr(owner, "observation_input_id", None)
        current_turn = str(getattr(self, "current_speech_id", "") or "")
        dispatch_turn = getattr(owner, "speech_id", None) or current_turn
        user_text = getattr(owner, "user_input_text", None)
        if user_text is None:
            user_text = getattr(self, "_latest_user_utterance", "") if dispatch_turn == current_turn else ""
        input_mode = str(getattr(self, "input_mode", "") or "").strip().lower()
        from main_logic.role_runtime.execution import dispatch_task

        data, may_have_arrived = await dispatch_task(
            self,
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

    async def _handle_ask_task_agent_call(self, arguments: dict) -> str:
        """Handler for ``ask_task_agent``: have one session answer her question, read-only.

        The agent process finds the session (id, name or a few words), checks
        that it may be asked, counts the call and has a copy of the session
        answer with no tools; the answer comes back framed as material, not
        instructions. Nothing is dispatched. The wait (up to
        ``ASK_TASK_AGENT_TOOL_TIMEOUT_SECONDS``) holds no lock, and writes
        nothing to the chat history or to speech: only her reply does.

        Logging carries the outcome only, never the question or the answer.
        """
        from config.nekopower_settings import ASK_TASK_AGENT_TOOL_TIMEOUT_SECONDS

        _lang = _normalize_memory_prompt_lang(self.user_language)
        args_dict = arguments if isinstance(arguments, dict) else {}
        target = args_dict.get("target")
        target = target.strip() if isinstance(target, str) else ""
        question = args_dict.get("question")
        question = question.strip() if isinstance(question, str) else ""
        session_end = getattr(self, "_session_end_mark", None)
        data, may_have_arrived = await self._post_to_task_system(
            "/nekopower/ask_session",
            {
                "target": target,
                "question": question,
                "lanlan_name": self.lanlan_name,
                "language": self.user_language,
            },
            timeout=ASK_TASK_AGENT_TOOL_TIMEOUT_SECONDS,
        )
        text = str((data or {}).get("text") or "").strip()
        external = (data or {}).get("status") == "answered" and (data or {}).get("external") is True
        if external and getattr(self, "_session_end_mark", None) is not session_end:
            # A text reply's tool call is not cancelled when its session ends. The answer must not
            # hold what the user asks for in the next session, so the reply left over from the
            # ended one does not get to see it either.
            logger.info("[ask_task_agent] called by name=%s: answered after its session ended, dropped", self.lanlan_name)
            return _loc(ASK_TOOL_NO_ANSWER_IN_TIME, _lang)
        if external:
            # An answer out of an external chat: no dispatch until the user speaks again after she
            # has said something since it came back. Keep the later of two answers: one that
            # comes back after another must not set the hold back.
            answered_at = time.monotonic()
            held = getattr(self, "_external_answer_at", None)
            self._external_answer_at = answered_at if held is None else max(held, answered_at)
        logger.info(
            "[ask_task_agent] called by name=%s mode=%s lang=%s → %s",
            self.lanlan_name, self.input_mode, _lang,
            (data or {}).get("status") or ("no_answer_in_time" if may_have_arrived else "unreachable"),
        )
        if text:
            return text
        return _loc(ASK_TOOL_NO_ANSWER_IN_TIME if may_have_arrived else ASK_TOOL_UNREACHABLE, _lang)

    def _asked_external_this_input(self) -> bool:
        """Whether she was handed an answer from an external chat and the user has not spoken since.

        "Since" is counted by what she says, not by turns or transcripts:
        the hold lifts at the first user utterance (text, or a transcript)
        that follows a turn end at which she had said something after the
        answer came back. A new input follows her reply to the old one; the
        reply that asked has not said anything after the answer yet when
        a dispatch of its own comes, and no provider names the input a
        transcript belongs to or ends its turns where the reply ends (Gemini
        may send ``turn_complete`` right after a tool call, the free and
        livestream routes rotate turns at ``response.done`` with no
        ``speech_stopped``). Host-side only, so the same on every route.

        So none of these lifts it: the late transcript of the input she
        asked in, while she has not yet relayed the answer and ended a turn
        after it; a turn end before she has relayed the answer; a sound the
        user makes while the answer is on its way; the next words she says
        in that same reply.

        Known gap (accepted): a transcript of the input she asked in that
        comes so late (some ten seconds or more) that she has already relayed
        the answer and a turn has ended after it lifts the hold, and if the
        reply to that same input goes on after that turn end, a dispatch in
        what follows gets through. With server VAD: she relays the answer and
        calls another tool in the same reply (its ``response.done`` ends a
        turn), the transcript arrives, the reply goes on after the tool
        result. With Gemini: an early ``turn_complete`` partway through the
        relay, and a last piece of the transcript handed over as what follows
        begins. A transcript carries no mark of the input it belongs to, and
        the free and livestream routes have no user speech signal besides the
        transcript, so the host cannot tell this one from a new input's.

        On the safe side, these stay held for one more
        input: a new input whose reply calls ``dispatch_task`` before its
        transcript is in; one whose words reach the host before a turn has
        ended after she relayed the answer, which takes in words said while
        she is still relaying it (on the free and livestream routes the user
        does not cut her off, so "yes, hand it over" said over her relay is
        held and has to be said again once she is done; the held result
        tells her to ask for that); the reply to an input the user gave
        while the answer was on its way (that reply has the answer in front
        of it). Counting words said during the relay as after it would let
        the late transcript of the input she asked in lift the hold while
        that same reply goes on, which is far more common than the gap above.

        Only her ordinary replies count as having said something
        (``TurnMixin._note_she_said``): a proactive line, a callback report
        or a mirrored line published after the answer is not her relaying it.
        """
        at = getattr(self, "_external_answer_at", None)
        if at is None:
            return False
        return not float(getattr(self, "_utterance_after_said_at", 0.0)) > at

    def _end_session_dispatch_hold(self) -> None:
        """Take the end of a session as a turn end that follows all she said.

        Otherwise a session that ended between an external answer and her
        relaying it would hold the first request of the next one too. The
        hold still waits for the user to speak. A hot swap goes on with the
        same conversation and does not come here.

        An ask still on its way sees the new mark when it comes back, and
        drops an external answer instead of holding the next session.
        """
        self._session_end_mark = object()
        if self._asked_external_this_input():
            # Both: a turn end before the user speaks (a greeting, a report) copies the first to the second.
            self._last_said_at = self._turn_end_said_at = time.monotonic()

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
                ASK_TOOL_NAME,
                ENABLE_NEKOPOWER_TOOL_NAME,
            )
        }

    def _refill_vacated_builtins(self, previous_holders: dict[str, ToolDefinition | None] | None) -> None:
        """Take a builtin's name back from another source's tool just removed.

        Only for builtins that yield to same-name tools of other sources
        (``query_public_knowledge``, ``self_settings``, ``toolkit``, the task tools and ``enable_nekopower``): when such a tool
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
        if (
            vacated(DISPATCH_TOOL_NAME)
            or vacated(QUERY_TOOL_NAME)
            or vacated(ASK_TOOL_NAME)
            or vacated(ENABLE_NEKOPOWER_TOOL_NAME)
        ):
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
        live = getattr(getattr(self, "session", None), "_is_openai_live", False) is True
        return await public_knowledge.query_public_knowledge(
            arguments,
            memory_server_port=self.memory_server_port,
            language=self.user_language,
            max_tokens=public_knowledge.LIVE_REPLY_MAX_TOKENS if live else None,
        )

    async def _handle_recall_memory_call(self, arguments: dict) -> str:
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
        - **DEBUG**: never echo a transcript passed in by a voice lookup.

        Failure fallback: if HTTP dies at any stage → return "no relevant
        memories found" as an empty result, letting the model continue the
        conversation flow. Never raise to the upstream wire, or one failed tool
        call would stall the model's whole turn.
        """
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
                # The remote body may contain the transcript. Only log its length.
                body_text = resp.text or ""
                logger.warning(
                    "[recall_memory] memory_server returned status=%s body_len=%d",
                    resp.status_code, len(body_text),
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

        results = result_payload.get("results") if isinstance(result_payload, dict) else None
        results = results if isinstance(results, list) else []
        elapsed_ms = result_payload.get("elapsed_ms", 0) if isinstance(result_payload, dict) else 0

        # INFO records only has_time (boolean), never the original time_arg — time_arg is raw user
        # input, and under the privacy-tier policy documented in this function's docstring (INFO may be packaged and sent externally)
        logger.info(
            "[recall_memory] called by name=%s mode=%s session=%s lang=%s "
            "has_time=%s → hits=%d elapsed=%.0fms",
            self.lanlan_name, self.input_mode, session_kind, _lang,
            bool(time_arg), len(results), elapsed_ms,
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
            live_read=getattr(session_ref, "_is_openai_live", False) is True,
        )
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
        live_read: bool = False,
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
        if live_read:
            # Leave room for the tool name, JSON envelope and escaping.
            budget = min(budget, 420)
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
        return await ToolDispatchCoordinator.for_manager(self)._sync_tools_to_active_session(
            raise_on_failure=raise_on_failure,
        )
