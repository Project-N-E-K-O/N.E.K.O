"""Work that only a time limit ends: the limit is seen, and a limit that no longer works fails the test."""

import asyncio

import pytest

from tests.support import cut_off_work

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_a_limit_cuts_it_off():
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(cut_off_work.until_cut_off(), 0.01)


async def test_without_a_limit_that_works_it_fails_instead_of_hanging(monkeypatch):
    monkeypatch.setattr(cut_off_work, "_LIMIT_IS_BROKEN_S", 0.01)
    with pytest.raises(AssertionError, match="nothing cut this off"):
        await cut_off_work.until_cut_off()
