"""A domain's available actions for one accepted role input."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field


def source_allowed(action: str, source: str) -> bool:
    """Only a temporary chat adjustment can be inferred from context alone."""
    return source == "request" or (source == "context" and action == "work_feedback")


@dataclass(frozen=True)
class Offer:
    """Only shown state in context. Recheck at execution and return verified receipts only."""

    options: dict[str, str]
    context: str
    apply: Callable[[str, dict, str], Awaitable[str | None]]
    slots: dict[str, dict[str, str]] | None = None
    # Focus narrows the available actions. Only a new concrete interaction
    # (a stable version or identifier, never user text) supplies an opportunity.
    focus: bool = field(default=False, kw_only=True)
    event: tuple | None = field(default=None, kw_only=True)
    # Local comparison only. A new version invalidates references to an older
    # question but is not by itself a reason to spend another request.
    target: tuple | None = field(default=None, kw_only=True, repr=False)
    # Check the live object during this turn without retaining its closure in a receipt.
    bound: Callable[[], bool] | None = field(default=None, kw_only=True, repr=False)
