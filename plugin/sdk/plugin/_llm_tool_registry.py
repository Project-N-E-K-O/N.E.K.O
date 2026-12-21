"""Internal collaborator managing per-plugin LLM tool registrations.

Extracted from :mod:`plugin.sdk.plugin.base` so :class:`NekoPluginBase`
stays focused on the plugin-facing facade while this module encapsulates:

* Local tool tracking (``name -> LlmToolMeta``) and thread-safe sync release.
* Cross-loop per-name FIFO async serialisation (:class:`_CrossLoopLock`).
* ``registration_id`` tracking and host RPC request/normalisation.
* Failed-register compensation cleanup and bounded stale-registration sweeps.
* Startup auto-registration of ``@llm_tool``-decorated methods.

Facade patch compatibility
--------------------------
Tests may monkeypatch ``time``, the ``_LLM_TOOL_*`` constants, or the
``.llm_tool`` helper functions on either ``plugin.sdk.plugin.base`` or this
module. All runtime reads go through :func:`_facade_value` so patches on
either namespace take effect.
"""

from __future__ import annotations

import contextlib
import math
import sys
import threading
import time
import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from typing import Any, cast

from plugin.sdk.shared.models.exceptions import EntryConflictError, PermissionDeniedError
from plugin.sdk.shared.permissions.narrowing import normalize_narrowing, with_permissions
from plugin.utils.cross_loop_lock import CrossLoopLock

from .llm_tool import (
    LLM_TOOL_ENTRY_PREFIX,
    LlmToolMeta,
    LlmToolRegisterResult,
    LlmToolUnregisterResult,
    build_register_result,
    build_unregister_result,
    collect_llm_tool_methods,
    entry_id_for_tool,
    validate_tool_name,
)


class _CrossLoopLock(CrossLoopLock):
    """FIFO async lock whose waiters may sit on different event loops.

    ``asyncio.Lock`` binds to one loop and is not thread-safe, but plugin
    code runs on several loops at once: entries on the command loop, each
    interval timer on its own thread with its own ``asyncio.run``. State is
    guarded by a ``threading.Lock``; ownership is handed directly to the
    next waiter and its future is resolved on that waiter's own loop.
    """

    async def acquire(self, timeout: float | None = None) -> None:  # type: ignore[override]
        """Wait at most ``timeout`` seconds; raise ``TimeoutError`` if the
        lock was not obtained in time (nothing is held then)."""
        await super().acquire(timeout=timeout)


class _LlmToolLockTimeout(Exception):
    """An async LLM tool call spent (nearly) its whole budget waiting behind
    earlier calls for the same name; nothing was sent to the host and the
    call reports ``error="busy"``."""


# How long register_llm_tool_async / unregister_llm_tool_async wait for the
# host by default. The host's main_server call can spend up to 10s waiting for
# a pooled connection, 2s connecting, 10s writing and 10s reading (see
# ``plugin/server/messaging/llm_tool_registry.py``); stay above that sum so a
# slow but successful registration is not reported as a timeout.
DEFAULT_LLM_TOOL_REQUEST_TIMEOUT = 40.0
# The host's RPC dispatcher caps a request's deadline at 60s
# (``MAX_HANDLER_TIMEOUT_SECONDS`` in ``plugin/core/rpc.py``); a longer
# request_timeout would be cut silently, so it is refused.
_LLM_TOOL_MAX_REQUEST_TIMEOUT = 60.0
# A call that got the name lock with less than this left of its budget
# (or less than half of it, for small budgets) is not sent: it reports
# "busy" with nothing applied, instead of an almost certain "timeout"
# whose outcome would be unknown. The stale-removal follow-ups use the same
# threshold and also report "busy" when one is not sent; the requests sent
# before it may have applied changes, which the result reports. A request the
# RPC layer did not send because the calling entry's deadline had passed
# reports "busy" too.
_LLM_TOOL_MIN_SEND_BUDGET = 5.0
# How often one reported registration id is targeted when it keeps showing up.
_LLM_TOOL_MAX_REMOVAL_ATTEMPTS = 2
# Budget of the unregister a failed register sends to clean up after itself.
_LLM_TOOL_CLEANUP_TIMEOUT = 15.0
# Register errors after which main_server may hold the tool: every role's
# sync failed after it was stored ("rejected"), the outcome is unknown, or
# the plugin was stopped meanwhile ("plugin_stopped": the host withdraws the
# registration itself, but that withdrawal may fail; when nothing had been
# sent yet, the cleanup is a harmless removal by id of nothing).
# The other codes mean nothing was stored (bad request, unknown role,
# main_server not reached, or "in_development": the host sent nothing for a
# plugin in development), where a cleanup would only fail the same way or
# remove nothing.
_LLM_TOOL_CLEANUP_ERRORS = frozenset({"rejected", "timeout", "host_unavailable", "plugin_stopped"})
# main_server's ToolRegisterRequest bound for a tool's own per-call timeout.
_LLM_TOOL_MAX_TIMEOUT_SECONDS = 300.0
# Host-reported RPC error codes that mean "no answer in time".
_LLM_TOOL_TIMEOUT_CODES = frozenset({"DEADLINE_EXCEEDED", "OPERATION_TIMEOUT", "TRANSPORT_TIMEOUT"})

