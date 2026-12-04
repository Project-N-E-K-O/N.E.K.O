# -*- coding: utf-8 -*-
"""The pending -> confirmed gate against one explicit confirmation.

One confirmation adds exactly ``USER_CONFIRM_DELTA`` (1.0) and reinforcement
decays from the moment it is written, so the score the promotion pass reads is
already a hair under 1.0. ``EVIDENCE_CONFIRMED_THRESHOLD`` sits a little below
it: a reflection confirmed once from a zero score is confirmed when the pass
reads it within ``half_life * log2(1 / threshold)`` days of the signal (about
2.2), and not after. The promotion gate (``EVIDENCE_PROMOTED_THRESHOLD``) is a
separate constant this does not touch.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

MIXED = {"user": 2, "ai": 1}


def _mock_cm(tmpdir: str):
    cm = MagicMock()
    cm.memory_dir = tmpdir
    character = ("主人", "小天", {}, {}, {"human": "主人", "system": "SYS"}, {}, {}, {}, {})
    cm.aget_character_data = AsyncMock(return_value=character)
    cm.get_character_data = MagicMock(return_value=character)
    api = {"model": "fake-model", "base_url": "http://fake", "api_key": "sk-fake"}
    cm.get_model_api_config = MagicMock(return_value=api)
    cm.aget_model_api_config = AsyncMock(return_value=api)
    cm.get_config_value.return_value = False
    return cm


def _install(tmpdir: str):
    from memory.event_log import EventLog
    from memory.facts import FactStore
    from memory.persona import PersonaManager
    from memory.reflection import ReflectionEngine

    cm = _mock_cm(tmpdir)
    with patch("memory.event_log.get_config_manager", return_value=cm), \
         patch("memory.facts.get_config_manager", return_value=cm), \
         patch("memory.persona.manager.get_config_manager", return_value=cm), \
         patch("memory.reflection.manager.get_config_manager", return_value=cm):
        event_log = EventLog()
        event_log._config_manager = cm
        fs = FactStore()
        fs._config_manager = cm
        pm = PersonaManager(event_log=event_log)
        pm._config_manager = cm
        engine = ReflectionEngine(fs, pm, event_log=event_log)
        engine._config_manager = cm
    return engine


def _reflection(rid: str, *, rein: float, signal_at: datetime | None,
                status: str = "pending", confirms: int = 0,
                user_facts: int = 0) -> dict:
    created = (signal_at or datetime.now()) - timedelta(days=1)
    return {
        "id": rid, "text": f"主人喜欢{rid}", "entity": "master", "status": status,
        "source_fact_ids": [], "created_at": created.isoformat(),
        "feedback": None, "next_eligible_at": created.isoformat(),
        "reinforcement": rein, "disputation": 0.0,
        "rein_last_signal_at": signal_at.isoformat() if signal_at else None,
        "disp_last_signal_at": None,
        "sub_zero_days": 0, "sub_zero_last_increment_date": None,
        "user_fact_reinforce_count": user_facts,
        "user_confirm_count": confirms,
        "fact_source_counts": dict(MIXED),
        "absorbed_into": None,
        "last_promote_attempt_at": None, "promote_attempt_count": 0,
        "promote_blocked_reason": None,
        "recent_mentions": [], "suppress": False, "suppressed_at": None,
    }


def _window_days() -> float:
    """How long a score of 1.0 stays at or above the confirmed threshold."""
    from config import EVIDENCE_CONFIRMED_THRESHOLD, EVIDENCE_REIN_HALF_LIFE_DAYS

    return EVIDENCE_REIN_HALF_LIFE_DAYS * math.log2(1.0 / EVIDENCE_CONFIRMED_THRESHOLD)


def _pass_at(moment: datetime):
    """Run the promotion pass as if the clock read ``moment``."""

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment if tz is None else moment.replace(tzinfo=tz)

    return patch("memory.reflection.promotion.datetime", _Clock)


async def _statuses(engine) -> dict[str, str]:
    return {r["id"]: r["status"] for r in await engine._aload_reflections_full("小天")}


def test_threshold_values():
    """The confirmed gate sits below one confirmation; the promotion gate is unchanged."""
    from config import (
        EVIDENCE_CONFIRMED_THRESHOLD,
        EVIDENCE_PROMOTED_THRESHOLD,
        USER_CONFIRM_DELTA,
    )

    assert EVIDENCE_CONFIRMED_THRESHOLD == 0.95
    assert EVIDENCE_CONFIRMED_THRESHOLD < USER_CONFIRM_DELTA
    assert EVIDENCE_PROMOTED_THRESHOLD == 2.0
    # About two days: the pass runs right after the feedback check and every
    # three minutes, so a confirmation is read long before the window closes.
    assert 2.0 < _window_days() < 2.5


@pytest.mark.asyncio
@pytest.mark.parametrize("delay", [timedelta(milliseconds=5), timedelta(seconds=180)])
async def test_confirm_signal_then_the_next_pass_confirms(tmp_path, delay):
    """The production order: the feedback signal is written, then a pass reads
    the reflection a moment later (post_turn) or at the next three-minute tick."""
    from config import USER_CONFIRM_DELTA

    engine = _install(str(tmp_path))
    await engine.asave_reflections("小天", [_reflection("r1", rein=0.0, signal_at=None)])
    await engine.aapply_signal("小天", "r1", {"reinforcement": USER_CONFIRM_DELTA},
                               source="user_confirm")
    [row] = await engine._aload_reflections_full("小天")
    assert row["reinforcement"] == pytest.approx(1.0)
    assert row["user_confirm_count"] == 1
    assert row["status"] == "pending"
    signal_at = datetime.fromisoformat(row["rein_last_signal_at"])

    with _pass_at(signal_at + delay):
        await engine.aauto_promote_stale("小天")
    [row] = await engine._aload_reflections_full("小天")
    assert row["status"] == "confirmed"
    assert row["confirmed_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize("age", [
    timedelta(microseconds=1),
    timedelta(seconds=180),
    timedelta(hours=8),
    timedelta(days=2),
])
async def test_one_confirmation_counts_within_the_window(tmp_path, age):
    engine = _install(str(tmp_path))
    now = datetime.now()
    await engine.asave_reflections("小天", [
        _reflection("r1", rein=1.0, signal_at=now - age, confirms=1),
    ])
    with _pass_at(now):
        await engine.aauto_promote_stale("小天")
    assert (await _statuses(engine))["r1"] == "confirmed"


@pytest.mark.asyncio
async def test_window_edges(tmp_path):
    """Read just inside the window: confirmed. Just outside: stays pending."""
    engine = _install(str(tmp_path))
    now = datetime.now()
    window = timedelta(days=_window_days())
    await engine.asave_reflections("小天", [
        _reflection("inside", rein=1.0, signal_at=now - window + timedelta(minutes=5), confirms=1),
        _reflection("outside", rein=1.0, signal_at=now - window - timedelta(minutes=5), confirms=1),
        _reflection("late", rein=1.0, signal_at=now - timedelta(days=3), confirms=1),
    ])
    with _pass_at(now):
        await engine.aauto_promote_stale("小天")
    assert await _statuses(engine) == {
        "inside": "confirmed", "outside": "pending", "late": "pending",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("offset, expected", [
    (timedelta(minutes=-5), "confirmed"),
    (timedelta(minutes=5), "pending"),
])
async def test_two_indirect_reinforcements_reach_the_same_score(tmp_path, offset, expected):
    """Two user_fact reinforcements of 0.5 add up to 1.0 however far apart they
    came (a signal adds to the stored value and restarts the decay clock), and
    then count within the same window as one confirmation."""
    from config import USER_FACT_REINFORCE_DELTA
    from memory.evidence import compute_evidence_snapshot

    t0 = datetime(2027, 3, 1, 12, 0)
    entry = _reflection("r", rein=0.0, signal_at=None)
    for at in (t0, t0 + timedelta(days=10)):
        entry.update(compute_evidence_snapshot(
            entry, {"reinforcement": USER_FACT_REINFORCE_DELTA}, at.isoformat(), "user_fact",
        ))
    assert entry["reinforcement"] == pytest.approx(1.0)
    assert entry["user_fact_reinforce_count"] == 2
    last = datetime.fromisoformat(entry["rein_last_signal_at"])

    engine = _install(str(tmp_path))
    await engine.asave_reflections("小天", [entry])
    with _pass_at(last + timedelta(days=_window_days()) + offset):
        await engine.aauto_promote_stale("小天")
    assert (await _statuses(engine))["r"] == expected


def test_sync_pass_uses_the_same_gate(tmp_path):
    """The deprecated sync twin (tests / CLI) reads the same constant."""
    engine = _install(str(tmp_path))
    now = datetime.now()
    engine.save_reflections("小天", [
        _reflection("tick", rein=1.0, signal_at=now - timedelta(seconds=180), confirms=1),
        _reflection("late", rein=1.0, signal_at=now - timedelta(days=3), confirms=1),
    ])
    with _pass_at(now):
        engine.auto_promote_stale("小天")
    status = {r["id"]: r["status"] for r in engine.load_reflections("小天")}
    assert status == {"tick": "confirmed", "late": "pending"}


@pytest.mark.asyncio
async def test_exactly_at_the_threshold_confirms(tmp_path):
    """The gate is "not below": a score read at exactly the threshold passes."""
    from config import EVIDENCE_CONFIRMED_THRESHOLD

    engine = _install(str(tmp_path))
    now = datetime.now()
    await engine.asave_reflections("小天", [
        _reflection("exact", rein=EVIDENCE_CONFIRMED_THRESHOLD, signal_at=now, confirms=1),
    ])
    with _pass_at(now):
        await engine.aauto_promote_stale("小天")
    assert (await _statuses(engine))["exact"] == "confirmed"


@pytest.mark.asyncio
async def test_below_one_confirmation_stays_pending(tmp_path):
    """Scores the feedback check can give without a confirmation stay pending."""
    engine = _install(str(tmp_path))
    now = datetime.now()
    await engine.asave_reflections("小天", [
        # Highest head start plus nothing else.
        _reflection("seed", rein=0.8, signal_at=now),
        # Head start 0.6 plus one "engaged" reply.
        _reflection("engaged", rein=0.9, signal_at=now),
        _reflection("near", rein=0.94, signal_at=now),
    ])
    with _pass_at(now):
        await engine.aauto_promote_stale("小天")
    assert set((await _statuses(engine)).values()) == {"pending"}


@pytest.mark.asyncio
async def test_confirmed_reflection_is_not_moved_back_when_it_decays(tmp_path):
    engine = _install(str(tmp_path))
    now = datetime.now()
    await engine.asave_reflections("小天", [
        _reflection("old", rein=1.0, signal_at=now - timedelta(days=60),
                    status="confirmed", confirms=1),
    ])
    with _pass_at(now):
        await engine.aauto_promote_stale("小天")
    assert (await _statuses(engine))["old"] == "confirmed"


@pytest.mark.asyncio
async def test_promotion_gate_is_untouched(tmp_path):
    """Confirmed reflections enter merge-on-promote at 2.0, not at the lower
    confirmed gate: a score of exactly 2.0 read a moment later still waits."""
    engine = _install(str(tmp_path))
    now = datetime.now()
    await engine.asave_reflections("小天", [
        _reflection("two", rein=2.0, signal_at=now - timedelta(seconds=180),
                    status="confirmed", confirms=1, user_facts=2),
        _reflection("over", rein=2.2, signal_at=now - timedelta(seconds=180),
                    status="confirmed", confirms=1, user_facts=2),
    ])
    promote = AsyncMock(return_value="promote_fresh")
    with patch.object(engine, "_apromote_with_merge", promote), _pass_at(now):
        await engine._aauto_promote_score_driven("小天")
    assert [call.args[1]["id"] for call in promote.await_args_list] == ["over"]


def test_derived_tier_boundary():
    from memory.evidence import derive_status

    now = datetime(2027, 3, 1, 12, 0)

    def _at(score: float) -> dict:
        return {"reinforcement": score, "disputation": 0.0,
                "rein_last_signal_at": now.isoformat(), "disp_last_signal_at": None}

    assert derive_status(_at(0.94), now) == "pending"
    assert derive_status(_at(0.95), now) == "confirmed"
    # One confirmation from zero, read three minutes later.
    one_later = _at(1.0)
    assert derive_status(one_later, now + timedelta(seconds=180)) == "confirmed"
    assert derive_status(_at(1.99), now) == "confirmed"
    assert derive_status(_at(2.0), now) == "promoted"
