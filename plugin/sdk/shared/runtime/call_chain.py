"""Call-chain helpers for SDK v2 shared runtime."""

from __future__ import annotations

import time
import warnings
from contextvars import ContextVar
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any

from plugin.sdk.shared.models import Ok, Result
from plugin.sdk.shared.models.exceptions import CallChainErrorLike, CallChainTooDeepError, CircularCallError


def _warn_call_chain_deprecated(symbol: str, *, stacklevel: int = 3) -> None:
    warnings.warn(
        f"In-process {symbol} is deprecated and only tracks local ContextVar state within a single plugin process; "
        "use host-managed cross-plugin self.ctx.call_chain instead.",
        DeprecationWarning,
        stacklevel=stacklevel,
    )


@dataclass(slots=True)
class CallChainFrame:
    plugin_id: str
    event_type: str
    event_id: str


@dataclass(slots=True)
class CallInfo:
    call_id: str
    start_time: float
    caller_plugin: str | None = None
    caller_entry: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class CallChain:
    """Deprecated in-process synchronous call-chain tracker.

    Prefer host-managed cross-plugin ``self.ctx.call_chain``.
    """

    _chain_var: ContextVar[tuple[CallInfo, ...]] = ContextVar("sdk_call_chain", default=())
    _call_ids_var: ContextVar[frozenset[str]] = ContextVar("sdk_call_ids", default=frozenset())
    DEFAULT_MAX_DEPTH = 20
    DEFAULT_WARN_DEPTH = 10

    def __init__(self) -> None:
        _warn_call_chain_deprecated("CallChain", stacklevel=3)

    @classmethod
    def _get_chain(cls) -> list[CallInfo]:
        return list(cls._chain_var.get())

    @classmethod
    def _get_call_ids(cls) -> set[str]:
        return set(cls._call_ids_var.get())

    @classmethod
    def _current_chain_ids(cls) -> list[str]:
        return [info.call_id for info in cls._get_chain()]

    @classmethod
    def _format_chain(cls) -> str:
        return " -> ".join(cls._current_chain_ids())

    @classmethod
    def get_current_chain(cls) -> list[str]:
        _warn_call_chain_deprecated("CallChain", stacklevel=3)
        return cls._current_chain_ids()

    @classmethod
    def get_depth(cls) -> int:
        _warn_call_chain_deprecated("CallChain", stacklevel=3)
        return len(cls._get_chain())

    @classmethod
    def get_current_call(cls) -> CallInfo | None:
        _warn_call_chain_deprecated("CallChain", stacklevel=3)
        chain = cls._get_chain()
        return chain[-1] if chain else None

    @classmethod
    def get_root_call(cls) -> CallInfo | None:
        _warn_call_chain_deprecated("CallChain", stacklevel=3)
        chain = cls._get_chain()
        return chain[0] if chain else None

    @classmethod
    def is_in_call(cls, call_id: str) -> bool:
        _warn_call_chain_deprecated("CallChain", stacklevel=3)
        return call_id in cls._get_call_ids()

    @classmethod
    def clear(cls) -> None:
        _warn_call_chain_deprecated("CallChain", stacklevel=3)
        cls._chain_var.set(())
        cls._call_ids_var.set(frozenset())

    @classmethod
    def format_chain(cls) -> str:
        _warn_call_chain_deprecated("CallChain", stacklevel=3)
        return cls._format_chain()

    @classmethod
    @contextmanager
    def _track(
        cls,
        call_id: str,
        *,
        max_depth: int = DEFAULT_MAX_DEPTH,
        warn_depth: int = DEFAULT_WARN_DEPTH,
        allow_reentry: bool = False,
        caller_plugin: str | None = None,
        caller_entry: str | None = None,
        metadata: dict[str, Any] | None = None,
        logger: Any = None,
    ):
        chain = cls._get_chain()
        call_ids = cls._get_call_ids()
        if not allow_reentry and call_id in call_ids:
            raise CircularCallError(
                f"Circular call detected: {cls._format_chain()} -> {call_id}",
                chain=cls._current_chain_ids(),
                circular_call=call_id,
            )
        current_depth = len(chain)
        if current_depth >= max_depth:
            raise CallChainTooDeepError(
                f"Call chain too deep ({current_depth} >= {max_depth}): {cls._format_chain()}",
                chain=cls._current_chain_ids(),
                max_depth=max_depth,
            )
        if current_depth >= warn_depth and logger is not None:
            try:
                logger.warning("Call chain depth warning: %s", cls._format_chain())
            except Exception as error:
                debug = getattr(logger, "debug", None)
                if callable(debug):
                    try:
                        debug(f"Failed to log call-chain warning: {error}")
                    except Exception:
                        pass
        info = CallInfo(
            call_id=call_id,
            start_time=time.time(),
            caller_plugin=caller_plugin,
            caller_entry=caller_entry,
            metadata=dict(metadata or {}),
        )
        chain_token = cls._chain_var.set((*chain, info))
        call_ids_token = cls._call_ids_var.set(frozenset((*call_ids, call_id)))
        try:
            yield info
        finally:
            cls._call_ids_var.reset(call_ids_token)
            cls._chain_var.reset(chain_token)

    @classmethod
    @contextmanager
    def track(
        cls,
        call_id: str,
        *,
        max_depth: int = DEFAULT_MAX_DEPTH,
        warn_depth: int = DEFAULT_WARN_DEPTH,
        allow_reentry: bool = False,
        caller_plugin: str | None = None,
        caller_entry: str | None = None,
        metadata: dict[str, Any] | None = None,
        logger: Any = None,
    ):
        _warn_call_chain_deprecated("CallChain", stacklevel=4)
        with cls._track(
            call_id,
            max_depth=max_depth,
            warn_depth=warn_depth,
            allow_reentry=allow_reentry,
            caller_plugin=caller_plugin,
            caller_entry=caller_entry,
            metadata=metadata,
            logger=logger,
        ) as info:
            yield info


