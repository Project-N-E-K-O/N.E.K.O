"""Request-local admission for optional JSON updates performed during rendering."""
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from typing import TypeVar


_T = TypeVar("_T")
_Guard = Callable[[str], AbstractContextManager[bool]]
_guard: ContextVar[_Guard | None] = ContextVar("memory_render_write_guard", default=None)


@contextmanager
def guard_render_writes(guard: _Guard):
    """Install a server-provided guard without importing the server in memory."""
    token = _guard.set(guard)
    try:
        yield
    finally:
        _guard.reset(token)


def render_write(name: str) -> AbstractContextManager[bool]:
    """Only the optional update counts towards release, never the entire read."""
    guard = _guard.get()
    return guard(name) if guard is not None else nullcontext(True)


def guarding_render_writes() -> bool:
    """Whether this read participates in the server's publication drain."""
    return _guard.get() is not None


async def await_render_io(operation: Awaitable[_T]) -> _T:
    """Keep an admitted render's lock and request count until its workers finish."""
    if not guarding_render_writes():
        return await operation
    from utils.asyncio_retirement import await_retirement
    return await await_retirement(operation)
