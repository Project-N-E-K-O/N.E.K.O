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

"""One model request shared by desktop dialogue and the bounded runtime.

Only explicitly supplied messages/tools are sent. This boundary never loads a
persona, recalls memory, grants tools, retries, switches models or delivers a
reply. Those decisions belong to the caller's verified conversation scope.

Use ``async with GenerationStream(...)`` (or explicitly ``aclose`` in finally).
The client is borrowed; closing a request must not close the reusable client.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from contextlib import nullcontext
import logging
from typing import Any

logger = logging.getLogger(__name__)


class GenerationCancelled(Exception):
    """The owning conversation revoked this generation."""


class GenerationIdleTimeout(TimeoutError):
    """No provider chunk arrived within the caller's request budget."""


class GenerationStream:
    """Lazy, single-use request with deterministic stream ownership.

    Zero timeouts disable the watchdog. With no watchdog/cancellation callback,
    iteration stays in the caller task, preserving desktop SDK context behavior.
    The runtime opts into polling and suppresses SDK usage because it accounts
    for usage itself. Empty, reasoning and usage chunks all count as activity.
    Consumer processing time does not count as provider inactivity.
    """

    def __init__(
        self,
        client: Any,
        messages: Any,
        *,
        overrides: Mapping[str, Any] | None = None,
        first_chunk_timeout: float = 0,
        chunk_idle_timeout: float = 0,
        is_cancelled: Callable[[], bool] | None = None,
        suppress_usage_tracking: bool = False,
    ) -> None:
        self._client = client
        self._messages = messages
        self._overrides = dict(overrides or {})
        self._first_timeout = first_chunk_timeout
        self._idle_timeout = chunk_idle_timeout
        self._is_cancelled = is_cancelled
        self._suppress_usage = suppress_usage_tracking
        self._iterator: Any = None
        self._pending: asyncio.Future[Any] | None = None
        self._received = False
        self._closed = False

    def _context(self):
        if self._suppress_usage:
            from utils.token_tracker import suppress_token_tracking
            return suppress_token_tracking()
        return nullcontext()

    def __aiter__(self) -> GenerationStream:
        return self

    async def __aenter__(self) -> GenerationStream:
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        await self.aclose()

    async def __anext__(self) -> Any:
        if self._closed:
            raise StopAsyncIteration
        try:
            if self._is_cancelled is not None and self._is_cancelled():
                raise GenerationCancelled
            if self._iterator is None:
                with self._context():
                    # Callers own input/output budgets and permission checks;
                    # forwarding must not inject history, tools or fallback routes.
                    self._iterator = self._client.astream(  # noqa
                        self._messages, **self._overrides
                    ).__aiter__()
            timeout = self._idle_timeout if self._received else self._first_timeout
            if timeout <= 0 and self._is_cancelled is None:
                with self._context():
                    chunk = await self._iterator.__anext__()
            else:
                loop = asyncio.get_running_loop()
                started = loop.time()
                with self._context():
                    self._pending = asyncio.ensure_future(self._iterator.__anext__())
                while True:
                    remaining = timeout - (loop.time() - started) if timeout > 0 else 0.1
                    done, _ = await asyncio.wait(
                        {self._pending}, timeout=max(0, min(0.1, remaining))
                    )
                    if done:
                        chunk = self._pending.result()
                        self._pending = None
                        break
                    if self._is_cancelled is not None and self._is_cancelled():
                        raise GenerationCancelled
                    if timeout > 0 and loop.time() - started >= timeout:
                        raise GenerationIdleTimeout(
                            f"model stream stalled for {timeout:.0f}s with no chunks"
                        )
            self._received = True
            return chunk
        except BaseException:
            await self.aclose()
            raise

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        pending, self._pending = self._pending, None
        if pending is not None:
            if not pending.done():
                pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        iterator, self._iterator = self._iterator, None
        close = getattr(iterator, "aclose", None)
        if close is not None:
            try:
                with self._context():
                    await close()
            except Exception as exc:
                # Provider exceptions may contain credentials, URLs or prompts.
                logger.debug("closing generation stream failed (%s)", type(exc).__name__)
