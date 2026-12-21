"""Scoped overrides for tests using a real process environment."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

import pytest


@contextmanager
def override_environment(values: Mapping[str, str]) -> Iterator[None]:
    """Restore only the supplied keys, without replacing os.environ.

    patch.dict clears the whole mapping on exit. On Windows the C runtime
    drops unrelated inherited empty values when Python sets them back.
    """
    with pytest.MonkeyPatch.context() as patch:
        for key, value in values.items():
            patch.setenv(key, value)
        yield
