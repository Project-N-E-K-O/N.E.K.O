# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for Group 7 memory hardening (P-12 / F-15 / F-17).

Covers:
1. ``memory/thinking_llm.py``: 400/422 + response-fallback ``output_cap_rejected``,
   bounded single transient retry on 429/5xx and connection errors, ``Retry-After``
   parsing (numeric and HTTP-date, strictly capped), monotonic deadline budget
   enforcement against ``MEMORY_LLM_HARD_TIMEOUT_SECONDS``, and never retrying
   timeouts or deterministic 4xx errors.
2. ``memory/timeindex.py``: per-character ``_get_engine_lock`` held across engine
   lookup and SQLite query lifetime in all six hardened methods so concurrent
   ``dispose_engine`` waits for in-flight reads/writes without deadlock.
3. ``memory/facts/recheck_manual.py``: defensive handling of non-dict dirty rows
   in ``facts.json`` across unabsorbed queries, absorption/signal checkpoints,
   and legacy v1 -> v2 recheck.
4. ``memory/facts/write_pipeline.py``: private fact plaintext redacted from
   ``logger.debug``, and ``False`` return from ``aindex_fact`` logged as a
   metadata-only warning instead of being silently swallowed.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import json
import os
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2 as httpx
import pytest
from sqlalchemy import create_engine, text

from tests.fake_clock import patch_module_clock
from tests.support.cut_off_work import until_cut_off


def _api_config(
    model: str = "qwen3.8-flash",
    base_url: str = "https://llm.example.com/v1",
) -> dict:
    return {
        "model": model,
        "base_url": base_url,
        "api_key": "sk-test",
        "provider_type": "openai",
    }


def _response(content: str = '{"ok": true}', **metadata):
    return SimpleNamespace(content=content, response_metadata=metadata)


def _fake_llm(result, *, events: list[str] | None = None, tag: str = "llm"):
    llm = MagicMock()

    async def _ainvoke(*_args, **_kwargs):
        if events is not None:
            events.append(f"invoke:{tag}")
        if isinstance(result, BaseException):
            raise result
        return result

    async def _aclose():
        if events is not None:
            events.append(f"close:{tag}")

    llm.ainvoke = _ainvoke
    llm.aclose = _aclose
    return llm


class _StatusError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response_status: int | None = None,
        headers: dict[str, str] | None = None,
    ):
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code
        if response_status is not None or headers is not None:
            self.response = SimpleNamespace(
                status_code=response_status,
                headers=headers or {},
            )


class APIConnectionError(Exception):
    """SDK-like connection error stand-in for classification tests."""


class APITimeoutError(APIConnectionError):
    """SDK-like timeout error subclassing APIConnectionError."""


# ── P-12: memory/thinking_llm.py ────────────────────────────────────


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (_StatusError("max_tokens must be <= 4096", status_code=400), True),
        (_StatusError("max_completion_tokens exceeded", status_code=422), True),
        (_StatusError("max_output_tokens too large", response_status=400), True),
        (_StatusError("max_tokens limit exceeded", response_status=422), True),
        (_StatusError("invalid schema", status_code=422), False),
        (_StatusError("max_tokens rate limited", status_code=429), False),
        (_StatusError("max_tokens upstream error", status_code=503), False),
        (_StatusError("max_tokens bool status", status_code=True), False),  # type: ignore[arg-type]
    ],
)
def test_output_cap_rejected_handles_400_422_and_response_fallback(exc, expected):
    from memory.thinking_llm import output_cap_rejected

    assert output_cap_rejected(exc) is expected


@pytest.mark.asyncio
async def test_ainvoke_thinking_steps_down_on_422_via_response_status():
    from config import LLM_OUTPUT_GUARD_MAX_TOKENS, MEMORY_THINKING_OUTPUT_MAX_TOKENS
    from memory.thinking_llm import ainvoke_thinking

    cap_err = _StatusError("max_completion_tokens must be <= 4096", response_status=422)
    ok_resp = _response()
    with patch(
        "utils.llm_client.create_chat_llm",
        side_effect=[_fake_llm(cap_err), _fake_llm(ok_resp)],
    ) as factory:
        got, cap = await ainvoke_thinking(_api_config(), "prompt", timeout=60, call_label="t")

    assert got is ok_resp
    assert cap == LLM_OUTPUT_GUARD_MAX_TOKENS
    assert [c.kwargs["max_completion_tokens"] for c in factory.call_args_list] == [
        MEMORY_THINKING_OUTPUT_MAX_TOKENS,
        LLM_OUTPUT_GUARD_MAX_TOKENS,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [429, 500, 502, 503, 504, 529])