_MISSING = object()
_FACADE_MODULE_NAME = "plugin.sdk.plugin.base"
_FACADE_DEFAULTS: dict[str, Any] = {
    "time": time,
    "_CrossLoopLock": _CrossLoopLock,
    "DEFAULT_LLM_TOOL_REQUEST_TIMEOUT": DEFAULT_LLM_TOOL_REQUEST_TIMEOUT,
    "_LLM_TOOL_MAX_REQUEST_TIMEOUT": _LLM_TOOL_MAX_REQUEST_TIMEOUT,
    "_LLM_TOOL_MIN_SEND_BUDGET": _LLM_TOOL_MIN_SEND_BUDGET,
    "_LLM_TOOL_MAX_REMOVAL_ATTEMPTS": _LLM_TOOL_MAX_REMOVAL_ATTEMPTS,
    "_LLM_TOOL_CLEANUP_TIMEOUT": _LLM_TOOL_CLEANUP_TIMEOUT,
    "_LLM_TOOL_CLEANUP_ERRORS": _LLM_TOOL_CLEANUP_ERRORS,
    "_LLM_TOOL_MAX_TIMEOUT_SECONDS": _LLM_TOOL_MAX_TIMEOUT_SECONDS,
    "_LLM_TOOL_TIMEOUT_CODES": _LLM_TOOL_TIMEOUT_CODES,
    "build_register_result": build_register_result,
    "build_unregister_result": build_unregister_result,
    "collect_llm_tool_methods": collect_llm_tool_methods,
    "entry_id_for_tool": entry_id_for_tool,
    "validate_tool_name": validate_tool_name,
}


def _facade_value(name: str, local_value: Any) -> Any:
    """Resolve ``name`` late-bound against ``plugin.sdk.plugin.base``.

    Supports monkeypatching on either ``plugin.sdk.plugin.base`` (the facade)
    or ``plugin.sdk.plugin._llm_tool_registry`` (this module).
    """
    base_mod = sys.modules.get(_FACADE_MODULE_NAME)
    if base_mod is not None:
        facade_val = getattr(base_mod, name, _MISSING)
        if facade_val is not _MISSING:
            default = _FACADE_DEFAULTS.get(name, _MISSING)
            if facade_val is not default or local_value is default:
                return facade_val
    return local_value


def _monotonic() -> float:
    return float(_facade_value("time", time).monotonic())


