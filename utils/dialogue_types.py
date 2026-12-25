"""Immutable headless dialogue contract shared by composition and routing."""
from dataclasses import dataclass

class OwnerAccessDenied(PermissionError):
    pass


@dataclass(frozen=True)
class OwnerRequest:
    character: str
    account_id: str
    text: str
    history: tuple[dict, ...] = ()
