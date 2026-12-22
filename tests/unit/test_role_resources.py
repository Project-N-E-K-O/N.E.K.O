"""Cross-role checks at the shared background model boundary."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from main_logic.role_runtime import resources
from main_logic.role_runtime.resources import InferenceBudget


def test_independent_role_and_process_caps():
    pool = InferenceBudget(deliberations=2, role_limits={"deliberation": 1})
    for uid, expected in (("a", True), ("a", False), ("b", True), ("c", False)):
        with pool.attempt(uid, "deliberation") as ok:
            assert ok is expected
    assert pool.snapshot("a")["deliberation"]["limited"] == 1
    assert pool.snapshot()["deliberation"]["limited"] == 2


@pytest.mark.parametrize("limit, second", [(2, "admitted"), (1, "budget")])
def test_explicit_handoffs_consume_both_claims_even_if_last_credit_was_taken(limit, second):
    pool = InferenceBudget(max_concurrent=2, deliberations=limit)
    gate = Barrier(2, timeout=5)
    for role in "ab":
        pool.contend("q-" + role, role)

    def dispatch(role):
        with pool.admission(role, "deliberation", contender_id="q-" + role) as decision:
            gate.wait()
            return decision

    with ThreadPoolExecutor(2) as threads:
        assert sorted(threads.map(dispatch, "ab")) == ["admitted", second]
    assert not pool._contenders and not pool._yielding
    row = pool.snapshot()["deliberation"]
    assert (row["active"], row["attempts"], row["limited"]) == (0, limit, 2 - limit)


def test_preparing_question_blocks_only_contested_deliberation_credits():
    pool = InferenceBudget(deliberations=3, role_limits={"deliberation": 1})
    withdraw = pool.contend("question", "alice")
    try:
        with pool.attempt("alice", "deliberation") as same:
            assert not same
        with pool.attempt("bob", "deliberation") as other:
            assert other
        # Bob is out of local credits and cannot hold any of the remainder.
        exhausted = pool.contend("spent", "bob")
        try:
            with pool.attempt("carol", "deliberation") as spare:
                assert spare
            with pool.attempt("dave", "deliberation") as final:
                assert not final
        finally:
            exhausted()
    finally:
        withdraw()
    with pool.attempt("alice", "deliberation") as final:
        assert final
    assert pool.snapshot()["deliberation"]["rolling"] == 3


@pytest.mark.parametrize("peers,credits", [(("a", "a"), 2), (("a", "b"), 1)])
def test_preparing_questions_preserve_uncontested_spare_capacity(peers, credits):
    pool = InferenceBudget(max_concurrent=2, deliberations=credits)
    withdraw = [pool.contend(str(i), peer) for i, peer in enumerate(peers)]
    try:
        assert pool.preflight_external("other", "proactive") == "available"
        with pool.attempt("other", "proactive") as spare:
            assert spare
            assert pool.preflight_external("third", "proactive") == "busy"
            with pool.admission("a", "deliberation", explicit=True) as first:
                assert first == "admitted"
    finally:
        for release in withdraw:
            release()


def test_disabled_local_judgment_cannot_reserve_an_ordinary_slot():
    pool = InferenceBudget(max_concurrent=1, deliberations=2, role_limits={"deliberation": 0})
    withdraw = pool.contend("disabled", "a")
    try:
        assert pool.preflight_external("other", "proactive") == "available"
        with pool.attempt("other", "proactive") as spare:
            assert spare
    finally:
        withdraw()


def test_hourly_window_only_debits_judgment_and_forgets_idle_roles():
    now = 0
    pool = InferenceBudget(clock=lambda: now, deliberations=1)
    with pool.attempt("a", "deliberation") as ok:
        assert ok
    for i in range(32):
        with pool.attempt(str(i), "proactive") as ok:
            assert ok
    assert set(pool._roles) == {"a"}
    now = 3599
    assert pool.preflight_deliberation("b", explicit=True, available=lambda: True) == "budget"
    now = 3600
    assert pool.preflight_deliberation("b", explicit=True, available=lambda: True) == "available"
    assert not pool._roles
    assert pool.snapshot()["proactive"]["rolling"] is None
    assert pool.snapshot()["deliberation"]["attempts"] == 1


@pytest.mark.parametrize("kind", ["proactive", "watch_live", "research"])
def test_role_counters_survive_idle_slots_without_extending_admission_state(kind):
    now = 0
    pool = InferenceBudget(clock=lambda: now)
    for timestamp in (0, resources.WINDOW_SECONDS - 1):
        now = timestamp
        with pool.attempt("A", kind) as admitted:
            assert admitted
            pool.record_usage("A", kind, input_tokens=11, output_tokens=6, cached_tokens=4)
        assert not pool._roles
    now += 2
    assert pool.snapshot("A")[kind] == pool.snapshot()[kind]
    assert pool.snapshot("A")[kind]["usage_reports"] == 2
    assert pool.snapshot("B")[kind]["attempts"] == 0
    # Unrelated judgment activity must neither retain nor reset this row.
    with pool.attempt("A", "deliberation") as admitted:
        assert admitted and pool.snapshot("A")[kind]["input_tokens"] == 22
        now += resources.WINDOW_SECONDS - 2
        assert pool.snapshot("A")[kind]["input_tokens"] == 0
        assert pool.snapshot("A")["deliberation"]["active"] == 1
    assert pool.snapshot()[kind]["input_tokens"] == 22


def test_recent_role_limit_does_not_evict_active_or_unrelated_turns(monkeypatch):
    monkeypatch.setattr(resources, "RECENT_ROLE_LIMIT", 1)
    pool = InferenceBudget()
    with pool.attempt("A", "research") as outer:
        assert outer
        with pool.attempt("A", "research") as inner:
            assert inner
            pool.record_usage("A", "research", input_tokens=4, output_tokens=1)
        for kind in ("watch_live", "research"):
            with pool.attempt("B", kind) as admitted:
                assert admitted
        assert pool.snapshot("A")["research"]["active"] == 1
    assert pool.snapshot("A")["research"]["attempts"] == 2
    assert pool.snapshot("A")["research"]["input_tokens"] == 4
    assert pool.snapshot("B")["research"]["attempts"] == 0
    assert pool.snapshot("B")["watch_live"]["attempts"] == 1
    assert pool.snapshot()["research"]["attempts"] == 3
    assert not pool._roles


@pytest.mark.asyncio
async def test_cancel_and_failure_do_not_leak_a_slot_or_charge_a_denied_call():
    pool = InferenceBudget(max_concurrent=1)
    entered = asyncio.Event()

    async def wait():
        with pool.attempt("a", "proactive") as ok:
            assert ok
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(wait())
    await entered.wait()
    with pool.admission("b", "deliberation", explicit=True) as result:
        assert result == "busy"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pool.admission("b", "deliberation", explicit=True, spend=lambda: False) as result:
        assert result == "budget"

    def time_out_after_admission():
        with pool.admission("b", "deliberation", explicit=True) as result:
            assert result == "admitted"
            raise TimeoutError

    pytest.raises(TimeoutError, time_out_after_admission)
    report = pool.diagnostics()
    assert (report["active"], report["peak_active"]) == (0, 1)
    assert report["classes"]["proactive"]["cancelled"] == 1
    row = report["classes"]["deliberation"]
    assert (row["attempts"], row["rolling"], row["busy"], row["local_refused"], row["failed"]) == (1, 1, 1, 1, 1)


@pytest.mark.parametrize("usage, expected", [
    ({"input_tokens": 4, "output_tokens": 2, "cache_read_input_tokens": 7,
      "cache_creation_input_tokens": 1}, (12, 2, 7, 1)),
    ({"prompt_tokens": 12, "input_tokens": 4, "completion_tokens": 2,
      "cache_read_input_tokens": 7, "cache_creation_input_tokens": 1}, (12, 2, 7, 1)),
    ({"input_tokens": 4, "output_tokens": 0, "input_tokens_details": {"cached_tokens": 0}}, (4, 0, 0, None)),
    ({"input_tokens": 4, "output_tokens": 0, "cache_read_input_tokens": -1}, None),
    ({"prompt_tokens": True, "completion_tokens": 0}, None),
    ({"prompt_tokens": 5}, None),
])
def test_usage_requires_reported_totals_and_counts_input_cache_once(usage, expected):
    from utils.token_tracker.receipts import reported_token_counts

    assert reported_token_counts(usage) == expected
