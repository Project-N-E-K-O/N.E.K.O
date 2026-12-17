"""A domain owns the evidence and its revocation predicate, never the reply channel."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic

from .reasoning_schema import bounded_text


def _valid_facts(facts: tuple) -> bool:
    return (
        type(facts) is tuple and 1 <= len(facts) <= 12
        and all(
            type(f) is tuple and len(f) == 3
            and type(f[0]) is str and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,64}", f[0])
            and type(f[1]) is int and 0 <= f[1] < 2**53
            and bounded_text(f[2], 512)
            for f in facts
        )
        and len({f[0] for f in facts}) == len(facts)
        and sum(len(f[2]) for f in facts) <= 2048
    )


def _valid_key(key: tuple) -> bool:
    if type(key) is not tuple:
        return False
    try:
        hash(key)
    except TypeError:
        return False
    return True


@dataclass(frozen=True, slots=True, repr=False)
class Issue:
    kind: str
    purpose: str
    key: tuple
    question: str
    facts: tuple[tuple[str, int, str], ...]
    current: Callable[[], bool] = field(compare=False)
    ttl: float = 20.0

    _start: float = field(default_factory=monotonic, compare=False)

    def remaining(self) -> float:
        return self._start + self.ttl - monotonic()

    def well_formed(self) -> bool:
        return (
            bounded_text(self.kind, 64) and bounded_text(self.purpose, 256)
            and bounded_text(self.question, 512) and _valid_facts(self.facts)
            and _valid_key(self.key) and bool(self.key)
            and type(self.ttl) in (int, float) and 0 < self.ttl <= 120
            and callable(self.current)
        )

    def matches(self, other: Issue) -> bool:
        return (self.kind, self.purpose, self.key, self.question, self.facts) == (
            other.kind, other.purpose, other.key, other.question, other.facts,
        )