class AsyncCallChain:
    """Deprecated async wrapper over the in-process ``ContextVar`` call-chain.

    Prefer host-managed cross-plugin ``self.ctx.call_chain``.
    """

    def __init__(self) -> None:
        _warn_call_chain_deprecated("AsyncCallChain", stacklevel=3)

    @staticmethod
    def is_available() -> bool:
        _warn_call_chain_deprecated("AsyncCallChain", stacklevel=3)
        return True

    async def get(self) -> Result[list[CallChainFrame], CallChainErrorLike]:
        _warn_call_chain_deprecated("AsyncCallChain", stacklevel=3)
        return _get_call_chain_impl()

    async def depth(self) -> Result[int, CallChainErrorLike]:
        _warn_call_chain_deprecated("AsyncCallChain", stacklevel=3)
        return _get_call_depth_impl()

    async def contains(self, plugin_id: str, event_id: str) -> Result[bool, CallChainErrorLike]:
        _warn_call_chain_deprecated("AsyncCallChain", stacklevel=3)
        return _is_in_call_chain_impl(plugin_id, event_id)

    async def get_current_chain(self) -> Result[list[CallChainFrame], CallChainErrorLike]:
        _warn_call_chain_deprecated("AsyncCallChain", stacklevel=3)
        return _get_call_chain_impl()

    async def get_depth(self) -> Result[int, CallChainErrorLike]:
        _warn_call_chain_deprecated("AsyncCallChain", stacklevel=3)
        return _get_call_depth_impl()

    @asynccontextmanager
    async def track(
        self,
        plugin_id: str,
        event_type: str,
        event_id: str,
        *,
        max_depth: int = CallChain.DEFAULT_MAX_DEPTH,
        warn_depth: int = CallChain.DEFAULT_WARN_DEPTH,
        allow_reentry: bool = False,
        caller_plugin: str | None = None,
        caller_entry: str | None = None,
        metadata: dict[str, Any] | None = None,
        logger: Any = None,
    ):
        _warn_call_chain_deprecated("AsyncCallChain", stacklevel=4)
        call_id = f"{plugin_id}.{event_type}:{event_id}"
        with CallChain._track(
            call_id,
            max_depth=max_depth,
            warn_depth=warn_depth,
            allow_reentry=allow_reentry,
            caller_plugin=caller_plugin,
            caller_entry=caller_entry,
            metadata=metadata,
            logger=logger,
        ):
            yield CallChainFrame(plugin_id=plugin_id, event_type=event_type, event_id=event_id)

    async def format_chain(self) -> Result[str, CallChainErrorLike]:
        _warn_call_chain_deprecated("AsyncCallChain", stacklevel=3)
        return Ok(CallChain._format_chain())

# `call_id` is expected to look like `plugin.event_type:event_id`.
# Missing parts fall back to `plugin_id="unknown"`, `event_type="entry"`,
# and `event_id=<tail-or-original-call_id>` so callers still get a usable frame.
def _split_call_id(call_id: str) -> CallChainFrame:
    plugin_id, _, tail = call_id.partition(".")
    event_type, _, event_id = tail.partition(":")
    if not event_type:
        event_type = "entry"
    if not event_id:
        event_id = tail or call_id
    return CallChainFrame(plugin_id=plugin_id or "unknown", event_type=event_type, event_id=event_id)


def _get_call_chain_impl() -> Result[list[CallChainFrame], CallChainErrorLike]:
    return Ok([_split_call_id(call_id) for call_id in CallChain._current_chain_ids()])


def _get_call_depth_impl() -> Result[int, CallChainErrorLike]:
    return Ok(len(CallChain._get_chain()))


def _is_in_call_chain_impl(plugin_id: str, event_id: str) -> Result[bool, CallChainErrorLike]:
    for call_id in CallChain._current_chain_ids():
        frame = _split_call_id(call_id)
        if frame.plugin_id == plugin_id and frame.event_id == event_id:
            return Ok(True)
    return Ok(False)


async def get_call_chain() -> Result[list[CallChainFrame], CallChainErrorLike]:
    _warn_call_chain_deprecated("get_call_chain", stacklevel=3)
    return _get_call_chain_impl()


async def get_call_depth() -> Result[int, CallChainErrorLike]:
    _warn_call_chain_deprecated("get_call_depth", stacklevel=3)
    return _get_call_depth_impl()


async def is_in_call_chain(plugin_id: str, event_id: str) -> Result[bool, CallChainErrorLike]:
    _warn_call_chain_deprecated("is_in_call_chain", stacklevel=3)
    return _is_in_call_chain_impl(plugin_id, event_id)


__all__ = [
    "AsyncCallChain",
    "CallChain",
    "CallChainFrame",
    "CallChainTooDeepError",
    "CallInfo",
    "CircularCallError",
    "get_call_chain",
    "get_call_depth",
    "is_in_call_chain",
]