async def test_ainvoke_thinking_retries_once_on_transient_status_codes(
    monkeypatch, status_code,
):
    from memory import thinking_llm

    sleeps: list[float] = []

    async def fake_sleep(delay: float):
        sleeps.append(delay)

    monkeypatch.setattr(thinking_llm.asyncio, "sleep", fake_sleep)
    err = _StatusError("upstream transient", response_status=status_code)
    ok_resp = _response()
    events: list[str] = []

    with patch(
        "utils.llm_client.create_chat_llm",
        side_effect=[_fake_llm(err, events=events, tag="1"), _fake_llm(ok_resp, events=events, tag="2")],
    ) as factory:
        got, _ = await thinking_llm.ainvoke_thinking(
            _api_config(), "SECRET_PROMPT_DO_NOT_LOG", timeout=60, call_label="retry-test",
        )

    assert got is ok_resp
    assert factory.call_count == 2
    assert len(sleeps) == 1
    assert 1.0 <= sleeps[0] <= 1.5
    # First client is closed before retry attempt starts.
    assert events == ["invoke:1", "close:1", "invoke:2", "close:2"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [
        httpx.ConnectError("connection refused"),
        httpx.RemoteProtocolError("server closed connection"),
        ConnectionResetError("peer reset"),
        APIConnectionError("sdk connection dropped"),
    ],
)
async def test_ainvoke_thinking_retries_once_on_transient_connection_errors(
    monkeypatch, exc,
):
    from memory import thinking_llm

    sleeps: list[float] = []

    async def fake_sleep(delay: float):
        sleeps.append(delay)

    monkeypatch.setattr(thinking_llm.asyncio, "sleep", fake_sleep)
    ok_resp = _response()

    with patch(
        "utils.llm_client.create_chat_llm",
        side_effect=[_fake_llm(exc), _fake_llm(ok_resp)],
    ) as factory:
        got, _ = await thinking_llm.ainvoke_thinking(
            _api_config(), "prompt", timeout=60, call_label="conn-retry",
        )

    assert got is ok_resp
    assert factory.call_count == 2
    assert len(sleeps) == 1


@pytest.mark.asyncio
async def test_ainvoke_thinking_retries_transient_at_most_once(monkeypatch):
    from memory import thinking_llm

    sleeps: list[float] = []

    async def fake_sleep(delay: float):
        sleeps.append(delay)

    monkeypatch.setattr(thinking_llm.asyncio, "sleep", fake_sleep)
    first = _StatusError("first 503", status_code=503)
    second = _StatusError("second 503", status_code=503)

    with patch(
        "utils.llm_client.create_chat_llm",
        side_effect=[_fake_llm(first), _fake_llm(second)],
    ) as factory:
        with pytest.raises(_StatusError, match="second 503"):
            await thinking_llm.ainvoke_thinking(
                _api_config(), "prompt", timeout=60, call_label="bounded-retry",
            )

    assert factory.call_count == 2
    assert len(sleeps) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [
        TimeoutError("stdlib timeout"),
        asyncio.TimeoutError("async timeout"),
        httpx.ReadTimeout("read timeout"),
        httpx.ConnectTimeout("connect timeout"),
        APITimeoutError("sdk timeout"),
        _StatusError("bad request", status_code=400),
        _StatusError("unauthorized", status_code=401),
        _StatusError("forbidden", status_code=403),
        _StatusError("not found", status_code=404),
        _StatusError("unprocessable", status_code=422),
    ],
)
async def test_ainvoke_thinking_never_retries_timeouts_or_deterministic_4xx(
    monkeypatch, exc,
):
    from memory import thinking_llm

    sleeps: list[float] = []

    async def fake_sleep(delay: float):
        sleeps.append(delay)

    monkeypatch.setattr(thinking_llm.asyncio, "sleep", fake_sleep)

    with patch(
        "utils.llm_client.create_chat_llm",
        return_value=_fake_llm(exc),
    ) as factory:
        with pytest.raises(type(exc)):
            await thinking_llm.ainvoke_thinking(
                _api_config(), "prompt", timeout=60, call_label="no-retry",
            )

    assert factory.call_count == 1
    assert sleeps == []


