"""Work that only a time limit ends: the limit is seen, and a limit that no longer works fails the test."""

import asyncio

import pytest

from tests.support import cut_off_work

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_a_limit_cuts_it_off():
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(cut_off_work.until_cut_off(), 0.01)


async def test_work_that_goes_on_after_its_limit_ends_when_let_go():
    let_go = asyncio.Event()
    work = asyncio.ensure_future(cut_off_work.until_let_go(let_go))
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(asyncio.shield(work), 0.01)
    let_go.set()
    await work


async def test_a_product_that_takes_any_error_for_a_timeout_does_not_hide_a_broken_limit(monkeypatch):
    monkeypatch.setattr(cut_off_work, "_LIMIT_IS_BROKEN_S", 0.01)

    async def product():
        try:
            await cut_off_work.until_cut_off()
        except Exception:
            return "failed"

    with pytest.raises(pytest.fail.Exception, match="the time limit the test is about did not work"):
        await asyncio.ensure_future(product())
