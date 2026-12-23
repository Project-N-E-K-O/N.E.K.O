"""Only synthetic startup snapshots. No service, persistence or live session required."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime.composition import backfill_startup_character_uids
from main_logic.role_runtime.runtime import get_runtime


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def profile(letter):
    return {"_reserved": {"character_uid": letter * 32}}


def snapshot(name, *, active=False):
    return SimpleNamespace(
        lanlan_name=name,
        character_basic_config={"A": {}, "B": profile("b")},
        is_active=active,
        session=object(),
    )


def config(profiles, written=True):
    return SimpleNamespace(
        abackfill_character_uids=AsyncMock(return_value=written),
        aget_character_data=AsyncMock(return_value=(None, None, None, profiles, None, None, None, None, None)),
    )


@pytest.mark.parametrize("active", [True, False])
async def test_backfill_attaches_missing_role_without_replacing_a_manager(monkeypatch, active):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    a, b = snapshot("A", active=active), snapshot("B")
    managers = {"A": a, "B": b}
    a.character_basic_config["A"] = {"_reserved": {"local": "live"}}
    prior, session = a.character_basic_config, a.session
    assert get_runtime(a) is None
    retained = get_runtime(b)
    settings = config({"A": profile("a"), "B": profile("b")})

    await backfill_startup_character_uids(settings, managers.items)

    assert a._role_runtime is get_runtime(a) and a._role_runtime is not None
    assert get_runtime(a).kernel.role_id == "a" * 32
    assert get_runtime(b) is retained
    assert a.session is session and managers["A"] is a
    assert prior["A"] == {"_reserved": {"local": "live"}}
    assert a.character_basic_config["A"]["_reserved"]["local"] == "live"
    settings.abackfill_character_uids.assert_awaited_once()
    settings.aget_character_data.assert_awaited_once()


@pytest.mark.parametrize("enabled,written", [(False, True), (True, False)])
async def test_startup_does_not_refresh_without_both_conditions(monkeypatch, enabled, written):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1" if enabled else "0")
    a = snapshot("A")
    settings = config({"A": profile("a")}, written)
    await backfill_startup_character_uids(settings, {"A": a}.items)
    settings.abackfill_character_uids.assert_awaited_once()
    settings.aget_character_data.assert_not_awaited()
    assert not hasattr(a, "_role_runtime")
    assert a.character_basic_config["A"] == {}


@pytest.mark.parametrize("record", [{}, profile("b")])
async def test_bad_post_backfill_snapshot_cannot_attach(monkeypatch, record):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    a = snapshot("A")
    a.character_basic_config["B"] = {}
    settings = config({"A": record, "B": profile("b")})
    await backfill_startup_character_uids(settings, {"A": a}.items)
    assert get_runtime(a) is None
    assert not hasattr(a, "_role_runtime")
    assert a.character_basic_config["A"] == {}


async def test_existing_id_and_role_changed_during_refresh_are_not_replaced(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    existing, replaced = snapshot("B"), snapshot("A")
    managers = {"A": replaced, "B": existing}
    settings = config({"A": profile("a"), "B": profile("c")})

    async def reload():
        managers["A"] = snapshot("A")
        return settings.aget_character_data.return_value

    settings.aget_character_data.side_effect = reload
    await backfill_startup_character_uids(settings, managers.items)
    assert existing.character_basic_config["B"] == profile("b")
    assert not hasattr(existing, "_role_runtime")
    assert get_runtime(replaced) is None and get_runtime(managers["A"]) is None