@pytest.mark.asyncio
async def test_ainvoke_thinking_never_retries_connection_error_caused_by_timeout(monkeypatch):
    from memory import thinking_llm

    wrapped = APIConnectionError("timed out underneath")
    wrapped.__cause__ = httpx.ReadTimeout("inner timeout")
    sleeps: list[float] = []

    async def fake_sleep(delay: float):
        sleeps.append(delay)

    monkeypatch.setattr(thinking_llm.asyncio, "sleep", fake_sleep)

    with patch("utils.llm_client.create_chat_llm", return_value=_fake_llm(wrapped)) as factory:
        with pytest.raises(APIConnectionError):
            await thinking_llm.ainvoke_thinking(
                _api_config(), "prompt", timeout=60, call_label="wrapped-timeout",
            )

    assert factory.call_count == 1
    assert sleeps == []


@pytest.mark.asyncio
async def test_ainvoke_thinking_enforces_wall_clock_timeout_and_closes_client():
    from memory import thinking_llm

    closed = False
    llm = MagicMock()

    async def _hang(_prompt):
        await until_cut_off()

    async def _close():
        nonlocal closed
        closed = True

    llm.ainvoke = AsyncMock(side_effect=_hang)
    llm.aclose = AsyncMock(side_effect=_close)

    with patch("utils.llm_client.create_chat_llm", return_value=llm) as factory:
        with pytest.raises(asyncio.TimeoutError):
            await thinking_llm.ainvoke_thinking(
                _api_config(), "prompt", timeout=0.05, call_label="wall-clock",
            )

    assert factory.call_count == 1
    assert closed is True


@pytest.mark.asyncio
async def test_ainvoke_thinking_honors_retry_after_numeric_http_date_and_cap(monkeypatch):
    from memory import thinking_llm

    monkeypatch.setattr(thinking_llm.random, "uniform", lambda _a, _b: 0.25)

    # 1) Numeric Retry-After + jitter.
    sleeps: list[float] = []

    async def fake_sleep(delay: float):
        sleeps.append(delay)

    monkeypatch.setattr(thinking_llm.asyncio, "sleep", fake_sleep)
    err_num = _StatusError("rate limited", response_status=429, headers={"Retry-After": "4"})
    with patch(
        "utils.llm_client.create_chat_llm",
        side_effect=[_fake_llm(err_num), _fake_llm(_response())],
    ):
        await thinking_llm.ainvoke_thinking(_api_config(), "prompt", timeout=60, call_label="ra-num")
    assert sleeps == [pytest.approx(4.25)]

    # 2) HTTP-date Retry-After.
    sleeps.clear()
    future_date = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=6), usegmt=True)
    err_date = _StatusError("rate limited", response_status=429, headers={"retry-after": future_date})
    with patch(
        "utils.llm_client.create_chat_llm",
        side_effect=[_fake_llm(err_date), _fake_llm(_response())],
    ):
        await thinking_llm.ainvoke_thinking(_api_config(), "prompt", timeout=60, call_label="ra-date")
    assert len(sleeps) == 1
    assert 4.0 <= sleeps[0] <= 7.5

    # 3) Excessive Retry-After is strictly capped.
    sleeps.clear()
    err_huge = _StatusError("rate limited", response_status=429, headers={"Retry-After": "3600"})
    with patch(
        "utils.llm_client.create_chat_llm",
        side_effect=[_fake_llm(err_huge), _fake_llm(_response())],
    ):
        await thinking_llm.ainvoke_thinking(_api_config(), "prompt", timeout=60, call_label="ra-cap")
    assert sleeps == [pytest.approx(thinking_llm._TRANSIENT_MAX_BACKOFF_SECONDS)]