class LlmToolRegistry:
    """Per-plugin collaborator handling LLM tool registration state & RPCs."""

    def __init__(self, plugin: Any) -> None:
        self._plugin = plugin
        # plugin_id-scoped registry of LLM tools we've claimed locally.
        # Tracks (name -> LlmToolMeta) so we can re-emit IPC notifications
        # on demand and validate against duplicate registrations.
        # The actual handler lives in ``_dynamic_entries[__llm_tool__name]``.
        self._tools: dict[str, LlmToolMeta] = {}
        # Makes "is this still the current registration?" and its removal one
        # step: sync calls may run on several threads and do not take the
        # per-name lock of the async calls.
        self._tools_lock = threading.Lock()
        # Set to True after the first auto-registration pass so that
        # subsequent lifecycle reloads don't double-register decorator-
        # tagged methods. Manual calls to ``register_llm_tool`` are
        # tracked separately via ``self._tools``.
        self._auto_registered: bool = False
        # name -> [lock, users]: serialises register_llm_tool_async /
        # unregister_llm_tool_async for one name from the local read to the
        # local update after the host answered. Dropped when unused.
        self._name_locks: dict[str, list[Any]] = {}
        self._name_locks_mutex = threading.Lock()

    def _notify_registered(self, meta: LlmToolMeta) -> None:
        notifier = getattr(self._plugin, "_notify_llm_tool_registered", None)
        if callable(notifier):
            notifier(meta)
            return
        self._plugin._notify_host_comm(meta.to_ipc_payload(plugin_id=self._plugin.plugin_id))

    def _notify_unregistered(self, name: str, *, role: str | None = None) -> None:
        notifier = getattr(self._plugin, "_notify_llm_tool_unregistered", None)
        if callable(notifier):
            notifier(name, role=role)
            return
        self._plugin._notify_host_comm({
            "type": "LLM_TOOL_UNREGISTER",
            "plugin_id": self._plugin.plugin_id,
            "name": name,
            "role": role,
        })

    async def _dispatch_request_change(
        self,
        *,
        request_type: str,
        payload: dict[str, Any],
        request_timeout: float,
        build_result: Any,
    ) -> Any:
        """Route host RPC requests through ``plugin._request_llm_tool_change``
        so subclasses or tests patching that hook intercept every path.

        :meth:`NekoPluginBase._request_llm_tool_change` delegates to
        :meth:`request_change` (which talks directly to ``_host_ctx``),
        so unpatched plugins never recurse.
        """
        requester = getattr(self._plugin, "_request_llm_tool_change", None)
        if callable(requester):
            return await requester(
                request_type=request_type,
                payload=payload,
                request_timeout=request_timeout,
                build_result=build_result,
            )
        return await self.request_change(
            request_type=request_type,
            payload=payload,
            request_timeout=request_timeout,
            build_result=build_result,
        )

    def claim_locally(self, meta: LlmToolMeta, handler: Any) -> LlmToolMeta:
        """Store the handler as a dynamic plugin entry under the reserved
        id and record the resolved ``meta`` in ``_tools``. No host notification."""
        if not callable(handler):
            raise TypeError("LLM tool handler must be callable")
        if meta.name in self._tools:
            raise EntryConflictError(f"duplicate LLM tool name: {meta.name!r}")
        # The dynamic entry path expects an ``input_schema`` (== JSON
        # Schema for arguments) and ``description``. We reuse the same
        # schema we'll send to main_server so a single source of truth
        # drives both surfaces.
        entry_id = _facade_value("entry_id_for_tool", entry_id_for_tool)(meta.name)
        self._plugin.register_dynamic_entry(
            entry_id=entry_id,
            handler=handler,
            name=meta.name,
            description=meta.description,
            input_schema=dict(meta.parameters),
            kind="action",
            timeout=meta.timeout_seconds,
            permissions=meta.permissions,
        )
        handler_id = None
        with self._plugin._dynamic_entries_lock:
            entry_item = self._plugin._dynamic_entries.get(entry_id)
            if entry_item and entry_item.get("handler") is handler:
                handler_id = entry_item["live_handler_id"] = uuid.uuid4().hex
        entry_meta = entry_item.get("meta") if isinstance(entry_item, dict) else None
        resolved_permissions = (
            entry_meta.permissions if entry_meta is not None else meta.permissions
        )
        claimed = replace(
            cast(LlmToolMeta, with_permissions(meta, resolved_permissions)),
            live_handler_id=handler_id,
        )
        with self._tools_lock:
            self._tools[claimed.name] = claimed
        return claimed

    def matches_live_handler(self, entry_id: str, handler_id: str, method: Any) -> bool:
        """Bind a queued confirmation to the exact dynamic entry just resolved."""
        if not entry_id.startswith(LLM_TOOL_ENTRY_PREFIX) or not handler_id:
            return False
        with self._tools_lock:
            claim = self._tools.get(entry_id.removeprefix(LLM_TOOL_ENTRY_PREFIX))
            item = self._plugin._dynamic_entries.get(entry_id)
            return bool(
                claim and claim.live_handler_id == handler_id
                and item and item.get("enabled") and item.get("live_handler_id") == handler_id
                and item.get("handler") is method
            )

    def holds_locally(self, name: str) -> bool:
        """Whether a handler for ``name`` is registered locally right now."""
        with self._tools_lock:
            return self._tools.get(name) is not None

    def release_locally(self, meta: LlmToolMeta) -> bool:
        """Drop ``meta`` from ``_tools`` and remove its dynamic entry,
        but only if that exact registration is still current (a
        concurrent unregister + re-register may have replaced it while an
        async request was in flight). No host notification."""
        with self._tools_lock:
            # Check and removal in one step: of two concurrent releases only
            # one wins (the other gets False, as with the former dict.pop),
            # and a newer registration of the name is never removed.
            if self._tools.get(meta.name) is not meta:
                return False
            del self._tools[meta.name]
        self._plugin.unregister_dynamic_entry(_facade_value("entry_id_for_tool", entry_id_for_tool)(meta.name))
        return True

    def register_internal(self, meta: LlmToolMeta, handler: Any) -> None:
        """Common path used by both the decorator collector and the
        imperative ``register_llm_tool`` instance method.

        Stores the handler as a dynamic plugin entry under the reserved
        id, then notifies the host so main_server gets the
        registration.
        """
        claimed = self.claim_locally(meta, handler)
        self._notify_registered(claimed)

    @staticmethod
    def build_meta(
        *,
        name: str,
        description: str,
        parameters: dict[str, Any] | None,
        timeout: float,
        role: str | None,
        reply_tail: bool,
        permissions: list[str] | tuple[str, ...] | None = None,
    ) -> LlmToolMeta:
        _facade_value("validate_tool_name", validate_tool_name)(name)
        narrowed = normalize_narrowing(permissions, where=f"LLM tool {name!r}")
        return LlmToolMeta(
            name=name,
            description=description or "",
            parameters=dict(parameters) if isinstance(parameters, dict) else {"type": "object", "properties": {}},
            timeout_seconds=float(timeout),
            role=role,
            reply_tail=reply_tail,
            permissions=narrowed,
        )

    @contextlib.asynccontextmanager
    async def name_lock(self, name: str, request_timeout: float) -> AsyncIterator[float]:
        """Hold the per-name lock of the async register/unregister calls and
        yield what is left of ``request_timeout`` once it is held.

        Without it, two async calls for one name can interleave at the host
        (both requests are in flight at once) and leave the plugin and
        main_server disagreeing, e.g. ``gather(register, unregister)`` with
        both answering ``ok=True`` while main_server keeps the tool and the
        plugin has no handler. Calls may come from different event loops
        (command loop, timer threads), hence ``_CrossLoopLock``. The wait
        counts against ``request_timeout``; when the budget runs out first,
        or too little of it is left to send the request (see
        ``_LLM_TOOL_MIN_SEND_BUDGET``), ``_LlmToolLockTimeout`` is raised
        and nothing has been sent. The
        sync calls are not serialised by it.
        """
        started = _monotonic()
        lock_cls = _facade_value("_CrossLoopLock", _CrossLoopLock)
        min_send_budget = _facade_value("_LLM_TOOL_MIN_SEND_BUDGET", _LLM_TOOL_MIN_SEND_BUDGET)
        with self._name_locks_mutex:
            entry = self._name_locks.get(name)
            if entry is None:
                entry = [lock_cls(), 0]
                self._name_locks[name] = entry
            entry[1] += 1
        try:
            try:
                await entry[0].acquire(request_timeout)
            except TimeoutError:
                raise _LlmToolLockTimeout() from None
            try:
                remaining = request_timeout - (_monotonic() - started)
                if remaining < min(min_send_budget, request_timeout / 2):
                    raise _LlmToolLockTimeout()
                yield remaining
            finally:
                entry[0].release()
        finally:
            with self._name_locks_mutex:
                entry[1] -= 1
                if entry[1] == 0 and self._name_locks.get(name) is entry:
                    del self._name_locks[name]

    @staticmethod
    def lock_timeout_result(build_result: Any, name: str, request_timeout: float) -> Any:
        return build_result(
            {},
            ok=False,
            error="busy",
            message=(
                f"earlier calls for {name!r} used up most of the {request_timeout}s "
                "budget; nothing was sent to the host"
            ),
        )

    @staticmethod
    def validate_timeout(timeout: float) -> None:
        max_timeout = _facade_value("_LLM_TOOL_MAX_TIMEOUT_SECONDS", _LLM_TOOL_MAX_TIMEOUT_SECONDS)
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or not 0 < timeout <= max_timeout
        ):
            raise ValueError(
                f"timeout must be a finite number in (0, {max_timeout:g}] seconds"
            )

    @staticmethod
    def validate_request_timeout(request_timeout: float) -> float:
        max_request_timeout = _facade_value("_LLM_TOOL_MAX_REQUEST_TIMEOUT", _LLM_TOOL_MAX_REQUEST_TIMEOUT)
        if (
            isinstance(request_timeout, bool)
            or not isinstance(request_timeout, (int, float))
            or not (0 < float(request_timeout) <= max_request_timeout)
        ):
            raise ValueError(
                f"request_timeout must be a number in (0, {max_request_timeout:g}] seconds"
            )
        return float(request_timeout)

    async def request_change(
        self,
        *,
        request_type: str,
        payload: dict[str, Any],
        request_timeout: float,
        build_result: Any,
    ) -> Any:
        """Send one LLM tool request to the host and normalise its reply
        with ``build_result`` (``build_register_result`` or
        ``build_unregister_result``). Never raises for transport
        problems: they come back as ``ok=False`` with an ``error`` code."""
        sender = getattr(self._plugin._host_ctx, "_send_request_and_wait_async", None)
        if not callable(sender):
            return build_result(
                {},
                ok=False,
                error="host_unavailable",
                message="the host does not provide asynchronous control requests",
            )
        timeout_codes = _facade_value("_LLM_TOOL_TIMEOUT_CODES", _LLM_TOOL_TIMEOUT_CODES)
        try:
            reply = await sender(
                method_name=request_type.lower(),
                request_type=request_type,
                request_data=payload,
                timeout=request_timeout,
                wrap_result=False,
            )
        except TimeoutError as exc:
            if getattr(exc, "sent", True) is False:
                # The calling entry's deadline ran out before the request was
                # handed to the transport: the host never got it, so the
                # outcome is known (nothing applied), as for a call whose
                # lock wait used up its budget.
                return build_result(
                    {},
                    ok=False,
                    error="busy",
                    message=(
                        "the calling entry's remaining time ran out before the request "
                        "could be sent; nothing was sent to the host"
                    ),
                )
            return build_result(
                {},
                ok=False,
                error="timeout",
                message=(
                    f"no answer from the host within {request_timeout}s "
                    "(or the calling entry's remaining time, if shorter)"
                ),
            )
        except Exception as exc:
            code = getattr(exc, "code", None)
            if code in timeout_codes:
                return build_result(
                    {},
                    ok=False,
                    error="timeout",
                    message=(
                        f"no answer from the host within {request_timeout}s "
                        f"(or the calling entry's remaining time, if shorter) ({code})"
                    ),
                )
            detail = str(exc)
            return build_result(
                {},
                ok=False,
                error="host_unavailable",
                message=f"{type(exc).__name__}"
                + (f" ({code})" if isinstance(code, str) else "")
                + (f": {detail}" if detail else ""),
            )
        if not isinstance(reply, Mapping):
            return build_result({}, ok=False, error="host_unavailable", message="malformed host reply")
        return build_result(
            reply,
            ok=reply.get("ok") is True,
            error=reply.get("error"),
            message=reply.get("message"),
        )

    def register(
        self,
        *,
        name: str,
        description: str,
        parameters: dict[str, Any] | None,
        handler: Any,
        timeout: float = 30.0,
        role: str | None = None,
        reply_tail: bool = False,
        permissions: list[str] | None = None,
    ) -> bool:
        """Register an LLM tool at runtime (fire-and-forget).

        ``timeout`` is the per-call timeout in seconds, at most 300:
        ``main_server`` refuses a larger one and the tool is not registered.
        """
        meta = self.build_meta(
            name=name,
            description=description,
            parameters=parameters,
            timeout=timeout,
            role=role,
            reply_tail=reply_tail,
            permissions=permissions,
        )
        self.register_internal(meta, handler)
        return True

    def unregister(self, name: str) -> bool:
        _facade_value("validate_tool_name", validate_tool_name)(name)
        meta = self._tools.get(name)
        if meta is None or not self.release_locally(meta):
            return False
        self._notify_unregistered(name, role=meta.role)
        return True

    async def register_async(
        self,
        *,
        name: str,
        description: str,
        parameters: dict[str, Any] | None,
        handler: Any,
        timeout: float = 30.0,
        role: str | None = None,
        reply_tail: bool = False,
        request_timeout: float = DEFAULT_LLM_TOOL_REQUEST_TIMEOUT,
        permissions: list[str] | None = None,
    ) -> LlmToolRegisterResult:
        request_timeout = self.validate_request_timeout(request_timeout)
        self.validate_timeout(timeout)
        _facade_value("validate_tool_name", validate_tool_name)(name)
        meta = self.build_meta(
            name=name,
            description=description,
            parameters=parameters,
            timeout=timeout,
            role=role,
            reply_tail=reply_tail,
            permissions=permissions,
        )
        # Known before sending, so the cleanup below can target exactly this
        # registration even when the register's answer never arrived.
        meta.registration_id = uuid.uuid4().hex
        cleanup_errors = _facade_value("_LLM_TOOL_CLEANUP_ERRORS", _LLM_TOOL_CLEANUP_ERRORS)
        register_result_builder = _facade_value("build_register_result", build_register_result)
        try:
            async with self.name_lock(meta.name, request_timeout) as remaining:
                meta = self.claim_locally(meta, handler)
                try:
                    result = await self._dispatch_request_change(
                        request_type="LLM_TOOL_REGISTER_REQUEST",
                        payload=meta.to_ipc_payload(plugin_id=self._plugin.plugin_id),
                        request_timeout=remaining,
                        build_result=register_result_builder,
                    )
                except BaseException:
                    # Cancelled while waiting: the outcome is unknown, so do not
                    # leave a local tool the caller never got a result for.
                    self.release_locally(meta)
                    raise
                if not result["ok"]:
                    self.release_locally(meta)
                    if result["error"] in cleanup_errors:
                        result["cleanup"] = await self.clean_up_failed_register(meta)
                return result
        except _LlmToolLockTimeout:
            return self.lock_timeout_result(register_result_builder, meta.name, request_timeout)

    async def remove_reported_registrations(
        self,
        name: str,
        role: str | None,
        first: LlmToolUnregisterResult,
        deadline: float,
        budget: float,
    ) -> LlmToolUnregisterResult:
        """Unregister, by id, every other registration of this plugin that
        ``first`` (or a follow-up) reported as holding the name, and merge
        all outcomes with ``first``.

        Each follow-up targets one reported id, so a late arrival can only
        remove that registration; no unfiltered unregister is ever sent.
        ``ok`` only when every reported registration was removed. The
        follow-ups share what is left until ``deadline``.
        """

        def held(result: LlmToolUnregisterResult) -> list[dict[str, str]]:
            return [r for r in result["refused_roles"] if r.get("reason") == "different registration"]

        def pairs(result: LlmToolUnregisterResult) -> list[tuple[Any, str]]:
            return [(r.get("role"), r.get("registration_id") or "") for r in held(result)]

        max_removal_attempts = _facade_value("_LLM_TOOL_MAX_REMOVAL_ATTEMPTS", _LLM_TOOL_MAX_REMOVAL_ATTEMPTS)
        min_send_budget = _facade_value("_LLM_TOOL_MIN_SEND_BUDGET", _LLM_TOOL_MIN_SEND_BUDGET)
        unregister_result_builder = _facade_value("build_unregister_result", build_unregister_result)

        outcomes: list[LlmToolUnregisterResult] = []
        queue = list(dict.fromkeys(r.get("registration_id") or "" for r in held(first)))
        # A registration that is still being written to roles (a timed-out
        # register main_server keeps executing) can show up again after its
        # removal: it then gets one more targeted attempt, never more.
        attempts: dict[str, int] = {}
        removed_ids: set[str] = set()
        # Resolution is reported per (role, id): a registration that comes
        # back on one role must not make the roles it was already removed
        # from look unresolved again.
        seen: list[tuple[Any, str]] = pairs(first)
        resolved: set[tuple[Any, str]] = set()
        error: str | None = None
        message: str | None = None
        no_id = (
            f"another registration of {name!r} holds the name but main_server did not "
            "report its id; not removed"
        )
        while queue:
            rid = queue.pop(0)
            if rid in removed_ids or attempts.get(rid, 0) >= max_removal_attempts:
                continue
            attempts[rid] = attempts.get(rid, 0) + 1
            if not rid:
                error, message = "partial_failure", no_id
                continue
            left = deadline - _monotonic()
            if left < min(min_send_budget, budget / 2):
                # Nothing is sent, so the outcome is known (the holder stays):
                # "busy", like a call whose lock wait used up its budget, not
                # "timeout", which means the outcome is unknown. A holder
                # without an id, seen before or still queued, is reported
                # instead: a retry cannot fix it.
                if error is None and "" in queue:
                    error, message = "partial_failure", no_id
                elif error is None:
                    error, message = "busy", (
                        f"another registration of {name!r} holds the name and too little of the "
                        f"{budget}s budget is left to remove it; nothing more was sent"
                    )
                break
            outcome = await self._dispatch_request_change(
                request_type="LLM_TOOL_UNREGISTER_REQUEST",
                payload={
                    "plugin_id": self._plugin.plugin_id,
                    "name": name,
                    "role": role,
                    "expected_registration_id": rid,
                },
                request_timeout=left,
                build_result=unregister_result_builder,
            )
            outcomes.append(outcome)
            reported_pairs = pairs(outcome)
            reported = [pair[1] for pair in reported_pairs]
            # Holders this answer reports: new ones, other roles, or ones
            # removed earlier that are back (no longer counted as removed).
            # Also on a failed answer, so a holder that came back is still
            # listed in refused_roles.
            removed_ids.difference_update(reported)
            # Roles this targeted request removed the id from, even on a
            # failed answer; ones it reports as held are not resolved.
            resolved.update((affected, rid) for affected in outcome["affected_roles"])
            resolved.difference_update(reported_pairs)
            if not outcome["ok"]:
                error, message = outcome["error"] or "partial_failure", outcome["message"]
                break
            if rid not in reported:
                removed_ids.add(rid)
                # This targeted request left the id on none of the roles it
                # visited: every (role, id) seen for it so far is gone. Roles
                # where it shows up in a later answer are holders again.
                resolved.update(pair for pair in seen if pair[1] == rid)
            seen.extend(reported_pairs)
            queue.extend(reported)

        everything = [first, *outcomes]
        unresolved = {
            (r.get("role"), r.get("registration_id")): r
            for result in everything
            for r in held(result)
            if (r.get("role"), r.get("registration_id") or "") not in resolved
        }
        if unresolved and error is None:
            error, message = "partial_failure", (
                f"other registrations of {name!r} still hold the name on some roles"
            )
        merged = {
            "removed": any(r["removed"] for r in everything),
            "affected_roles": list(dict.fromkeys(x for r in everything for x in r["affected_roles"])),
            "failed_roles": [x for r in everything for x in r["failed_roles"]],
            # Plain refusals (another source took the role) from every
            # answer, deduplicated, plus holders that were not removed.
            "refused_roles": list({
                (r.get("role"), r.get("owned_by")): r
                for result in everything
                for r in result["refused_roles"]
                if r.get("reason") != "different registration"
            }.values()) + list(unresolved.values()),
        }
        return unregister_result_builder(merged, ok=error is None, error=error, message=message)

    async def clean_up_failed_register(self, meta: LlmToolMeta) -> LlmToolUnregisterResult:
        """Unregister a tool whose register reported failure, still under
        the name lock.

        A failed register is not always a no-op on main_server: it stores
        the tool before syncing it to each role and keeps it when every
        role's sync fails, and a timeout says nothing about what was
        applied. The plugin has just dropped its handler, so a stored copy
        would be a tool the model sees but cannot call. The unregister
        carries ``expected_source=plugin:{id}`` on the host, so it never
        touches another source's tool, and holding the lock means no later
        same-name async call of this plugin can slip in between.
        """
        cleanup_timeout = _facade_value("_LLM_TOOL_CLEANUP_TIMEOUT", _LLM_TOOL_CLEANUP_TIMEOUT)
        unregister_result_builder = _facade_value("build_unregister_result", build_unregister_result)
        deadline = _monotonic() + cleanup_timeout
        result = await self._dispatch_request_change(
            request_type="LLM_TOOL_UNREGISTER_REQUEST",
            payload={
                "plugin_id": self._plugin.plugin_id,
                "name": meta.name,
                "role": meta.role,
                # Only this registration: if main_server finishes this cleanup
                # late, a newer registration of the name is refused, not removed.
                "expected_registration_id": meta.registration_id,
            },
            request_timeout=cleanup_timeout,
            build_result=unregister_result_builder,
        )
        if (
            result["ok"]
            and any(r.get("reason") == "different registration" for r in result["refused_roles"])
            and not self.holds_locally(meta.name)
        ):
            # Another registration of this plugin holds the name (a register
            # that timed out earlier and landed late). The plugin holds no
            # handler for the name now, so it is a leftover too: remove it by
            # its reported id, within the cleanup budget. If a handler is
            # back (a sync register_llm_tool, which does not take the name
            # lock, ran meanwhile), that registration may be the live one:
            # leave it, and its refusal stays in the result. Checked once:
            # a sync register landing after this check is not seen.
            result = await self.remove_reported_registrations(
                meta.name, meta.role, result, deadline, cleanup_timeout,
            )
        return result

    async def unregister_async(
        self,
        name: str,
        *,
        request_timeout: float = DEFAULT_LLM_TOOL_REQUEST_TIMEOUT,
    ) -> LlmToolUnregisterResult:
        request_timeout = self.validate_request_timeout(request_timeout)
        _facade_value("validate_tool_name", validate_tool_name)(name)
        unregister_result_builder = _facade_value("build_unregister_result", build_unregister_result)
        try:
            async with self.name_lock(name, request_timeout) as remaining:
                deadline = _monotonic() + remaining
                meta = self._tools.get(name)
                result = await self._dispatch_request_change(
                    request_type="LLM_TOOL_UNREGISTER_REQUEST",
                    # Without a local record the role is unknown: all roles.
                    payload={
                        "plugin_id": self._plugin.plugin_id,
                        "name": name,
                        "role": meta.role if meta else None,
                        # Registered through the async call: only that registration.
                        # Sync / decorator tools and names not held locally: any
                        # registration of this plugin (as before).
                        **(
                            {"expected_registration_id": meta.registration_id}
                            if meta is not None and meta.registration_id
                            else {}
                        ),
                    },
                    request_timeout=remaining,
                    build_result=unregister_result_builder,
                )
                if meta is not None:
                    if (
                        result["ok"]
                        and meta.registration_id
                        and any(
                            r.get("reason") == "different registration"
                            for r in result["refused_roles"]
                        )
                    ):
                        # Another registration of this plugin holds the name
                        # (e.g. a timed-out register that landed late, after
                        # the one we hold). The caller wants the name gone, so
                        # remove exactly the registration(s) main_server
                        # reported -- never an unfiltered unregister, which a
                        # late arrival could turn against a later registration --
                        # within what is left of this call's budget.
                        result = await self.remove_reported_registrations(
                            name, meta.role, result, deadline, request_timeout,
                        )
                    if result["ok"]:
                        self.release_locally(meta)
                    return result
                if result["ok"] and not result["removed"]:
                    return unregister_result_builder(
                        result,
                        ok=False,
                        error="not_registered",
                        message=f"no LLM tool named {name!r} is registered by this plugin",
                    )
                return result
        except _LlmToolLockTimeout:
            return self.lock_timeout_result(unregister_result_builder, name, request_timeout)

    def list_tools(self) -> list[dict[str, Any]]:
        """Return the LLM tools this plugin currently has registered."""
        return [
            {
                "name": meta.name,
                "description": meta.description,
                "parameters": dict(meta.parameters),
                "timeout_seconds": meta.timeout_seconds,
                "role": meta.role,
                **({"reply_tail": True} if meta.reply_tail else {}),
            }
            # Snapshot: async calls on other threads may add or remove tools.
            for meta in list(self._tools.values())
        ]

    def register_decorated(self) -> int:
        """Discover every ``@llm_tool``-decorated method on the plugin and
        register them as LLM tools.

        Idempotent across calls — the second invocation is a no-op
        because ``_auto_registered`` is set after the first pass.
        Called automatically at the end of ``NekoPluginBase.__init__``.
        Returns the number of tools registered on this call.
        """
        if self._auto_registered:
            return 0
        registered = 0
        collector = _facade_value("collect_llm_tool_methods", collect_llm_tool_methods)
        for meta, bound in collector(self._plugin):
            if meta.name in self._tools:
                continue
            try:
                self.register_internal(meta, bound)
                registered += 1
            except PermissionDeniedError:
                # Already logged with the reason by register_dynamic_entry;
                # the other tools still register.
                continue
            except EntryConflictError:
                # Surface but don't crash the plugin — the rest of
                # startup should still proceed.
                logger = getattr(self._plugin, "logger", None)
                if logger is not None:
                    try:
                        logger.warning(
                            "Skipping LLM tool '{}' — entry id collision",
                            meta.name,
                        )
                    except Exception:
                        # Logger itself failed — swallow; same idiom as
                        # ``_notify_host_comm``.
                        pass
        self._auto_registered = True
        return registered


__all__ = [
    "DEFAULT_LLM_TOOL_REQUEST_TIMEOUT",
    "LlmToolRegistry",
    "_CrossLoopLock",
    "_LLM_TOOL_CLEANUP_ERRORS",
    "_LLM_TOOL_CLEANUP_TIMEOUT",
    "_LLM_TOOL_MAX_REMOVAL_ATTEMPTS",
    "_LLM_TOOL_MAX_REQUEST_TIMEOUT",
    "_LLM_TOOL_MAX_TIMEOUT_SECONDS",
    "_LLM_TOOL_MIN_SEND_BUDGET",
    "_LLM_TOOL_TIMEOUT_CODES",
    "_LlmToolLockTimeout",
]
