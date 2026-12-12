"""Domain-level operation wait budget and busy error shared across server layers.

Kept in ``plugin.server.domain`` so infrastructure stores (such as
``TenantPolicyStore``) and application locks (``operation_lock``) can both share
the same wait-budget context and busy exception without reverse layer imports.
"""
from __future__ import annotations

import time
from contextvars import ContextVar, Token
from types import TracebackType


class PluginOperationBusy(Exception):
    """The plugin operation or policy lock was held past the caller's deadline."""


_OPERATION_WAIT_BUDGET: ContextVar[float | None] = ContextVar(
    "plugin_operation_wait_budget",
    default=None,
)


def _wait_deadline() -> float | None:
    """Return a monotonic deadline for a lock wait starting now, or ``None`` when unbounded."""
    budget = _OPERATION_WAIT_BUDGET.get()
    return None if budget is None else time.monotonic() + budget


class bounded_operation_wait:
    """Give lock acquisitions inside this block a wait budget in seconds.

    Implemented as a plain class rather than ``@contextmanager`` so
    ``ServerDomainError`` (which uses ``slots=True`` and can reject
    ``__traceback__`` mutations in generator unwinding) propagates untouched.
    """

    __slots__ = ("_seconds", "_token")

    def __init__(self, seconds: float) -> None:
        self._seconds = max(0.0, float(seconds))
        self._token: Token[float | None] | None = None

    def __enter__(self) -> None:
        self._token = _OPERATION_WAIT_BUDGET.set(self._seconds)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        del exc_type, exc, tb
        if self._token is not None:
            _OPERATION_WAIT_BUDGET.reset(self._token)
            self._token = None
        return False


__all__ = [
    "PluginOperationBusy",
    "_OPERATION_WAIT_BUDGET",
    "_wait_deadline",
    "bounded_operation_wait",
]