@pytest.mark.asyncio
async def test_ainvoke_thinking_respects_deadline_and_hard_timeout_cap(monkeypatch):
    from config import MEMORY_LLM_HARD_TIMEOUT_SECONDS
    from memory import thinking_llm

    # Deterministic clock via patch_module_clock (never patches stdlib time.monotonic).
    clock = [1000.0]
    patch_module_clock(monkeypatch, thinking_llm, monotonic=lambda: clock[0])
    monkeypatch.setattr(thinking_llm.random, "uniform", lambda _a, _b: 0.0)

    sleeps: list[float] = []

    async def fake_sleep(delay: float):
        sleeps.append(delay)
        clock[0] += delay

    monkeypatch.setattr(thinking_llm.asyncio, "sleep", fake_sleep)

    # First call fails after 20s with Retry-After=5s; caller asked for 999s -> capped to hard limit.
    err = _StatusError("503", response_status=503, headers={"Retry-After": "5"})

    class _SlowFailLLM:
        async def ainvoke(self, _prompt):
            clock[0] += 20.0
            raise err

        async def aclose(self):
            return None

    with patch(
        "utils.llm_client.create_chat_llm",
        side_effect=[_SlowFailLLM(), _fake_llm(_response())],
    ) as factory:
        await thinking_llm.ainvoke_thinking(_api_config(), "prompt", timeout=999, call_label="cap-hard")

    assert sleeps == [pytest.approx(5.0)]
    assert factory.call_args_list[0].kwargs["timeout"] == MEMORY_LLM_HARD_TIMEOUT_SECONDS
    assert factory.call_args_list[1].kwargs["timeout"] == pytest.approx(
        MEMORY_LLM_HARD_TIMEOUT_SECONDS - 25.0,
    )

    # Tight budget: after 56s of a 60s timeout, remaining (4s) - delay (1s) < 5s -> skip without sleeping.
    sleeps.clear()
    clock[0] = 2000.0

    class _AlmostExhaustedLLM:
        async def ainvoke(self, _prompt):
            clock[0] += 56.0
            raise _StatusError("503", status_code=503)

        async def aclose(self):
            return None

    with patch(
        "utils.llm_client.create_chat_llm",
        return_value=_AlmostExhaustedLLM(),
    ) as factory:
        with pytest.raises(_StatusError):
            await thinking_llm.ainvoke_thinking(
                _api_config(), "prompt", timeout=60, call_label="tight-budget",
            )

    assert factory.call_count == 1
    assert sleeps == []


@pytest.mark.asyncio
async def test_ainvoke_thinking_cap_stepdown_honors_remaining_deadline(monkeypatch):
    """Cap step-down must pass exact sub-second remaining budget and re-raise when <= 0."""
    from config import LLM_OUTPUT_GUARD_MAX_TOKENS
    from memory import thinking_llm

    clock = [3000.0]
    patch_module_clock(monkeypatch, thinking_llm, monotonic=lambda: clock[0])

    cap_err = _StatusError("max_tokens must be <= 4096", status_code=400)

    # 1) Sub-second remaining budget (0.4s) is passed as-is without inflating to 1.0.
    class _SubSecondCapRejectLLM:
        async def ainvoke(self, _prompt):
            clock[0] += 9.6
            raise cap_err

        async def aclose(self):
            return None

    ok_resp = _response()
    with patch(
        "utils.llm_client.create_chat_llm",
        side_effect=[_SubSecondCapRejectLLM(), _fake_llm(ok_resp)],
    ) as factory:
        got, cap = await thinking_llm.ainvoke_thinking(
            _api_config(), "prompt", timeout=10.0, call_label="cap-subsec",
        )

    assert got is ok_resp
    assert cap == LLM_OUTPUT_GUARD_MAX_TOKENS
    assert factory.call_count == 2
    assert factory.call_args_list[1].kwargs["timeout"] == pytest.approx(0.4)

    # 2) Exhausted budget (<= 0s remaining) re-raises without building a fallback client.
    clock[0] = 4000.0

    class _ExhaustedCapRejectLLM:
        async def ainvoke(self, _prompt):
            clock[0] += 10.5
            raise cap_err

        async def aclose(self):
            return None

    with patch(
        "utils.llm_client.create_chat_llm",
        return_value=_ExhaustedCapRejectLLM(),
    ) as factory:
        with pytest.raises(_StatusError, match="max_tokens must be <= 4096"):
            await thinking_llm.ainvoke_thinking(
                _api_config(), "prompt", timeout=10.0, call_label="cap-exhausted",
            )

    assert factory.call_count == 1


# ── F-15 part 1: memory/timeindex.py per-character engine locking ───


def _build_timeindex(tmp_path):
    from memory import timeindex as ti_mod

    db_file = tmp_path / "cat" / "time_indexed.db"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{db_file}")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE time_indexed_original ("
                "session_id TEXT, message TEXT, timestamp DATETIME)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO time_indexed_original(session_id, message, timestamp) "
                "VALUES ('s1', '{\"type\":\"human\",\"data\":{\"content\":\"hello\"}}', "
                "'2026-11-01 10:00:00')"
            )
        )

    mgr = ti_mod.TimeIndexedMemory(recent_history_manager=None)
    mgr.engines["cat"] = engine
    mgr.db_paths["cat"] = str(db_file)
    mgr._engine_readonly_flags["cat"] = False
    mgr._writable_bootstrapped.add("cat")

    fake_cm = MagicMock()
    fake_cm.memory_dir = str(tmp_path)
    fake_cm.get_character_data.return_value = (
        "Alice", "cat", {}, {}, {"human": "Alice", "ai": "cat"}, {}, {}, {}, {},
    )
    return ti_mod, mgr, engine, fake_cm


