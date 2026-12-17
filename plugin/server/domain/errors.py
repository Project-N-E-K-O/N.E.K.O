from __future__ import annotations

from dataclasses import dataclass, field


# Do not use frozen=True on an Exception subclass: Python's exception unwinding
# (including contextlib's generator-based context managers such as
# pytest-playwright's soft-assertion scope and httpx.AsyncClient.stream) assigns
# exc.__traceback__, which fails on frozen dataclasses — and in Python 3.11 with
# slots=True, frozen=True raises TypeError("super(type, obj): ..."), masking the
# original domain error.
@dataclass(slots=True)
class ServerDomainError(Exception):
    code: str
    message: str
    status_code: int
    details: dict[str, object] = field(default_factory=dict)
    log_level: str = "warning"

    def __str__(self) -> str:
        return self.message

