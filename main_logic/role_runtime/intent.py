"""A domain's available actions for one accepted role input."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass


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