@pytest.mark.parametrize(
    "op_name",
    [
        "retrieve_original_by_timeframe",
        "index_fact",
        "backfill_fact_index",
        "search_similar_facts",
        "delete_fact_from_index",
        "rebuild_fact_index",
    ],
)
def test_timeindex_six_methods_hold_engine_lock_against_concurrent_disposal(
    tmp_path, monkeypatch, op_name,
):
    """Concurrent dispose_engine must block until each of the six methods finishes."""
    ti_mod, mgr, engine, fake_cm = _build_timeindex(tmp_path)
    monkeypatch.setattr(ti_mod, "get_config_manager", lambda: fake_cm)
    monkeypatch.setattr(ti_mod, "assert_cloudsave_writable", lambda *_a, **_k: None)

    try:
        # Ensure FTS table exists ahead of time for read/delete paths.
        assert mgr.index_fact("cat", "seed_1", "Alice loves jasmine tea") is True

        # Re-entrancy check: holding the lock must not self-deadlock any method.
        with mgr._get_engine_lock("cat"):
            if op_name == "retrieve_original_by_timeframe":
                assert len(mgr.retrieve_original_by_timeframe("cat", "2026-01-01", "2026-12-31")) == 1
            elif op_name == "index_fact":
                assert mgr.index_fact("cat", "re_1", "Alice likes green tea") is True
            elif op_name == "backfill_fact_index":
                assert mgr.backfill_fact_index("cat", [("bf_re", "Alice reads novels")]) == 1
            elif op_name == "search_similar_facts":
                assert mgr.search_similar_facts("cat", "jasmine tea")
            elif op_name == "delete_fact_from_index":
                mgr.delete_fact_from_index("cat", "nonexistent_re")
            elif op_name == "rebuild_fact_index":
                assert mgr.rebuild_fact_index("cat", [{"id": "seed_1", "text": "Alice loves jasmine tea"}]) == 1

        entered = threading.Event()
        release = threading.Event()
        disposed = threading.Event()
        errors: list[Exception] = []
        result_box: list[object] = []

        orig_ensure = mgr._ensure_engine_exists

        def slow_ensure(name, db_path=None, readonly=False):
            ok = orig_ensure(name, db_path=db_path, readonly=readonly)
            # Stall AFTER engine lookup while inside the method's critical section
            # (before connect() executes) so an unlocked method would lose its engine.
            if not entered.is_set():
                entered.set()
                release.wait(2.0)
            return ok

        monkeypatch.setattr(mgr, "_ensure_engine_exists", slow_ensure)

        def worker():
            try:
                if op_name == "retrieve_original_by_timeframe":
                    result_box.append(
                        mgr.retrieve_original_by_timeframe("cat", "2026-01-01", "2026-12-31")
                    )
                elif op_name == "index_fact":
                    result_box.append(mgr.index_fact("cat", "f_conc", "Alice enjoys oolong tea"))
                elif op_name == "backfill_fact_index":
                    result_box.append(mgr.backfill_fact_index("cat", [("bf_conc", "Alice swims daily")]))
                elif op_name == "search_similar_facts":
                    result_box.append(mgr.search_similar_facts("cat", "jasmine tea"))
                elif op_name == "delete_fact_from_index":
                    mgr.delete_fact_from_index("cat", "seed_1")
                    result_box.append("deleted")
                elif op_name == "rebuild_fact_index":
                    result_box.append(
                        mgr.rebuild_fact_index("cat", [{"id": "rb_1", "text": "Alice likes cycling"}])
                    )
            except Exception as exc:  # noqa: BLE001 - captured for assertion
                errors.append(exc)

        def disposer():
            try:
                mgr.dispose_engine("cat")
            finally:
                disposed.set()

        t_work = threading.Thread(target=worker)
        t_disp = threading.Thread(target=disposer)
        t_work.start()
        assert entered.wait(2.0), f"{op_name} did not enter critical section"
        t_disp.start()
        # Disposal must remain blocked while worker holds _get_engine_lock("cat").
        assert not disposed.wait(0.15), f"dispose_engine ran concurrently with {op_name}"
        release.set()
        t_work.join(3.0)
        t_disp.join(3.0)

        assert not t_work.is_alive()
        assert not t_disp.is_alive()
        assert disposed.is_set()
        assert errors == [], f"{op_name} raised under concurrent disposal: {errors}"
        assert len(result_box) == 1
        if op_name == "retrieve_original_by_timeframe":
            assert len(result_box[0]) == 1  # type: ignore[arg-type]
        elif op_name == "index_fact":
            assert result_box[0] is True
        elif op_name == "backfill_fact_index":
            assert result_box[0] == 1
        elif op_name == "search_similar_facts":
            assert any(fid == "seed_1" for fid, _ in result_box[0])  # type: ignore[union-attr]
        elif op_name == "rebuild_fact_index":
            assert result_box[0] == 1
    finally:
        try:
            mgr.dispose_engine("cat")
        except Exception:
            # Best-effort engine cleanup after test teardown.
            pass
        engine.dispose()


