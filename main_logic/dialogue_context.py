"""Host-owned sources for session bootstrap, not platform authorization.

The desktop default stays in Core. An explicitly selected source owns BOTH the
initial prompt and recalled history; failure must never read desktop context.
Only trusted host code may construct/select a source, never external messages.
This seam does not scope per-turn recall, caches, tools, memory writes or signals:
a platform must isolate those paths before it can safely start a Core session.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol


DIALOGUE_CONTEXT_LOAD_TIMEOUT_S = 5.0


class DialogueContextSource(Protocol):
    """Session-owned bootstrap source, invoked again on renewal/handoff.

    Implementations must use the shared character builder, apply their context
    budgets and revalidate access on each read. An empty history is valid; an
    empty initial prompt is not. ``foreground`` selects latency/flush behavior,
    never privileges. This object is not an identity or authorization token.
    """

    async def build_initial_prompt(self) -> str: ...

    async def load_history(self, *, foreground: bool) -> str: ...


class DialogueContextError(ConnectionError):
    """Bootstrap failed without exposing source data in lifecycle error logs."""


async def load_context_text(
    loader: Callable[[], Awaitable[str]], *, timeout: float, allow_empty: bool,
) -> str:
    """Bound a selected source read; preserve cancellation, never fall back.

    Source exceptions can contain private memory or credentials. Existing Core
    startup paths log exceptions, so only this stable error may cross the seam.
    """
    try:
        async with asyncio.timeout(timeout):
            text = await loader()
        if not isinstance(text, str) or (not allow_empty and not text.strip()):
            raise ValueError("invalid_dialogue_context")
        return text
    except Exception:
        raise DialogueContextError("Dialogue context unavailable") from None
