"""One event-driven model stream with deterministic cancellation and cleanup.

The caller owns persona, history, permissions and input/output budgets. This
helper never starts a desktop session or polls a permission/status callback.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any


class GenerationIdleTimeout(TimeoutError):
    """No provider chunk arrived within the request's idle budget."""


class GenerationStream:
    def __init__(self, client: Any, messages: Any, *,
                 overrides: Mapping[str, Any] | None = None,
                 first_chunk_timeout: float = 0, chunk_idle_timeout: float = 0,
                 before_cache_retry: Callable[[], Awaitable[bool]] | None = None):
        self._client = client
        self._messages = messages
        self._overrides = dict(overrides or {})
        self._before_cache_retry = before_cache_retry
        self._first_timeout = first_chunk_timeout
        self._idle_timeout = chunk_idle_timeout
        self._iterator = None
        self._received = False
        self._closed = False

    def __aiter__(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        await self.aclose()

    async def __anext__(self):
        if self._closed:
            raise StopAsyncIteration
        if self._iterator is None:
            # Callers enforce generation/token budgets; no extra retry or model fallback.
            overrides = dict(self._overrides)
            if self._before_cache_retry is not None:
                overrides["before_cache_retry"] = self._before_cache_retry
            self._iterator = self._client.astream(  # noqa: LLM_INPUT_BUDGET  # caller budgets checked at GenerationStream construction
                self._messages, **overrides
            ).__aiter__()
        timeout = self._idle_timeout if self._received else self._first_timeout
        budget = asyncio.timeout(timeout if timeout > 0 else None)
        try:
            async with budget:
                chunk = await anext(self._iterator)
            self._received = True
            return chunk
        except TimeoutError as exc:
            if budget.expired():
                raise GenerationIdleTimeout from exc
            raise

    async def aclose(self):
        if self._closed:
            return
        self._closed = True
        close = getattr(self._iterator, "aclose", None)
        if close is not None:
            await close()