# ── F-17 part 2: memory/facts/recheck_manual.py dirty rows ──────────


def _make_fact_store(tmp_path, *, time_indexed=None):
    from memory.facts import FactStore

    cm = MagicMock()
    cm.memory_dir = str(tmp_path)
    cm.load_root_state.return_value = {"mode": "normal"}
    character = ("Alice", "小天", {}, {}, {"human": "Alice", "ai": "小天", "system": "SYS"}, {}, {}, {}, {})
    cm.get_character_data.return_value = character
    cm.aget_character_data = AsyncMock(return_value=character)
    api = _api_config()
    cm.get_model_api_config.return_value = api
    cm.aget_model_api_config = AsyncMock(return_value=api)

    with patch("memory.facts.get_config_manager", return_value=cm):
        store = FactStore(time_indexed_memory=time_indexed)
    store._config_manager = cm
    return store, cm


def _write_facts_json(tmp_path, name: str, rows: list) -> str:
    char_dir = os.path.join(str(tmp_path), name)
    os.makedirs(char_dir, exist_ok=True)
    path = os.path.join(char_dir, "facts.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(rows, fh, ensure_ascii=False)
    return path


@pytest.mark.asyncio
async def test_save_facts_signal_merge_keeps_same_id_private_fact_pending(tmp_path):
    from memory.scopes import MemorySubject

    store, _ = _make_fact_store(tmp_path)
    private = dict(id="shared", text="Tea", entity="master", importance=7, signal_processed=False)
    group = dict(private, **MemorySubject.group_chat("qq", "42").as_entry_fields())
    path = _write_facts_json(tmp_path, "小天", [private, dict(group, signal_processed=True)])
    store._facts["小天"] = [private, group]
    await store.asave_facts("小天")

    with open(path, encoding="utf-8") as fh:
        assert [row["signal_processed"] for row in json.load(fh)] == [False, True]
    store._facts.clear()
    store._aload_signal_targets = AsyncMock(return_value=[{"id": "r1"}])
    store._allm_detect_signals = AsyncMock(return_value=[])
    assert await store.adetect_pending_signals("小天") == ([], ["shared"])
    store._allm_detect_signals.assert_awaited_once()


@pytest.mark.parametrize(("disk", "cached", "matches"), [
    ({"scope": ""}, {}, False),
    ({}, {"subject_kind": "", "subject_id": "", "scope": ""}, False),
    ({"entity": "neko"}, {"entity": "master"}, False),
    ({"id": True}, {"id": 1}, False),
    ({"id": 1}, {"id": 1.0}, False),
    ({"id": "1"}, {"id": 1}, False),
    ({}, {"entity": "master"}, True),
    ({"entity": "user"}, {"entity": "master"}, True),
    ({"entity": "ai"}, {"entity": "neko"}, True),
    ({}, {"entity": "neko"}, False),
])
def test_save_facts_signal_merge_uses_only_matching_identities(tmp_path, disk, cached, matches):
    store, _ = _make_fact_store(tmp_path)
    path = _write_facts_json(tmp_path, "小天", [{"id": "shared", "signal_processed": True, **disk}])
    store._facts["小天"] = [{"id": "shared", "signal_processed": False, **cached}]
    store.save_facts("小天")
    with open(path, encoding="utf-8") as fh:
        assert json.load(fh)[0]["signal_processed"] is matches


@pytest.mark.parametrize("other_source", ["user_observation", "ai_disclosure"])
def test_save_facts_signal_merge_reopens_only_the_upgraded_disclosure(tmp_path, other_source):
    from memory.scopes import MemorySubject

    store, _ = _make_fact_store(tmp_path)
    private = dict(id="shared", entity="master", source="ai_disclosure", signal_processed=True)
    group = dict(private, source=other_source, **MemorySubject.group_chat("qq", "42").as_entry_fields())
    path = _write_facts_json(tmp_path, "小天", [private, group])
    upgraded = dict(private, source="user_observation", signal_processed=False)
    upgraded[store._SIGNAL_RESET_PENDING] = True
    store._facts["小天"] = [upgraded, dict(group, signal_processed=False)]
    store.save_facts("小天")
    with open(path, encoding="utf-8") as fh:
        saved = json.load(fh)
    assert [row["signal_processed"] for row in saved] == [False, True]
    assert all(store._SIGNAL_RESET_PENDING not in row for row in saved)


def test_recheck_manual_sync_methods_survive_non_dict_dirty_rows(tmp_path):
    store, _cm = _make_fact_store(tmp_path)
    dirty_rows = [
        "corrupted-string-row",
        None,
        42,
        ["nested-list"],
        {"id": "f_bad_imp", "text": "dirty importance", "entity": "master", "importance": "high", "absorbed": False},
        {"id": "f_ok", "text": "Alice drinks matcha", "entity": "master", "importance": 8, "absorbed": False, "signal_processed": False},
        {"id": "f_neko", "text": "Neko likes yarn", "entity": "neko", "importance": 7, "absorbed": True},
    ]
    _write_facts_json(tmp_path, "小天", dirty_rows)

    unabsorbed = store.get_unabsorbed_facts("小天", min_importance=5)
    assert [f["id"] for f in unabsorbed] == ["f_ok"]

    master_facts = store.get_facts_by_entity("小天", "master")
    assert [f["id"] for f in master_facts] == ["f_bad_imp", "f_ok"]

    store.mark_absorbed("小天", ["f_ok"])
    reloaded = store.load_facts("小天")
    ok_row = next(f for f in reloaded if isinstance(f, dict) and f.get("id") == "f_ok")
    assert ok_row["absorbed"] is True

    store.mark_signal_processed("小天", ["f_ok"])
    reloaded2 = store.load_facts("小天")
    ok_row2 = next(f for f in reloaded2 if isinstance(f, dict) and f.get("id") == "f_ok")
    assert ok_row2["signal_processed"] is True


@pytest.mark.parametrize("flag", ["absorbed", "signal_processed", "synthesis_carried"])
@pytest.mark.parametrize("bad_id", [["f_ok"], {"id": "f_ok"}], ids=["list", "dict"])
@pytest.mark.parametrize("include_bad_targets", [False, True], ids=["disk", "disk-and-batch"])
def test_fact_markers_skip_unreadable_ids_and_persist_valid_rows(
    tmp_path, flag, bad_id, include_bad_targets,
):
    store, _cm = _make_fact_store(tmp_path)
    untouched = [
        {"id": bad_id, "text": "unhashable ID"},
        {"id": "", "text": "blank ID"},
        {"text": "missing ID"},
        {"id": "0", "text": "not the numeric ID"},
    ]
    targets = [{"id": "f_ok", flag: False}, {"id": 0, flag: False}]
    path = _write_facts_json(tmp_path, "小天", untouched + targets)
    ids = ["f_ok", 0]
    if include_bad_targets:
        # A batch built from the same file can contain those malformed IDs too.
        ids.extend([bad_id, "", None])

    if flag == "synthesis_carried":
        store.mark_synthesis_leftover("小天", ids, "ref_batch_a")
        expected = "ref_batch_a"
    else:
        getattr(store, f"mark_{flag}")("小天", ids)
        expected = True

    with open(path, encoding="utf-8") as fh:
        assert json.load(fh) == untouched + [{**row, flag: expected} for row in targets]


@pytest.mark.asyncio
async def test_arecheck_one_legacy_fact_survives_non_dict_dirty_rows(tmp_path, monkeypatch):
    from config import MEMORY_SCHEMA_VERSION_CURRENT

    store, _cm = _make_fact_store(tmp_path)
    dirty_rows = [
        "corrupted-head-row",
        None,
        123,
        {"id": "f_v1", "text": "Alice visited Kyoto yesterday", "entity": "master", "created_at": "2026-10-01T10:00:00"},
    ]
    _write_facts_json(tmp_path, "小天", dirty_rows)

    fake_llm = _fake_llm(_response('{"event_when": {"start": {"offset": -1, "unit": "day"}, "end": null}}'))
    monkeypatch.setattr("memory.organizer.allowed", lambda _name: True)
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=fake_llm)):
        migrated = await store.arecheck_one_legacy_fact("小天")

    assert migrated is True
    rows = store.load_facts("小天")
    v1_row = next(f for f in rows if isinstance(f, dict) and f.get("id") == "f_v1")
    assert v1_row["schema_version"] == MEMORY_SCHEMA_VERSION_CURRENT


