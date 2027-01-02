"""Exercise the installed studio's admission and retirement at the work command."""

from functools import partial

import pytest

from main_logic.hobby_ledger import HobbyLedger
from main_logic.role_runtime import runtime
from main_logic.role_runtime.install_game import _GAME
from main_logic.role_runtime.sessions import SessionKernel
from tests.unit.test_installed_life import desk  # noqa: F401
from tests.unit.test_installed_work import _say

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


async def test_foreground_and_existing_work_keep_their_slots_on_open_and_resume(desk, monkeypatch):
    open_role, _, now, _ = desk
    monkeypatch.setattr(runtime, "SessionKernel", partial(SessionKernel, max_active=2, clock=lambda: now[0]))
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity, create=False)
    try:
        with _GAME.work(owner, preemptible=True) as game:
            _say(owner, "/neko work")
            await studio.settle()
            assert not ledger.path.exists()
            assert studio.desk.mode == "work" and not studio.working
            assert owner.kernel.query(game).status == owner.kernel.query(owner.root).status == "active"

        now[0] = 300
        _say(owner, "/neko work")
        await studio.settle()
        assert studio.working and ledger.read().seconds == 0
        now[0] += 12
        _say(owner, "/neko leisure")
        await studio.settle()
        original = ledger.read()
        assert original.seconds == 12
        with owner.kernel.scoped_fork(owner.root, "commitment", priority=70) as promised:
            _say(owner, "/neko work")
            await studio.settle()
            assert not studio.working and ledger.read() == original
            assert owner.kernel.query(promised).status == owner.kernel.query(owner.root).status == "active"
        now[0] += 900
        _say(owner, "/neko work")
        await studio.settle()
        assert studio.working and ledger.read() == original
        now[0] += 10
    finally:
        await owner.aclose()
    assert not owner.kernel.list_sessions()
    settled = ledger.read()
    assert settled.id == original.id and settled.seconds == 22


@pytest.mark.parametrize("invalidate", ["pause", "cancel"])
@pytest.mark.parametrize("save", [False, True], ids=["retire", "heartbeat"])
async def test_external_stop_cannot_revive_a_clock_or_credit_unconfirmed_time(desk, invalidate, save):
    open_role, _, now, _ = desk
    owner, studio = open_role()
    ledger = HobbyLedger(*studio.identity, create=False)
    try:
        _say(owner, "/neko work")
        await studio.settle()
        now[0] = 90
        studio._timer.cancel()
        studio._save()
        await studio.settle()
        original = ledger.read()
        assert original.seconds == 90
        getattr(owner.kernel, invalidate)(studio.session._handle)
        now[0] += 90
        if save:
            studio._timer.cancel()
            studio._save()
            await studio.settle()
            assert not studio.working and studio._timer is None
            _say(owner, "/neko work")
            await studio.settle()
            assert not studio.working and ledger.read() == original
            now[0] += 90
    finally:
        await owner.aclose()
    assert not owner.kernel.list_sessions()
    assert ledger.read() == original
