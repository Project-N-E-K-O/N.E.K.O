"""A domain's available actions for one accepted role input."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Offer:
    """Only shown state in context. Recheck at execution and return verified receipts only."""

    options: dict[str, str]
    context: str
    apply: Callable[[str, dict, str], Awaitable[str | None]]
    slots: dict[str, dict[str, str]] | None = None
