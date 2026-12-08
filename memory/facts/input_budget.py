"""Fail-before-model contract for callers checkpointing complete source words."""
from contextlib import contextmanager
from contextvars import ContextVar

_lossless_input = ContextVar("lossless_fact_input", default=False)


class FactInputBudgetExceeded(ValueError):
    def __init__(self, retry_message_count: int):
        super().__init__("fact_input_budget_exceeded")
        self.retry_message_count = retry_message_count


@contextmanager
def lossless_fact_input(enabled: bool):
    token = _lossless_input.set(enabled)
    try:
        yield
    finally:
        _lossless_input.reset(token)


def requires_lossless_fact_input() -> bool:
    return _lossless_input.get()