# ── F-17 part 1 & F-15 part 2: memory/facts/write_pipeline.py ───────


@pytest.mark.asyncio
async def test_write_pipeline_redacts_private_fact_plaintext_and_warns_on_fts_false(tmp_path):
    from memory import facts as facts_facade

    secret_text = "PRIVATE_SECRET_FACT_XYZ_9876_NEVER_LOG_ME"
    fake_ti = MagicMock()
    fake_ti.aindex_fact = AsyncMock(return_value=False)
    fake_ti.asearch_similar_facts = AsyncMock(return_value=[])
    fake_ti.fts_index_needs_backfill = MagicMock(return_value=False)
    fake_ti.adelete_fact_from_index = AsyncMock()

    store, _cm = _make_fact_store(tmp_path, time_indexed=fake_ti)

    debug_msgs: list[str] = []
    info_msgs: list[str] = []
    warn_msgs: list[str] = []

    def _fmt(msg, *args):
        return msg % args if args else str(msg)

    with patch.object(facts_facade.logger, "debug", side_effect=lambda m, *a, **_k: debug_msgs.append(_fmt(m, *a))), \
         patch.object(facts_facade.logger, "info", side_effect=lambda m, *a, **_k: info_msgs.append(_fmt(m, *a))), \
         patch.object(facts_facade.logger, "warning", side_effect=lambda m, *a, **_k: warn_msgs.append(_fmt(m, *a))):
        persisted = await store._apersist_new_facts(
            "小天",
            [{"text": secret_text, "importance": 8, "entity": "master"}],
            default_source="user_observation",
            semantic_dedup=False,
        )

    assert len(persisted) == 1
    fact_id = persisted[0]["id"]
    all_logs = debug_msgs + info_msgs + warn_msgs
    assert all(secret_text not in line for line in all_logs), f"plaintext leaked into logs: {all_logs}"

    # Debug log includes metadata and length only.
    assert any(
        "[master/user_observation]" in line and f"len={len(secret_text)}" in line
        for line in debug_msgs
    ), debug_msgs

    # FTS aindex_fact returning False triggers structured warning without plaintext.
    assert any(
        fact_id in line and "master" in line and "小天" in line
        for line in warn_msgs
    ), warn_msgs

    # Verify aindex_fact returning True emits no FTS warning.
    warn_msgs.clear()
    fake_ti.aindex_fact = AsyncMock(return_value=True)
    with patch.object(facts_facade.logger, "warning", side_effect=lambda m, *a, **_k: warn_msgs.append(_fmt(m, *a))):
        persisted2 = await store._apersist_new_facts(
            "小天",
            [{"text": "ANOTHER_SECRET_FACT_OK_1234", "importance": 7, "entity": "neko"}],
            default_source="ai_disclosure",
            semantic_dedup=False,
        )
    assert len(persisted2) == 1
    assert warn_msgs == []


@pytest.mark.asyncio
async def test_write_pipeline_survives_dirty_non_dict_rows_in_existing_facts(tmp_path):
    """Dirty non-dict rows in facts.json must not break dedup lookups or get stripped."""
    import hashlib

    dup_text = "Alice loves espresso"
    dup_hash = hashlib.sha256(dup_text.encode()).hexdigest()[:16]
    dirty_rows = [
        None,
        "corrupted-string-row",
        {"id": ["unhashable-id"], "hash": ["unhashable-hash"], "text": "weird"},
        {
            "id": "f_existing",
            "text": dup_text,
            "hash": dup_hash,
            "entity": "master",
            "importance": 8,
            "source": "user_observation",
            "absorbed": True,
        },
    ]
    path = _write_facts_json(tmp_path, "小天", dirty_rows)
    store, _cm = _make_fact_store(tmp_path)

    persisted = await store._apersist_new_facts(
        "小天",
        [
            {"text": dup_text, "importance": 8, "entity": "master"},
            {"text": "Alice bikes to work", "importance": 7, "entity": "master"},
        ],
        default_source="user_observation",
        semantic_dedup=False,
    )

    assert [f["text"] for f in persisted] == ["Alice bikes to work"]
    with open(path, encoding="utf-8") as fh:
        saved = json.load(fh)
    # Dirty rows are preserved intact; valid existing row stayed deduplicated; new row appended.
    assert None in saved
    assert "corrupted-string-row" in saved
    saved_texts = [r["text"] for r in saved if isinstance(r, dict) and isinstance(r.get("text"), str)]
    assert saved_texts.count(dup_text) == 1
    assert "Alice bikes to work" in saved_texts
