# -*- coding: utf-8 -*-
"""Unit tests for background summary failure alerts and read-only summary health."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2 as httpx
import pytest

from utils import memory_summary_alerts as alerts
from utils.llm_client import AIMessage, HumanMessage, SystemMessage, messages_to_dict

from tests.support.websocket_source_harness import read_websocket_source


ROOT = Path(__file__).resolve().parents[2]
LOCALES_DIR = ROOT / "static" / "locales"
LOCALE_FILES = ("en.json", "zh-CN.json", "zh-TW.json", "ja.json", "ko.json", "ru.json", "es.json", "pt.json")


class _StatusError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        body: object = None,
        code: str | None = None,
        err_type: str | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.body = body
        self.code = code
        self.type = err_type


class AuthenticationError(_StatusError):
    pass


class _StubLLM:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    async def ainvoke(self, _prompt: str, **_kwargs):
        self.calls += 1
        item = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        if isinstance(item, BaseException):
            raise item
        return SimpleNamespace(content=item)

    async def aclose(self) -> None:
        return None


def _make_recent_manager(tmp_path: Path, name: str = "Lan", *, api_config: dict | None = None):
    import memory.recent as recent_module

    recent_path = str(tmp_path / "recent.json")
    mgr = object.__new__(recent_module.CompressedRecentHistoryManager)
    cfg = MagicMock()
    data = (None, None, None, None, {}, None, None, None, {name: recent_path})
    cfg.get_character_data.return_value = data
    cfg.aget_character_data = AsyncMock(return_value=data)
    if api_config is not None:
        cfg.get_model_api_config.return_value = dict(api_config)
        cfg.aget_model_api_config = AsyncMock(return_value=dict(api_config))
    else:
        default_cfg = {
            "model": "qwen-max",
            "base_url": "https://example.invalid/v1",
            "api_key": "sk-secret-value-never-expose",
            "provider_type": "openai_compatible",
            "is_custom": False,
        }
        cfg.get_model_api_config.return_value = dict(default_cfg)
        cfg.aget_model_api_config = AsyncMock(return_value=dict(default_cfg))
    mgr._config_manager = cfg
    mgr.max_history_length = 4
    mgr.compress_threshold = 5
    mgr.log_file_path = {name: recent_path}
    mgr.name_mapping = {"human": "User", "ai": name, "system": "SYSTEM_MESSAGE"}
    mgr.user_histories = {name: []}
    mgr._aread_last_past_block_update_at = AsyncMock(return_value=None)
    mgr._awrite_last_past_block_update_at = AsyncMock(return_value=None)
    return mgr, recent_path


def _history(prefix: str, count: int = 6):
    return [
        HumanMessage(content=f"{prefix}-u{i}") if i % 2 == 0 else AIMessage(content=f"{prefix}-a{i}")
        for i in range(count)
    ]


# ---------------------------------------------------------------------------
# 1. Structured error classification in memory/recent.py & utils/memory_summary_alerts.py
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("exc", "expected_reason"),
    [
        (_StatusError("Unauthorized", status_code=401), alerts.REASON_AUTH_OR_QUOTA),
        (AuthenticationError("Missing API key", status_code=401), alerts.REASON_AUTH_OR_QUOTA),
        (_StatusError("Missing API key", status_code=401), alerts.REASON_AUTH_OR_QUOTA),
        (_StatusError("Forbidden", status_code=403), alerts.REASON_AUTH_OR_QUOTA),
        (
            _StatusError(
                "You exceeded your current quota, please check your plan and billing details",
                status_code=429,
                body={"error": {"code": "insufficient_quota"}},
            ),
            alerts.REASON_AUTH_OR_QUOTA,
        ),
        (
            _StatusError(
                "request rejected",
                status_code=400,
                body={"error": {"code": "Arrearage", "message": "account suspended"}},
            ),
            alerts.REASON_AUTH_OR_QUOTA,
        ),
        (
            _StatusError(
                "throttled",
                status_code=429,
                body={
                    "error": {
                        "code": "Throttling.AllocationQuota",
                        "message": "Free tier quota has been exhausted.",
                    }
                },
            ),
            alerts.REASON_AUTH_OR_QUOTA,
        ),
        (
            _StatusError("Free allocated quota exceeded", status_code=429),
            alerts.REASON_AUTH_OR_QUOTA,
        ),
        (_StatusError("Insufficient balance on account"), alerts.REASON_AUTH_OR_QUOTA),
        (_StatusError("Model not found", status_code=404), alerts.REASON_MODEL_OR_ENDPOINT),
        (
            RuntimeError("The api_key client option must be set either by passing api_key"),
            alerts.REASON_AUTH_OR_QUOTA,
        ),
        (RuntimeError("URL has no host"), alerts.REASON_MODEL_OR_ENDPOINT),
        (alerts.SummaryConfigError("missing memory model name"), alerts.REASON_MODEL_OR_ENDPOINT),
        (alerts.SummaryConfigError("missing memory model api_key"), alerts.REASON_AUTH_OR_QUOTA),
        (KeyError("api_key"), alerts.REASON_AUTH_OR_QUOTA),
        (KeyError("model"), alerts.REASON_MODEL_OR_ENDPOINT),
        (
            _StatusError(
                "This model's maximum context length is 128000 tokens",
                status_code=400,
                code="context_length_exceeded",
            ),
            alerts.REASON_INVALID_REQUEST,
        ),
        (
            _StatusError("Request rejected by content moderation filter", status_code=400),
            alerts.REASON_INVALID_REQUEST,
        ),
        (
            _StatusError("Unprocessable request payload", status_code=422),
            alerts.REASON_INVALID_REQUEST,
        ),
        (_StatusError("Rate limit reached", status_code=429), alerts.REASON_RATE_LIMIT_OR_NETWORK),
        (
            _StatusError(
                "Rate limit reached; check billing settings for higher limits",
                status_code=429,
                code="rate_limit_exceeded",
            ),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (
            _StatusError(
                "Rate limit reached; check billing settings for higher limits",
                status_code=429,
                body={
                    "error": {
                        "code": "rate_limit_exceeded",
                        "type": "requests",
                        "message": "Rate limit reached; check billing settings for higher limits",
                    }
                },
            ),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (
            _StatusError(
                "Throttled; check billing settings to raise QPS",
                status_code=429,
                body={"code": "Throttling.RateQuota"},
            ),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (
            _StatusError(
                "Quota exhausted",
                status_code=429,
                code="insufficient_quota",
                err_type="rate_limit_error",
            ),
            alerts.REASON_AUTH_OR_QUOTA,
        ),
        (
            _StatusError("billing service timed out", status_code=408),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (
            _StatusError("billing service temporarily unavailable", status_code=503),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (
            _StatusError("missing model backend overloaded", status_code=503),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (
            _StatusError("model_not_found in upstream cache", status_code=500),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (RuntimeError("no host available for upstream request"), alerts.REASON_RATE_LIMIT_OR_NETWORK),
        (httpx.ReadTimeout("timed out"), alerts.REASON_RATE_LIMIT_OR_NETWORK),
        (httpx.ConnectError("connection refused"), alerts.REASON_RATE_LIMIT_OR_NETWORK),
        (TimeoutError("deadline exceeded"), alerts.REASON_RATE_LIMIT_OR_NETWORK),
        (json.JSONDecodeError("Expecting value", "not-json", 0), alerts.REASON_INVALID_OUTPUT),
    ],
)
def test_classify_summary_exception_reason_codes(exc, expected_reason):
    assert alerts.classify_summary_exception(exc) == expected_reason


@pytest.mark.unit
def test_config_signature_changes_when_api_protocol_changes():
    base = {
        "provider_type": "custom",
        "api_protocol": "openai_compatible",
        "model": "claude-sonnet",
        "base_url": "https://proxy.example/v1",
        "api_key": "sk-1",
    }
    changed = {**base, "api_protocol": "anthropic"}
    assert alerts.compute_memory_config_signature(base) != alerts.compute_memory_config_signature(changed)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exc", "expected_reason", "expected_calls"),
    [
        (_StatusError("Unauthorized", status_code=401), alerts.REASON_AUTH_OR_QUOTA, 1),
        (_StatusError("Forbidden", status_code=403), alerts.REASON_AUTH_OR_QUOTA, 1),
        (_StatusError("Not Found", status_code=404), alerts.REASON_MODEL_OR_ENDPOINT, 1),
        (httpx.ReadTimeout("request timed out"), alerts.REASON_RATE_LIMIT_OR_NETWORK, 3),
        (_StatusError("Too many requests", status_code=429), alerts.REASON_RATE_LIMIT_OR_NETWORK, 3),
        (_StatusError("billing service temporarily unavailable", status_code=503), alerts.REASON_RATE_LIMIT_OR_NETWORK, 3),
        (_StatusError("missing model backend overloaded", status_code=503), alerts.REASON_RATE_LIMIT_OR_NETWORK, 3),
    ],
)
async def test_compress_history_classifies_llm_errors_and_keeps_3arg_compat(
    tmp_path, monkeypatch, exc, expected_reason, expected_calls,
):
    mgr, _ = _make_recent_manager(tmp_path)
    llm = _StubLLM([exc])
    mgr._get_llm = lambda: llm
    monkeypatch.setattr("memory.recent.asyncio.sleep", AsyncMock())

    # Legacy 3-positional-arg call works and exposes failure via contextvar + helper.
    with alerts.capture_summary_failure() as captured:
        result = await mgr.compress_history([HumanMessage(content="hi")], "Lan", False)

    assert result is None
    assert llm.calls == expected_calls
    assert captured["reason"] == expected_reason
    assert mgr.get_last_compress_failure("Lan")["reason"] == expected_reason

    # Explicit failure_out keyword also works.
    llm2 = _StubLLM([exc])
    mgr._get_llm = lambda: llm2
    failure_out: dict = {}
    result2 = await mgr.compress_history([HumanMessage(content="hi")], "Lan", False, failure_out=failure_out)
    assert result2 is None
    assert failure_out["reason"] == expected_reason


@pytest.mark.unit
@pytest.mark.asyncio
async def test_compress_history_classifies_openai_retry_error_types(tmp_path, monkeypatch):
    from utils.llm_client import openai_retry_error_types

    retry_cls = openai_retry_error_types()[0]

    class _FakeOpenAIRetryError(retry_cls):
        def __init__(self):
            Exception.__init__(self, "transient transport error")

    mgr, _ = _make_recent_manager(tmp_path)
    llm = _StubLLM([_FakeOpenAIRetryError()])
    mgr._get_llm = lambda: llm
    monkeypatch.setattr("memory.recent.asyncio.sleep", AsyncMock())

    failure_out: dict = {}
    result = await mgr.compress_history([HumanMessage(content="hi")], "Lan", failure_out=failure_out)
    assert result is None
    assert llm.calls == 3
    assert failure_out["reason"] == alerts.REASON_RATE_LIMIT_OR_NETWORK


@pytest.mark.unit
@pytest.mark.asyncio
async def test_compress_history_classifies_missing_config_as_model_or_endpoint(tmp_path):
    mgr, _ = _make_recent_manager(
        tmp_path,
        api_config={"model": "", "base_url": "", "api_key": "", "provider_type": "openai_compatible"},
    )
    failure_out: dict = {}
    result = await mgr.compress_history([HumanMessage(content="hi")], "Lan", failure_out=failure_out)
    assert result is None
    assert failure_out["reason"] == alerts.REASON_MODEL_OR_ENDPOINT


@pytest.mark.unit
@pytest.mark.asyncio
async def test_compress_history_classifies_invalid_json_missing_key_and_stage2_failure(tmp_path, monkeypatch):
    import memory.recent as recent_module

    # Non-JSON containing deceptive keywords like "model" / "api key" must still be invalid_output.
    mgr, _ = _make_recent_manager(tmp_path)
    mgr._get_llm = lambda: _StubLLM(["Sorry, as a model I cannot reveal api key or output JSON."])
    out1: dict = {}
    assert await mgr.compress_history([HumanMessage(content="hi")], "Lan", failure_out=out1) is None
    assert out1["reason"] == alerts.REASON_INVALID_OUTPUT

    # Missing 'summary' key -> invalid_output.
    mgr._get_llm = lambda: _StubLLM(['{"other": "value"}'])
    out2: dict = {}
    assert await mgr.compress_history([HumanMessage(content="hi")], "Lan", failure_out=out2) is None
    assert out2["reason"] == alerts.REASON_INVALID_OUTPUT

    # Stage-2 further_compress failed -> invalid_output.
    monkeypatch.setattr(recent_module, "MAX_SUMMARY_TOKENS", 5)
    oversized = json.dumps({"summary": "word " * 50})

    class _Stage2FailLLM:
        async def ainvoke(self, _prompt: str, **kwargs):
            if "max_completion_tokens" in kwargs:
                return SimpleNamespace(content="not-valid-json")
            return SimpleNamespace(content=oversized)

        async def aclose(self):
            return None

    mgr._get_llm = lambda: _Stage2FailLLM()
    out3: dict = {}
    assert await mgr.compress_history([HumanMessage(content="hi")], "Lan", failure_out=out3) is None
    assert out3["reason"] == alerts.REASON_INVALID_OUTPUT
    assert out3["stage"] == "stage2"

    # Direct further_compress classifies 401/404/bad-json accurately.
    out4: dict = {}
    mgr._get_llm = lambda: _StubLLM([_StatusError("Unauthorized", status_code=401)])
    assert await mgr.further_compress("long text", failure_out=out4) is None
    assert out4["reason"] == alerts.REASON_AUTH_OR_QUOTA

    # Subsequent success clears get_last_compress_failure.
    monkeypatch.setattr(recent_module, "MAX_SUMMARY_TOKENS", 500)
    mgr._get_llm = lambda: _StubLLM([json.dumps({"summary": "short ok"})])
    out5: dict = {"reason": "stale"}
    ok_res = await mgr.compress_history([HumanMessage(content="hi")], "Lan", failure_out=out5)
    assert ok_res is not None
    assert out5 == {}
    assert mgr.get_last_compress_failure("Lan") is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cancelled_error_propagates_without_recording_summary_failure(tmp_path):
    from app import memory_server

    mgr, _ = _make_recent_manager(tmp_path)
    mgr._get_llm = lambda: _StubLLM([asyncio.CancelledError()])
    failure_out: dict = {}

    with pytest.raises(asyncio.CancelledError):
        await mgr.compress_history([HumanMessage(content="hi")], "Lan", False, failure_out=failure_out)
    assert failure_out == {}
    assert mgr.get_last_compress_failure("Lan") is None

    stage2_out: dict = {}
    with pytest.raises(asyncio.CancelledError):
        await mgr.further_compress("long text", failure_out=stage2_out)
    assert stage2_out == {}

    # Backup snapshot path catches CancelledError at its outer task-cancel boundary
    # without recording failure backoff, triggering hard-cap trim, or incrementing consecutive_failures.
    name = "CancelChar"
    memory_server.gates._maint_state.pop(name, None)
    fake_mgr = MagicMock()
    fake_mgr.compress_history = AsyncMock(side_effect=asyncio.CancelledError())
    fake_mgr.enforce_hard_cap = AsyncMock(return_value="skipped")
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr):
        outcome = await memory_server.review._compress_backup_snapshot(
            name, _history("cancel", 6), (False, "en"), None,
        )

    assert outcome is None
    fake_mgr.enforce_hard_cap.assert_not_awaited()
    assert name not in memory_server.gates._maint_state
    health = alerts.get_summary_health()
    assert health["healthy"] is True
    assert health["consecutive_failures"] == 0
    memory_server.gates._maint_state.pop(name, None)


# ---------------------------------------------------------------------------
# 2. Cross-fingerprint consecutive failure counting, thresholds, cooldown, reset
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_fingerprint_failures_trigger_alert_even_when_cur_fp_changes():
    """Changing cur_fp resets review.py's per-fp counter, but model-level tracking still alerts at 3."""
    from app import memory_server

    name = "ChattingUserChar"
    memory_server.gates._maint_state.pop(name, None)

    async def _fail_rate_limit(_msgs, _name, _detailed):
        alerts.record_captured_summary_failure(alerts.REASON_RATE_LIMIT_OR_NETWORK, stage="stage1")
        return None

    fake_mgr = MagicMock()
    fake_mgr.compress_history = _fail_rate_limit
    fake_mgr.enforce_hard_cap = AsyncMock(return_value="skipped")
    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(
        return_value={"model": "m1", "base_url": "https://api.example/v1", "api_key": "sk-1"}
    )

    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), patch.object(
        memory_server.runtime, "_config_manager", fake_cfg,
    ), patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        for turn in range(1, 4):
            # Distinct snapshot each turn => distinct cur_fp each turn!
            snap = _history(f"turn-{turn}", 6)
            await memory_server.review._compress_backup_snapshot(name, snap, (False, "en"), None)
            # Per-fingerprint counter stayed at 1 because cur_fp changed every turn!
            assert memory_server.gates._maint_state[name]["compress_backup_fail_attempts"] == 1
            if turn < 3:
                assert emitted == []

    assert len(emitted) == 1
    assert emitted[0]["code"] == alerts.ALERT_FAILED_REPEATEDLY
    assert emitted[0]["details"]["reason"] == alerts.REASON_RATE_LIMIT_OR_NETWORK
    assert emitted[0]["details"]["consecutive_failures"] == 3

    health = alerts.get_summary_health()
    assert health["healthy"] is False
    assert health["consecutive_failures"] == 3
    assert health["reason"] == alerts.REASON_RATE_LIMIT_OR_NETWORK
    assert health["affected_characters"] == [name]
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_non_retryable_failure_alerts_on_first_failure_and_persist_failed_sets_reason():
    from app import memory_server

    name = "ConfigErrChar"
    memory_server.gates._maint_state.pop(name, None)
    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    async def _fail_auth(_msgs, _name, _detailed):
        alerts.record_captured_summary_failure(alerts.REASON_AUTH_OR_QUOTA, stage="stage1", status_code=401)
        return None

    fake_mgr = MagicMock()
    fake_mgr.compress_history = _fail_auth
    fake_mgr.enforce_hard_cap = AsyncMock(return_value="skipped")
    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(
        return_value={"model": "m1", "base_url": "https://api.example/v1", "api_key": "sk-bad"}
    )

    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), patch.object(
        memory_server.runtime, "_config_manager", fake_cfg,
    ), patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server.review._compress_backup_snapshot(name, _history("a", 6), (False, "en"), None)

    assert len(emitted) == 1
    assert emitted[0]["code"] == alerts.ALERT_CONFIG_ERROR
    assert emitted[0]["details"]["reason"] == alerts.REASON_AUTH_OR_QUOTA
    assert emitted[0]["details"]["consecutive_failures"] == 1

    # Now test persist_failed when merge_backup_memo returns 'failed'.
    alerts._reset_for_tests()
    emitted.clear()
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))
    fake_mgr.compress_history = AsyncMock(return_value=(SystemMessage(content="memo"), "memo"))
    fake_mgr.merge_backup_memo = AsyncMock(return_value="failed")

    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), patch.object(
        memory_server.runtime, "_config_manager", fake_cfg,
    ), patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        for turn in range(3):
            await memory_server.review._compress_backup_snapshot(
                name, _history(f"p-{turn}", 6), (False, "en"), None,
            )

    assert len(emitted) == 1
    assert emitted[0]["code"] == alerts.ALERT_FAILED_REPEATEDLY
    assert emitted[0]["details"]["reason"] == alerts.REASON_PERSIST_FAILED
    assert alerts.get_summary_health()["reason"] == alerts.REASON_PERSIST_FAILED
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
def test_alert_cooldown_dedup_recovery_reset_and_config_change_reset():
    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    # 1. Non-retryable triggers immediately on failure 1; deduped within 600s; re-emits at t=600s.
    a1 = alerts.record_summary_failure(
        "CharA", alerts.REASON_MODEL_OR_ENDPOINT, config_signature="sig-1", now_monotonic=100.0,
    )
    assert a1 is not None and a1["code"] == alerts.ALERT_CONFIG_ERROR and a1["seq"] == 1

    a2 = alerts.record_summary_failure(
        "CharA", alerts.REASON_MODEL_OR_ENDPOINT, config_signature="sig-1", now_monotonic=200.0,
    )
    assert a2 is None  # Suppressed by cooldown.
    assert len(emitted) == 1
    assert alerts.get_summary_health()["consecutive_failures"] == 2

    a3 = alerts.record_summary_failure(
        "CharA", alerts.REASON_MODEL_OR_ENDPOINT, config_signature="sig-1", now_monotonic=701.0,
    )
    assert a3 is not None and a3["seq"] == 2
    assert len(emitted) == 2

    # 2. Config change immediately resets failure state & cooldown!
    assert alerts.reconcile_config_signature("sig-2") is True
    health = alerts.get_summary_health()
    assert health["healthy"] is True
    assert health["consecutive_failures"] == 0
    assert health["active_alert"] is None

    # A failure under the new config alerts immediately (cooldown cleared), with monotonic seq=3!
    a4 = alerts.record_summary_failure(
        "CharB", alerts.REASON_AUTH_OR_QUOTA, config_signature="sig-2", now_monotonic=705.0,
    )
    assert a4 is not None and a4["seq"] == 3 and a4["code"] == alerts.ALERT_CONFIG_ERROR

    # 3. Recovery clears failure state & cooldown, preserving monotonic seq.
    alerts.record_summary_success(config_signature="sig-2")
    assert alerts.get_summary_health()["healthy"] is True
    a5 = alerts.record_summary_failure(
        "CharB", alerts.REASON_AUTH_OR_QUOTA, config_signature="sig-2", now_monotonic=706.0,
    )
    assert a5 is not None and a5["seq"] == 4


@pytest.mark.unit
def test_empty_to_resolved_config_signature_preserves_cooldown():
    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    first = alerts.record_summary_failure(
        "CharA", alerts.REASON_AUTH_OR_QUOTA, config_signature="", now_monotonic=100.0,
    )
    assert first is not None and first["seq"] == 1

    # Learning the resolved signature ("") -> ("sig-resolved") must preserve the 600s cooldown.
    second = alerts.record_summary_failure(
        "CharA", alerts.REASON_AUTH_OR_QUOTA, config_signature="sig-resolved", now_monotonic=200.0,
    )
    assert second is None
    assert len(emitted) == 1
    assert alerts.get_summary_health()["consecutive_failures"] == 2

    # A real config change ("sig-resolved" -> "sig-changed") clears cooldown and emits immediately.
    third = alerts.record_summary_failure(
        "CharA", alerts.REASON_AUTH_OR_QUOTA, config_signature="sig-changed", now_monotonic=205.0,
    )
    assert third is not None and third["seq"] == 2
    assert len(emitted) == 2


@pytest.mark.unit
@pytest.mark.asyncio
async def test_other_character_success_resets_model_level_outage():
    """Success on Character B clears model-level outage even if Character B had no local backoff."""
    from app import memory_server

    memory_server.gates._maint_state.pop("CharB", None)
    alerts.record_summary_failure("CharA", alerts.REASON_AUTH_OR_QUOTA, config_signature="sig-1")
    assert alerts.get_summary_health()["healthy"] is False

    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(
        return_value={"model": "m1", "base_url": "https://api.example/v1", "api_key": "sk-1"}
    )
    with patch.object(memory_server.runtime, "_config_manager", fake_cfg):
        await memory_server.review._clear_compress_backup_failure("CharB")

    assert alerts.get_summary_health()["healthy"] is True
    assert alerts.get_summary_health()["consecutive_failures"] == 0


@pytest.mark.unit
def test_transient_dead_letter_triggers_alert_even_below_three_consecutive():
    a = alerts.record_summary_failure(
        "CharDL",
        alerts.REASON_INVALID_OUTPUT,
        entered_dead_letter=True,
        config_signature="sig-dl",
        now_monotonic=10.0,
    )
    assert a is not None
    assert a["code"] == alerts.ALERT_FAILED_REPEATEDLY
    health = alerts.get_summary_health()
    assert health["dead_letter_count"] == 1
    assert health["affected_characters"] == ["CharDL"]


# ---------------------------------------------------------------------------
# 3. Hard-cap trim alert (only when actually committed & dropped)
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_enforce_hard_cap_alerts_only_when_committed_and_dropped(tmp_path, monkeypatch):
    import memory.recent as recent_module

    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", lambda *a, **kw: None)
    mgr, recent_path = _make_recent_manager(tmp_path, "TrimChar")

    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    # Case 1: Under cap (even with notify_alert=True) -> 'skipped' -> NO alert.
    under_cap = [SystemMessage(content="memo"), HumanMessage(content="short")]
    Path(recent_path).write_text(json.dumps(messages_to_dict(under_cap)), encoding="utf-8")
    assert await mgr.enforce_hard_cap("TrimChar", notify_alert=True) == "skipped"
    assert emitted == []
    assert alerts.get_summary_health()["hard_cap_trimmed_at"] is None

    # Case 2: Over cap with default notify_alert=False (e.g. non-failure head guard / direct call) -> NO alert.
    monkeypatch.setattr(recent_module, "RECENT_HARD_CAP_TOKENS", 20)
    over_cap = [SystemMessage(content="memo")] + [
        HumanMessage(content=f"uncompressed message number {i} with enough tokens") for i in range(12)
    ]
    Path(recent_path).write_text(json.dumps(messages_to_dict(over_cap)), encoding="utf-8")
    assert await mgr.enforce_hard_cap("TrimChar") == "committed"
    assert emitted == []
    assert alerts.get_summary_health()["hard_cap_trimmed_at"] is None

    # Case 3: Over cap with notify_alert=True, commit fails -> 'failed' -> NO alert.
    Path(recent_path).write_text(json.dumps(messages_to_dict(over_cap)), encoding="utf-8")
    with patch.object(mgr, "_commit_hard_cap_locked", return_value="failed"):
        assert await mgr.enforce_hard_cap("TrimChar", notify_alert=True) == "failed"
    assert emitted == []
    assert alerts.get_summary_health()["hard_cap_trimmed_at"] is None

    # Case 4: Over cap with notify_alert=True, commit succeeds -> 'committed' -> emits alert!
    assert await mgr.enforce_hard_cap("TrimChar", notify_alert=True) == "committed"
    assert len(emitted) == 1
    assert emitted[0]["code"] == alerts.ALERT_HARD_CAP_TRIMMED
    assert emitted[0]["details"]["dropped_count"] > 0
    assert alerts.get_summary_health()["hard_cap_trimmed_at"] is not None

    # Case 5: Second trim within cooldown is deduplicated (no spam).
    Path(recent_path).write_text(json.dumps(messages_to_dict(over_cap)), encoding="utf-8")
    assert await mgr.enforce_hard_cap("TrimChar", notify_alert=True) == "committed"
    assert len(emitted) == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_trim_backup_if_current_emits_single_hard_cap_alert_with_dropped_count(tmp_path, monkeypatch):
    from app import memory_server
    import memory.recent as recent_module

    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", lambda *a, **kw: None)
    monkeypatch.setattr(recent_module, "RECENT_HARD_CAP_TOKENS", 20)

    name = "BackupTrimChar"
    mgr, recent_path = _make_recent_manager(tmp_path, name)
    over_cap = [SystemMessage(content="memo")] + [
        HumanMessage(content=f"uncompressed message number {i} with enough tokens") for i in range(12)
    ]
    Path(recent_path).write_text(json.dumps(messages_to_dict(over_cap)), encoding="utf-8")

    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    with patch.object(memory_server.runtime, "recent_history_manager", mgr), patch.object(
        memory_server.runtime, "_config_manager", mgr._config_manager,
    ):
        status = await memory_server.review._trim_backup_if_current(
            name, over_cap[:6], None, dead_letter=False,
        )

    assert status == "committed"
    assert len(emitted) == 1
    assert emitted[0]["code"] == alerts.ALERT_HARD_CAP_TRIMMED
    assert emitted[0]["details"]["dropped_count"] > 0
    assert alerts.get_summary_health()["hard_cap_trimmed_at"] is not None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_enforce_hard_cap_records_alert_when_cancelled_after_commit(tmp_path, monkeypatch):
    import threading
    import memory.recent as recent_module

    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", lambda *a, **kw: None)
    monkeypatch.setattr(recent_module, "RECENT_HARD_CAP_TOKENS", 20)

    name = "CancelTrimChar"
    mgr, recent_path = _make_recent_manager(tmp_path, name)
    over_cap = [SystemMessage(content="memo")] + [
        HumanMessage(content=f"uncompressed message number {i} with enough tokens") for i in range(12)
    ]
    Path(recent_path).write_text(json.dumps(messages_to_dict(over_cap)), encoding="utf-8")

    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    entered = threading.Event()
    allow_finish = threading.Event()
    real_commit = mgr._commit_hard_cap_locked

    def _blocking_commit(*args, **kwargs):
        entered.set()
        allow_finish.wait(timeout=3.0)
        return real_commit(*args, **kwargs)

    monkeypatch.setattr(mgr, "_commit_hard_cap_locked", _blocking_commit)

    task = asyncio.create_task(mgr.enforce_hard_cap(name, notify_alert=True))
    await asyncio.to_thread(entered.wait, 3.0)
    assert entered.is_set()
    task.cancel()
    await asyncio.sleep(0.02)
    allow_finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(emitted) == 1
    assert emitted[0]["code"] == alerts.ALERT_HARD_CAP_TRIMMED
    assert emitted[0]["details"]["dropped_count"] > 0
    assert alerts.get_summary_health()["hard_cap_trimmed_at"] is not None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stale_inflight_config_a_cannot_blame_or_clear_new_config_b(tmp_path, monkeypatch):
    from app import memory_server

    name = "ConfigRaceChar"
    memory_server.gates._maint_state.pop(name, None)
    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)
    active_cfg = dict(cfg_a)

    mgr, _ = _make_recent_manager(tmp_path, name, api_config=cfg_a)
    mgr._config_manager.get_model_api_config.side_effect = lambda _tier: dict(active_cfg)
    mgr._config_manager.aget_model_api_config = AsyncMock(side_effect=lambda _tier: dict(active_cfg))
    monkeypatch.setattr("memory.recent.asyncio.sleep", AsyncMock())

    # Race 1: Summary starts with old key A; user saves key B mid-flight; A returns 401.
    # Key B must remain healthy and unblamed!
    class _SwitchToBOnFailLLM:
        async def ainvoke(self, _prompt: str, **_kwargs):
            active_cfg.clear()
            active_cfg.update(cfg_b)
            raise _StatusError("Unauthorized", status_code=401)

        async def aclose(self):
            return None

    monkeypatch.setattr("memory.recent.create_chat_llm", lambda *_a, **_kw: _SwitchToBOnFailLLM())
    mgr.enforce_hard_cap = AsyncMock(return_value="skipped")

    with patch.object(memory_server.runtime, "recent_history_manager", mgr), patch.object(
        memory_server.runtime, "_config_manager", mgr._config_manager,
    ), patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server.review._compress_backup_snapshot(name, _history("race1", 6), (False, "en"), None)

    health_b = alerts.get_summary_health(config_signature=sig_b)
    assert health_b["healthy"] is True
    assert health_b["consecutive_failures"] == 0
    mgr.enforce_hard_cap.assert_not_awaited()
    assert name not in memory_server.gates._maint_state

    # Race 2: Key B is active and has an outage; an in-flight request that started on key A
    # finishes successfully -> must NOT clear key B's outage!
    active_cfg.clear()
    active_cfg.update(cfg_a)

    class _SwitchToBWithOutageAndSucceedLLM:
        async def ainvoke(self, _prompt: str, **_kwargs):
            active_cfg.clear()
            active_cfg.update(cfg_b)
            alerts.record_summary_failure(
                "OtherChar", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_b, current_config_signature=sig_b,
            )
            return SimpleNamespace(content=json.dumps({"summary": "old key A summary"}))

        async def aclose(self):
            return None

    monkeypatch.setattr("memory.recent.create_chat_llm", lambda *_a, **_kw: _SwitchToBWithOutageAndSucceedLLM())
    mgr.merge_backup_memo = AsyncMock(return_value="moot")

    with patch.object(memory_server.runtime, "recent_history_manager", mgr), patch.object(
        memory_server.runtime, "_config_manager", mgr._config_manager,
    ), patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server.review._compress_backup_snapshot(name, _history("race2", 6), (False, "en"), None)

    health_after_stale_ok = alerts.get_summary_health(config_signature=sig_b)
    assert health_after_stale_ok["healthy"] is False
    assert health_after_stale_ok["consecutive_failures"] == 1

    # Race 3: A genuine success using key B DOES clear key B's outage across characters!
    assert active_cfg["api_key"] == "sk-new-B"
    monkeypatch.setattr(
        "memory.recent.create_chat_llm",
        lambda *_a, **_kw: _StubLLM([json.dumps({"summary": "new key B summary"})]),
    )
    with patch.object(memory_server.runtime, "recent_history_manager", mgr), patch.object(
        memory_server.runtime, "_config_manager", mgr._config_manager,
    ), patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server.review._compress_backup_snapshot(name, _history("race3", 6), (False, "en"), None)

    health_after_b_ok = alerts.get_summary_health(config_signature=sig_b)
    assert health_after_b_ok["healthy"] is True
    assert health_after_b_ok["consecutive_failures"] == 0
    assert sig_a != sig_b
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_dead_letter_backoff_resets_when_memory_config_changes():
    from app import memory_server
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS

    name = "DeadLetterResetChar"
    memory_server.gates._maint_state.pop(name, None)
    snap = _history("dl-same", 6)
    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)
    active_cfg = dict(cfg_a)

    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(side_effect=lambda _tier: dict(active_cfg))

    with patch.object(memory_server.runtime, "_config_manager", fake_cfg), patch.object(
        memory_server.gates, "_persist_maint_state_locked", MagicMock(),
    ):
        for _ in range(MEMORY_LIVENESS_MAX_ATTEMPTS):
            await memory_server.review._record_compress_backup_failure(
                name, snap, None, config_signature=sig_a,
            )

        # Under same config A, identical fingerprint stays in dead_letter.
        assert await memory_server.review._compress_backup_gate(name, snap, None) == "dead_letter"

        # Switching to config B grants a fresh retry budget via gate check.
        active_cfg.clear()
        active_cfg.update(cfg_b)
        assert await memory_server.review._compress_backup_gate(name, snap, None) == "proceed"

        # And explicit reload reset clears persisted dead_letter immediately as well.
        for _ in range(MEMORY_LIVENESS_MAX_ATTEMPTS):
            await memory_server.review._record_compress_backup_failure(
                name, snap, None, config_signature=sig_b,
            )
        assert await memory_server.review._compress_backup_gate(name, snap, None) == "dead_letter"
        await memory_server.review.reset_compress_backup_backoff_for_config_change("sig-c")
        assert memory_server.gates._maint_state[name]["compress_backup_fail_attempts"] == 0

    memory_server.gates._maint_state.pop(name, None)


# ---------------------------------------------------------------------------
# 4. Dual-mode delivery: merged notice sink (+ prominent fallback) vs split-process HTTP
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_merged_mode_notice_sink_broadcasts_and_falls_back_to_prominent_notice():
    from app.main_server import _register_memory_summary_alert_notice
    from main_logic.core import notices

    # Drain any pre-existing notices.
    _, cur = notices.peek_prominent_notices()
    if cur:
        notices.drain_prominent_notices(cur)

    # 4a. Connected socket accepts status -> broadcast succeeds, no prominent notice queued.
    sent: list[str] = []

    async def _send_ok(message: str) -> bool:
        sent.append(message)
        return True

    role_state_online = {
        "Lan": SimpleNamespace(session_manager=SimpleNamespace(send_status=_send_ok)),
    }
    _register_memory_summary_alert_notice(role_state_online)
    assert alerts.has_notice_sink() is True

    alerts.record_summary_failure("Lan", alerts.REASON_AUTH_OR_QUOTA, config_signature="sig-m1")
    await asyncio.sleep(0)

    assert len(sent) == 1
    assert json.loads(sent[0])["code"] == alerts.ALERT_CONFIG_ERROR
    pending, _ = notices.peek_prominent_notices()
    assert pending == []

    # In merged mode, split-process HTTP settlement helper returns None (NO double-firing!).
    assert alerts.get_split_process_summary_alert(config_signature="sig-m1") is None

    # 4b. Disconnected sockets (send_status returns False) -> enqueues prominent notice!
    alerts._reset_for_tests()

    async def _send_offline(_message: str) -> bool:
        return False

    role_state_offline = {
        "Lan": SimpleNamespace(session_manager=SimpleNamespace(send_status=_send_offline)),
    }
    _register_memory_summary_alert_notice(role_state_offline)

    alerts.record_summary_failure("Lan", alerts.REASON_MODEL_OR_ENDPOINT, config_signature="sig-m2")
    await asyncio.sleep(0)

    pending, cursor = notices.peek_prominent_notices()
    assert len(pending) == 1
    assert pending[0]["code"] == f"errors.{alerts.ALERT_CONFIG_ERROR}"
    assert pending[0]["message"]
    assert pending[0]["details"]["reason"] == alerts.REASON_MODEL_OR_ENDPOINT

    # 4c. Recovery withdraws stale recoverable failure notices while preserving
    # historical hard-cap trim and unrelated prominent notices.
    alerts.record_hard_cap_trimmed("Lan", dropped_count=3, config_signature="sig-m2")
    await asyncio.sleep(0)
    notices.enqueue_prominent_notice({"code": "notice.unrelated", "message": "keep me"})

    alerts.record_summary_success(config_signature="sig-m2", current_config_signature="sig-m2")
    remaining, cursor2 = notices.peek_prominent_notices()
    remaining_codes = [item["code"] for item in remaining]
    assert f"errors.{alerts.ALERT_CONFIG_ERROR}" not in remaining_codes
    assert f"errors.{alerts.ALERT_FAILED_REPEATEDLY}" not in remaining_codes
    assert f"errors.{alerts.ALERT_HARD_CAP_TRIMMED}" in remaining_codes
    assert "notice.unrelated" in remaining_codes
    notices.drain_prominent_notices(cursor2)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_immediate_recovery_drops_scheduled_recoverable_broadcast_but_keeps_hard_cap_trim():
    from app.main_server import _register_memory_summary_alert_notice
    from main_logic.core import notices

    _, cur = notices.peek_prominent_notices()
    if cur:
        notices.drain_prominent_notices(cur)

    async def _send_offline(_message: str) -> bool:
        return False

    role_state_offline = {
        "Lan": SimpleNamespace(session_manager=SimpleNamespace(send_status=_send_offline)),
    }
    _register_memory_summary_alert_notice(role_state_offline)

    # Trigger both a recoverable config error AND a historical hard-cap trim,
    # then recover IMMEDIATELY before the scheduled async broadcast tasks run.
    alerts.record_summary_failure(
        "Lan", alerts.REASON_AUTH_OR_QUOTA, config_signature="sig-ep", current_config_signature="sig-ep",
    )
    alerts.record_hard_cap_trimmed("Lan", dropped_count=2, config_signature="sig-ep")
    alerts.record_summary_success(config_signature="sig-ep", current_config_signature="sig-ep")

    # Flush all scheduled tasks now.
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    pending, cursor = notices.peek_prominent_notices()
    codes = [item["code"] for item in pending]
    assert f"errors.{alerts.ALERT_CONFIG_ERROR}" not in codes
    assert f"errors.{alerts.ALERT_FAILED_REPEATEDLY}" not in codes
    assert codes == [f"errors.{alerts.ALERT_HARD_CAP_TRIMMED}"]
    notices.drain_prominent_notices(cursor)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_settlement_response_includes_summary_alert_only_in_split_process_mode():
    from app import memory_server

    name = "SplitChar"
    fake_recent = MagicMock()
    fake_recent.update_history = AsyncMock(return_value=None)
    fake_time = MagicMock()
    fake_time.astore_conversation = AsyncMock(return_value=None)
    fake_cfg = MagicMock()
    fake_cfg.aload_characters = AsyncMock(return_value={"猫娘": {name: {}}})
    fake_cfg.aget_model_api_config = AsyncMock(
        return_value={"model": "m1", "base_url": "https://api.example/v1", "api_key": "sk-1"}
    )
    req = memory_server.HistoryRequest(input_history="[]")

    with patch.object(memory_server.runtime, "recent_history_manager", fake_recent), patch.object(
        memory_server.runtime, "time_manager", fake_time,
    ), patch.object(memory_server.runtime, "_config_manager", fake_cfg), patch.object(
        memory_server.runtime, "embedding_warmup_worker", None,
    ), patch.object(
        memory_server.post_turn, "_spawn_outbox_post_turn_signals", AsyncMock(),
    ), patch.object(memory_server.review, "maybe_spawn_review", AsyncMock()):
        # Healthy: no summary_alert field.
        res_ok = await memory_server.process_conversation(req, name)
        assert res_ok == {"status": "processed"}

        # Split-process mode (no sink registered) + active alert -> /process, /renew, /settle carry summary_alert!
        sig = alerts.compute_memory_config_signature(
            {"model": "m1", "base_url": "https://api.example/v1", "api_key": "sk-1"}
        )
        alerts.record_summary_failure(name, alerts.REASON_AUTH_OR_QUOTA, config_signature=sig)

        for handler, expected_status in (
            (memory_server.process_conversation, "processed"),
            (memory_server.process_conversation_for_renew, "processed"),
            (memory_server.settle_conversation, "settled"),
        ):
            res = await handler(req, name)
            assert res["status"] == expected_status
            assert res["summary_alert"]["code"] == alerts.ALERT_CONFIG_ERROR
            assert res["summary_alert"]["seq"] == 1

        # Merged mode (sink registered) -> NO summary_alert in HTTP response (prevents double-fire)!
        alerts.register_notice_sink(lambda _msg: True)
        res_merged = await memory_server.settle_conversation(req, name)
        assert res_merged == {"status": "settled"}
        assert "summary_alert" not in res_merged


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_server_forwards_unseen_summary_alert_seq_and_dedups(monkeypatch):
    from main_logic import cross_server

    statuses: list[dict] = []
    responses = [
        (True, "", {"status": "settled", "summary_alert": {"seq": 1, "code": alerts.ALERT_CONFIG_ERROR, "details": {"reason": "auth_or_quota"}}}),
        # Same seq=1 repeated on next settlement -> must NOT forward duplicate!
        (True, "", {"status": "settled", "summary_alert": {"seq": 1, "code": alerts.ALERT_CONFIG_ERROR, "details": {"reason": "auth_or_quota"}}}),
        # Newer seq=2 (e.g. hard-cap trim) -> MUST forward!
        (True, "", {"status": "settled", "summary_alert": {"seq": 2, "code": alerts.ALERT_HARD_CAP_TRIMMED, "details": {"dropped_count": 4}}}),
    ]
    calls = 0

    async def _fake_post(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return responses.pop(0)

    monkeypatch.setattr(cross_server, "_post_memory_server", _fake_post)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))

    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(
            queue,
            "Lan",
            config={"bullet": False},
            status_callback=lambda raw: statuses.append(json.loads(raw)),
        )
    )
    try:
        for _ in range(3):
            queue.put_nowait({"type": "system", "data": "renew session"})
        done = asyncio.get_running_loop().create_future()
        queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
        await asyncio.wait_for(done, timeout=2.0)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert calls == 3
    assert statuses == [
        {"code": alerts.ALERT_CONFIG_ERROR, "details": {"reason": "auth_or_quota"}},
        {"code": alerts.ALERT_HARD_CAP_TRIMMED, "details": {"dropped_count": 4}},
    ]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_split_process_instance_id_restart_and_ordered_multi_alert_delivery(monkeypatch):
    from app import memory_server
    from main_logic import cross_server

    # 1. Server side keeps both failure alert (seq=1) and subsequent hard-cap trim (seq=2)
    # in summary_alerts without overwriting the undelivered failure alert!
    alerts._reset_for_tests(instance_id="inst-A")
    sig = alerts.compute_memory_config_signature(
        {"model": "m1", "base_url": "https://api.example/v1", "api_key": "sk-1"}
    )
    for idx in range(3):
        alerts.record_summary_failure(
            "Lan", alerts.REASON_RATE_LIMIT_OR_NETWORK, config_signature=sig, now_monotonic=10.0 + idx,
        )
    alerts.record_hard_cap_trimmed("Lan", dropped_count=5, config_signature=sig, now_monotonic=20.0)

    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(
        return_value={"model": "m1", "base_url": "https://api.example/v1", "api_key": "sk-1"}
    )
    with patch.object(memory_server.runtime, "_config_manager", fake_cfg):
        payload = await memory_server.routes._attach_split_process_summary_alert({"status": "settled"})
    assert len(payload["summary_alerts"]) == 2
    assert [a["code"] for a in payload["summary_alerts"]] == [
        alerts.ALERT_FAILED_REPEATEDLY,
        alerts.ALERT_HARD_CAP_TRIMMED,
    ]
    assert [a["seq"] for a in payload["summary_alerts"]] == [1, 2]
    assert all(a["instance_id"] == "inst-A" for a in payload["summary_alerts"])
    assert payload["summary_alert"]["seq"] == 2

    # 2. Surviving connector receives both ordered alerts from inst-A, deduplicates repeated inst-A,
    # and STILL delivers seq=1 after memory_server restarts with new instance_id "inst-B"!
    statuses: list[dict] = []
    responses = [
        (True, "", payload),
        # Repeat same inst-A payload -> fully deduplicated.
        (True, "", payload),
        # Restarted memory_server with inst-B starts again at seq=1 -> MUST be delivered!
        (
            True,
            "",
            {
                "status": "settled",
                "summary_alerts": [
                    {
                        "instance_id": "inst-B",
                        "seq": 1,
                        "code": alerts.ALERT_CONFIG_ERROR,
                        "details": {"reason": "auth_or_quota"},
                    }
                ],
            },
        ),
    ]

    async def _fake_post(*_args, **_kwargs):
        return responses.pop(0)

    monkeypatch.setattr(cross_server, "_post_memory_server", _fake_post)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))

    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(
            queue,
            "Lan",
            config={"bullet": False},
            status_callback=lambda raw: statuses.append(json.loads(raw)),
        )
    )
    try:
        for _ in range(3):
            queue.put_nowait({"type": "system", "data": "renew session"})
        done = asyncio.get_running_loop().create_future()
        queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
        await asyncio.wait_for(done, timeout=2.0)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert [s["code"] for s in statuses] == [
        alerts.ALERT_FAILED_REPEATEDLY,
        alerts.ALERT_HARD_CAP_TRIMMED,
        alerts.ALERT_CONFIG_ERROR,
    ]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_server_offline_ws_falls_back_to_prominent_notice_and_does_not_drop_on_failure(monkeypatch):
    from main_logic import cross_server
    from main_logic.core import notices

    _, cur = notices.peek_prominent_notices()
    if cur:
        notices.drain_prominent_notices(cur)

    alert_resp = (
        True,
        "",
        {
            "status": "settled",
            "summary_alerts": [
                {
                    "instance_id": "inst-off",
                    "seq": 1,
                    "code": alerts.ALERT_CONFIG_ERROR,
                    "details": {"reason": "auth_or_quota"},
                }
            ],
        },
    )
    healthy_resp = (True, "", {"status": "settled"})

    # 1. If both status_callback returns False AND enqueue fails, watermark must NOT advance,
    # so the next settlement retries and succeeds!
    responses = [alert_resp, alert_resp, alert_resp, healthy_resp]
    enqueue_attempts = 0
    real_enqueue = notices.enqueue_prominent_notice

    def _flaky_enqueue(item, **kwargs):
        nonlocal enqueue_attempts
        enqueue_attempts += 1
        if enqueue_attempts == 1:
            raise RuntimeError("transient notice failure")
        real_enqueue(item, **kwargs)

    monkeypatch.setattr(notices, "enqueue_prominent_notice", _flaky_enqueue)
    monkeypatch.setattr(cross_server, "_post_memory_server", AsyncMock(side_effect=lambda *a, **kw: responses.pop(0)))
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))

    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(
            queue,
            "Lan",
            config={"bullet": False},
            # Explicitly returns False like character_runtime._make_status_cb when WS is closed.
            status_callback=lambda _raw: False,
        )
    )
    try:
        # Settlement 1: enqueue fails -> watermark does not advance.
        # Settlement 2: retried -> enqueue succeeds -> watermark advances to 1.
        # Settlement 3: same seq=1 -> deduplicated (no duplicate prominent notice!).
        for _ in range(3):
            queue.put_nowait({"type": "system", "data": "renew session"})
        done1 = asyncio.get_running_loop().create_future()
        queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done1})
        await asyncio.wait_for(done1, timeout=2.0)

        pending, _ = notices.peek_prominent_notices()
        assert len(pending) == 1
        assert pending[0]["code"] == f"errors.{alerts.ALERT_CONFIG_ERROR}"

        # Settlement 4: healthy response (no recoverable alert) -> withdraws stale failure notice!
        queue.put_nowait({"type": "system", "data": "renew session"})
        done2 = asyncio.get_running_loop().create_future()
        queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done2})
        await asyncio.wait_for(done2, timeout=2.0)

        after_recovery, cur2 = notices.peek_prominent_notices()
        assert after_recovery == []
        if cur2:
            notices.drain_prominent_notices(cur2)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert enqueue_attempts == 2


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_server_awaits_async_status_cb_and_retries_when_ws_and_fallback_both_fail(monkeypatch):
    from main_logic import cross_server
    from main_logic.core import notices

    _, cur = notices.peek_prominent_notices()
    if cur:
        notices.drain_prominent_notices(cur)

    alert_resp = (
        True,
        "",
        {
            "status": "settled",
            "summary_alerts": [
                {
                    "instance_id": "inst-async",
                    "seq": 1,
                    "code": alerts.ALERT_CONFIG_ERROR,
                    "details": {"reason": "auth_or_quota"},
                }
            ],
        },
    )
    responses = [alert_resp, alert_resp, alert_resp]

    ws_send_attempts = 0
    enqueue_attempts = 0
    real_enqueue = notices.enqueue_prominent_notice

    def _flaky_enqueue(item, **kwargs):
        nonlocal enqueue_attempts
        enqueue_attempts += 1
        if enqueue_attempts == 1:
            raise RuntimeError("transient fallback enqueue failure")
        real_enqueue(item, **kwargs)

    def _async_failing_status_cb(_msg: str) -> asyncio.Task[bool]:
        async def _deliver() -> bool:
            nonlocal ws_send_attempts
            ws_send_attempts += 1
            await asyncio.sleep(0)
            return False

        return asyncio.create_task(_deliver())

    monkeypatch.setattr(notices, "enqueue_prominent_notice", _flaky_enqueue)
    monkeypatch.setattr(cross_server, "_post_memory_server", AsyncMock(side_effect=lambda *a, **kw: responses.pop(0)))
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))

    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(
            queue,
            "Lan",
            config={"bullet": False},
            status_callback=_async_failing_status_cb,
        )
    )
    try:
        # 1: async ws fails + fallback enqueue raises -> watermark must NOT advance.
        # 2: async ws fails + fallback enqueue succeeds -> notice queued, watermark advances to 1.
        # 3: same seq=1 -> deduplicated (no 3rd ws attempt or 2nd notice).
        for _ in range(3):
            queue.put_nowait({"type": "system", "data": "renew session"})
        done = asyncio.get_running_loop().create_future()
        queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
        await asyncio.wait_for(done, timeout=2.0)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert ws_send_attempts == 2
    assert enqueue_attempts == 2
    pending, cur2 = notices.peek_prominent_notices()
    assert len(pending) == 1
    assert pending[0]["code"] == f"errors.{alerts.ALERT_CONFIG_ERROR}"
    notices.drain_prominent_notices(cur2)


# ---------------------------------------------------------------------------
# 5. Read-only health endpoints: GET /summary_health & GET /api/memory/summary_health
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_summary_health_endpoint_and_proxy_never_expose_secrets():
    from app import memory_server
    from main_routers.memory_router import settings as mr_settings

    secret_key = "sk-super-secret-api-key-99999"
    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(
        return_value={"model": "qwen-max", "base_url": "https://api.example/v1", "api_key": secret_key}
    )
    sig = alerts.compute_memory_config_signature(
        {"model": "qwen-max", "base_url": "https://api.example/v1", "api_key": secret_key}
    )

    with patch.object(memory_server.runtime, "_config_manager", fake_cfg):
        healthy_payload = await memory_server.routes.get_summary_health()
        expected_keys = {
            "healthy",
            "consecutive_failures",
            "reason",
            "last_error_at",
            "first_error_at",
            "dead_letter_count",
            "affected_characters",
            "hard_cap_trimmed_at",
            "active_alert",
        }
        assert set(healthy_payload.keys()) == expected_keys
        assert healthy_payload["healthy"] is True

        alerts.record_summary_failure(
            "Lan", alerts.REASON_AUTH_OR_QUOTA, entered_dead_letter=True, config_signature=sig,
        )
        unhealthy_payload = await memory_server.routes.get_summary_health()
        assert unhealthy_payload["healthy"] is False
        assert unhealthy_payload["consecutive_failures"] == 1
        assert unhealthy_payload["dead_letter_count"] == 1
        assert unhealthy_payload["affected_characters"] == ["Lan"]
        assert unhealthy_payload["active_alert"]["code"] == alerts.ALERT_CONFIG_ERROR
        assert secret_key not in json.dumps(unhealthy_payload)

    # Proxy route GET /api/memory/summary_health -> forwards memory_server response cleanly.
    transport = httpx.ASGITransport(app=memory_server.runtime.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        with patch.object(memory_server.runtime, "_config_manager", fake_cfg), patch.object(
            memory_server.runtime, "_memory_runtime_init_completed", True,
        ), patch.object(
            memory_server.runtime, "_memory_storage_blocked_after_init", False,
        ), patch(
            "utils.internal_http_client.get_internal_http_client", return_value=client,
        ):
            proxied = await mr_settings.get_summary_health()
            assert proxied["healthy"] is False
            assert proxied["reason"] == alerts.REASON_AUTH_OR_QUOTA
            assert secret_key not in json.dumps(proxied)

    # Proxy route degraded fallback when memory_server is unreachable.
    broken_client = MagicMock()
    broken_client.get = AsyncMock(side_effect=httpx.ConnectError("connection refused"))
    with patch("utils.internal_http_client.get_internal_http_client", return_value=broken_client):
        degraded = await mr_settings.get_summary_health()
        assert degraded["healthy"] is False
        assert degraded["reason"] == "memory_server_unavailable"
        assert degraded["active_alert"] is None
        assert degraded["affected_characters"] == []


# ---------------------------------------------------------------------------
# 6. Frontend & 8-language locale contract
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_summary_alert_codes_in_all_8_locales_and_websocket_handler():
    from config.prompts.prompts_visit import VISIT_FORBIDDEN_TERMS

    alert_codes = (
        alerts.ALERT_CONFIG_ERROR,
        alerts.ALERT_FAILED_REPEATEDLY,
        alerts.ALERT_HARD_CAP_TRIMMED,
    )
    line_positions: dict[str, list[int]] = {}
    for filename in LOCALE_FILES:
        lang = filename.removesuffix(".json")
        raw_lines = (LOCALES_DIR / filename).read_text(encoding="utf-8").splitlines()
        data = json.loads("\n".join(raw_lines))
        errors_section = data.get("errors") or {}
        positions = []
        forbidden = VISIT_FORBIDDEN_TERMS.get(lang, ())
        for code in alert_codes:
            text = errors_section.get(code)
            assert isinstance(text, str) and text.strip(), f"missing errors.{code} in {filename}"
            lowered = text.lower()
            for term in forbidden:
                assert term.lower() not in lowered, f"forbidden term {term!r} in {filename}:errors.{code}"
            matched = [idx for idx, line in enumerate(raw_lines, start=1) if f'"{code}":' in line]
            assert len(matched) == 1, f"expected single line for {code} in {filename}"
            positions.append(matched[0])
        line_positions[filename] = positions

    # All 8 locale files must place the 3 keys at identical line numbers.
    unique_positions = {tuple(pos) for pos in line_positions.values()}
    assert len(unique_positions) == 1, f"locale line drift: {line_positions}"

    # Ensure MEMORY_SUMMARY_FAILED_REPEATEDLY does not promise time-based auto-retry
    # (dead-letter stays gated until new conversation or memory model settings change).
    forbidden_auto_retry_phrases = {
        "en.json": ("will retry later",),
        "zh-CN.json": ("稍后会自动重试",),
        "zh-TW.json": ("稍後會自動重試",),
        "ja.json": ("後ほど自動で再試行",),
        "ko.json": ("나중에 자동으로 다시 시도",),
        "ru.json": ("повторно обработаны позже",),
        "es.json": ("se reintentará más tarde",),
        "pt.json": ("será feita mais tarde",),
    }
    for filename, banned_phrases in forbidden_auto_retry_phrases.items():
        data = json.loads((LOCALES_DIR / filename).read_text(encoding="utf-8"))
        msg = data["errors"][alerts.ALERT_FAILED_REPEATEDLY].lower()
        for phrase in banned_phrases:
            assert phrase.lower() not in msg, f"unexpected auto-retry promise {phrase!r} in {filename}"

    # Verify app-websocket.js registers summary alert codes outside criticalErrorCodes
    # (behavioral toast duration & non-blocking priority are tested in tests/unit/memory_summary_alert_toast.test.js).
    ws_source = read_websocket_source()
    for code in alert_codes:
        assert f"'{code}'" in ws_source
    crit_line = next(line for line in ws_source.splitlines() if "var criticalErrorCodes =" in line)
    for code in alert_codes:
        assert code not in crit_line


# ---------------------------------------------------------------------------
# 7. Round-2 review regressions (config attribution, 429 retry, trim isolation,
#    mid-broadcast epoch, persist staleness, bounded timeout, batch watermark)
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_429_structured_rate_limit_retries_while_insufficient_quota_aborts_early(tmp_path, monkeypatch):
    mgr, _ = _make_recent_manager(tmp_path)
    monkeypatch.setattr("memory.recent.asyncio.sleep", AsyncMock())

    rate_limit_exc = _StatusError(
        "You are out of credits; insufficient balance",
        status_code=429,
        body={
            "error": {
                "code": "rate_limit_exceeded",
                "message": "You are out of credits; insufficient balance",
            }
        },
    )
    llm_retry = _StubLLM([rate_limit_exc, rate_limit_exc, rate_limit_exc])
    monkeypatch.setattr("memory.recent.create_chat_llm", lambda *_a, **_kw: llm_retry)
    failure_out: dict = {}
    res = await mgr.compress_history([HumanMessage(content="hi")], "Lan", False, failure_out=failure_out)
    assert res is None
    assert llm_retry.calls == 3
    assert failure_out["reason"] == alerts.REASON_RATE_LIMIT_OR_NETWORK

    quota_exc = _StatusError(
        "Rate limit reached, please retry later (100 RPM)",
        status_code=429,
        code="insufficient_quota",
    )
    llm_quota = _StubLLM([quota_exc, quota_exc, quota_exc])
    monkeypatch.setattr("memory.recent.create_chat_llm", lambda *_a, **_kw: llm_quota)
    failure_out_q: dict = {}
    res_q = await mgr.compress_history([HumanMessage(content="hi")], "Lan", False, failure_out=failure_out_q)
    assert res_q is None
    assert llm_quota.calls == 1
    assert failure_out_q["reason"] == alerts.REASON_AUTH_OR_QUOTA


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stage2_401_under_config_a_not_attributed_to_config_b_on_fallback_stage1(tmp_path, monkeypatch):
    from app import memory_server

    name = "Stage2ConfigSwitchChar"
    memory_server.gates._maint_state.pop(name, None)
    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)
    active_cfg = dict(cfg_a)

    mgr, _ = _make_recent_manager(tmp_path, name, api_config=cfg_a)
    mgr._config_manager.get_model_api_config.side_effect = lambda _tier: dict(active_cfg)
    mgr._config_manager.aget_model_api_config = AsyncMock(side_effect=lambda _tier: dict(active_cfg))
    monkeypatch.setattr("memory.recent.asyncio.sleep", AsyncMock())

    # Oversized text triggers Stage-2; short text is accepted directly.
    async def _fake_acount_tokens(text: str) -> int:
        return 10_000 if "OVERLONG" in str(text) else 10

    monkeypatch.setattr("memory.recent.acount_tokens", _fake_acount_tokens)

    # Case 1: Stage-1 (A) returns OVERLONG -> Stage-2 (A) fails with 401 and switches
    # active config to B -> fallback Stage-1 (B) returns OVERLONG.
    # A's 401 MUST NOT be attributed to B; B may only record its own invalid_output.
    call_idx = {"n": 0}

    class _Stage2AuthThenFallbackOverlongLLM:
        async def ainvoke(self, _prompt: str, **_kwargs):
            call_idx["n"] += 1
            if call_idx["n"] == 1:
                return SimpleNamespace(content=json.dumps({"summary": "OVERLONG-A"}))
            if call_idx["n"] == 2:
                active_cfg.clear()
                active_cfg.update(cfg_b)
                raise _StatusError("Unauthorized", status_code=401)
            return SimpleNamespace(content=json.dumps({"summary": "OVERLONG-B"}))

        async def aclose(self):
            return None

    monkeypatch.setattr("memory.recent.create_chat_llm", lambda *_a, **_kw: _Stage2AuthThenFallbackOverlongLLM())
    mgr.enforce_hard_cap = AsyncMock(return_value="skipped")

    with patch.object(memory_server.runtime, "recent_history_manager", mgr), patch.object(
        memory_server.runtime, "_config_manager", mgr._config_manager,
    ), patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server.review._compress_backup_snapshot(name, _history("s2-overlong", 6), (False, "en"), None)

    health_b = alerts.get_summary_health(config_signature=sig_b)
    assert health_b["reason"] == alerts.REASON_INVALID_OUTPUT
    assert health_b["reason"] != alerts.REASON_AUTH_OR_QUOTA
    assert health_b["active_alert"] is None
    assert mgr.get_last_compress_failure(name)["config_signature"] == sig_b

    # Case 2: Stage-1 (A) returns OVERLONG -> Stage-2 (A) fails with 401 and switches
    # active config to B (which currently has an active failure) -> fallback Stage-1 (B)
    # returns a short summary -> recovers cleanly under B!
    alerts._reset_for_tests()
    alerts.record_summary_failure(
        "OtherChar", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_b, current_config_signature=sig_b,
    )
    active_cfg.clear()
    active_cfg.update(cfg_a)
    call_idx["n"] = 0

    class _Stage2AuthThenFallbackShortLLM:
        async def ainvoke(self, _prompt: str, **_kwargs):
            call_idx["n"] += 1
            if call_idx["n"] == 1:
                return SimpleNamespace(content=json.dumps({"summary": "OVERLONG-A"}))
            if call_idx["n"] == 2:
                active_cfg.clear()
                active_cfg.update(cfg_b)
                raise _StatusError("Unauthorized", status_code=401)
            return SimpleNamespace(content=json.dumps({"summary": "concise summary from B"}))

        async def aclose(self):
            return None

    monkeypatch.setattr("memory.recent.create_chat_llm", lambda *_a, **_kw: _Stage2AuthThenFallbackShortLLM())
    mgr.merge_backup_memo = AsyncMock(return_value="moot")

    with patch.object(memory_server.runtime, "recent_history_manager", mgr), patch.object(
        memory_server.runtime, "_config_manager", mgr._config_manager,
    ), patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server.review._compress_backup_snapshot(name, _history("s2-recover", 6), (False, "en"), None)

    recovered_b = alerts.get_summary_health(config_signature=sig_b)
    assert recovered_b["healthy"] is True
    assert recovered_b["consecutive_failures"] == 0
    assert sig_a != sig_b
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
def test_stale_hard_cap_trim_reports_trim_while_preserving_new_config_failure():
    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    # New config B already failed with 401.
    alerts.record_summary_failure(
        "CharB",
        alerts.REASON_AUTH_OR_QUOTA,
        config_signature="sig-B",
        current_config_signature="sig-B",
        now_monotonic=100.0,
    )
    assert len(emitted) == 1
    assert emitted[0]["code"] == alerts.ALERT_CONFIG_ERROR

    # An older trim that captured sig-A commits on disk now.
    trim_alert = alerts.record_hard_cap_trimmed(
        "CharA", dropped_count=4, config_signature="sig-A", now_monotonic=110.0,
    )
    assert trim_alert is not None
    assert trim_alert["code"] == alerts.ALERT_HARD_CAP_TRIMMED
    assert trim_alert["details"] == {"dropped_count": 4}
    assert len(emitted) == 2
    assert emitted[1]["code"] == alerts.ALERT_HARD_CAP_TRIMMED

    # Config B's active failure count, reason, affected characters, and recoverable alert stay intact.
    health_b = alerts.get_summary_health(config_signature="sig-B")
    assert health_b["healthy"] is False
    assert health_b["consecutive_failures"] == 1
    assert health_b["reason"] == alerts.REASON_AUTH_OR_QUOTA
    assert health_b["active_alert"]["code"] == alerts.ALERT_CONFIG_ERROR
    assert health_b["hard_cap_trimmed_at"] is not None
    assert health_b["affected_characters"] == ["CharB"]

    # Split-process mode also retains both alerts without wiping sig-B.
    alerts._reset_for_tests()
    alerts.record_summary_failure(
        "CharB",
        alerts.REASON_AUTH_OR_QUOTA,
        config_signature="sig-B",
        current_config_signature="sig-B",
        now_monotonic=200.0,
    )
    alerts.record_hard_cap_trimmed("CharA", dropped_count=4, config_signature="sig-A", now_monotonic=210.0)
    pending = alerts.get_split_process_summary_alerts(config_signature="sig-B")
    assert [a["code"] for a in pending] == [alerts.ALERT_CONFIG_ERROR, alerts.ALERT_HARD_CAP_TRIMMED]
    assert alerts.get_summary_health(config_signature="sig-B")["consecutive_failures"] == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_mid_broadcast_recovery_stops_subsequent_managers_but_keeps_hard_cap_trim():
    from app.main_server import _register_memory_summary_alert_notice

    sent_a: list[dict] = []
    sent_b: list[dict] = []

    async def _send_a(message: str) -> bool:
        parsed = json.loads(message)
        sent_a.append(parsed)
        # Simulate recovery completing while manager A's socket write is in flight.
        alerts.record_summary_success(config_signature="sig-mid", current_config_signature="sig-mid")
        await asyncio.sleep(0)
        return True

    async def _send_b(message: str) -> bool:
        sent_b.append(json.loads(message))
        return True

    role_state = {
        "CharA": SimpleNamespace(session_manager=SimpleNamespace(send_status=_send_a)),
        "CharB": SimpleNamespace(session_manager=SimpleNamespace(send_status=_send_b)),
    }
    _register_memory_summary_alert_notice(role_state)

    # 1. Recoverable alert: recovery during CharA's send stops CharB from receiving it.
    alerts.record_summary_failure(
        "CharA",
        alerts.REASON_AUTH_OR_QUOTA,
        config_signature="sig-mid",
        current_config_signature="sig-mid",
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert [m["code"] for m in sent_a] == [alerts.ALERT_CONFIG_ERROR]
    assert sent_b == []

    # 2. Historical hard-cap trim is unaffected by recovery and still reaches CharB.
    alerts.record_hard_cap_trimmed("CharA", dropped_count=3, config_signature="sig-mid")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert [m["code"] for m in sent_a] == [alerts.ALERT_CONFIG_ERROR, alerts.ALERT_HARD_CAP_TRIMMED]
    assert [m["code"] for m in sent_b] == [alerts.ALERT_HARD_CAP_TRIMMED]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stale_config_persist_failure_rejected_before_bumping_backoff(tmp_path, monkeypatch):
    from app import memory_server

    name = "PersistStaleChar"
    memory_server.gates._maint_state.pop(name, None)
    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)
    active_cfg = dict(cfg_a)

    mgr, _ = _make_recent_manager(tmp_path, name, api_config=cfg_a)
    mgr._config_manager.get_model_api_config.side_effect = lambda _tier: dict(active_cfg)
    mgr._config_manager.aget_model_api_config = AsyncMock(side_effect=lambda _tier: dict(active_cfg))
    monkeypatch.setattr("memory.recent.asyncio.sleep", AsyncMock())
    monkeypatch.setattr(
        "memory.recent.create_chat_llm",
        lambda *_a, **_kw: _StubLLM([json.dumps({"summary": "ok summary"})]),
    )

    # Case 1: Summary generated under config A, then config switches to B (which already
    # has a recorded state) before merge_backup_memo returns 'failed'.
    async def _fail_merge_after_switch(*_args, **_kwargs):
        active_cfg.clear()
        active_cfg.update(cfg_b)
        alerts.record_summary_failure(
            "OtherChar", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_b, current_config_signature=sig_b,
        )
        return "failed"

    mgr.merge_backup_memo = AsyncMock(side_effect=_fail_merge_after_switch)

    with patch.object(memory_server.runtime, "recent_history_manager", mgr), patch.object(
        memory_server.runtime, "_config_manager", mgr._config_manager,
    ), patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        status = await memory_server.review._compress_backup_snapshot(
            name, _history("persist-stale", 6), (False, "en"), None,
        )

    assert status == "failed"
    assert name not in memory_server.gates._maint_state
    health_b = alerts.get_summary_health(config_signature=sig_b)
    assert health_b["consecutive_failures"] == 1
    assert health_b["reason"] == alerts.REASON_AUTH_OR_QUOTA

    # Case 2: Same-config persist failure STILL increments backoff and records persist_failed.
    alerts._reset_for_tests()
    assert active_cfg["api_key"] == "sk-new-B"
    mgr.merge_backup_memo = AsyncMock(return_value="failed")

    with patch.object(memory_server.runtime, "recent_history_manager", mgr), patch.object(
        memory_server.runtime, "_config_manager", mgr._config_manager,
    ), patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        status2 = await memory_server.review._compress_backup_snapshot(
            name, _history("persist-same", 6), (False, "en"), None,
        )

    assert status2 == "failed"
    assert memory_server.gates._maint_state[name]["compress_backup_fail_attempts"] == 1
    health_same = alerts.get_summary_health(config_signature=sig_b)
    assert health_same["consecutive_failures"] == 1
    assert health_same["reason"] == alerts.REASON_PERSIST_FAILED
    assert sig_a != sig_b
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_server_slow_status_callback_times_out_shielded_and_falls_back(monkeypatch):
    from main_logic import cross_server
    from main_logic.core import notices

    _, cur = notices.peek_prominent_notices()
    if cur:
        notices.drain_prominent_notices(cur)

    monkeypatch.setattr(cross_server, "_SUMMARY_ALERT_SEND_TIMEOUT_S", 0.05)

    release_send = asyncio.Event()
    send_cancelled = False
    send_started = 0
    send_tasks: list[asyncio.Task] = []

    def _slow_status_cb(_msg: str) -> asyncio.Task[bool]:
        async def _deliver() -> bool:
            nonlocal send_started, send_cancelled
            send_started += 1
            try:
                await release_send.wait()
                return True
            except asyncio.CancelledError:
                send_cancelled = True
                raise

        t = asyncio.create_task(_deliver())
        send_tasks.append(t)
        return t

    alert_resp = (
        True,
        "",
        {
            "status": "settled",
            "summary_alerts": [
                {
                    "instance_id": "inst-timeout",
                    "seq": 1,
                    "code": alerts.ALERT_CONFIG_ERROR,
                    "details": {"reason": "auth_or_quota"},
                }
            ],
        },
    )
    responses = [alert_resp, alert_resp]
    monkeypatch.setattr(cross_server, "_post_memory_server", AsyncMock(side_effect=lambda *a, **kw: responses.pop(0)))
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))

    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(
            queue,
            "Lan",
            config={"bullet": False},
            status_callback=_slow_status_cb,
        )
    )
    try:
        # 1st settlement times out waiting for _slow_status_cb -> falls back to prominent notice
        # and advances watermark; 2nd settlement deduplicates seq=1 without calling _slow_status_cb again.
        queue.put_nowait({"type": "system", "data": "renew session"})
        queue.put_nowait({"type": "system", "data": "renew session"})
        done = asyncio.get_running_loop().create_future()
        queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
        await asyncio.wait_for(done, timeout=2.0)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert send_started == 1
    assert send_cancelled is False
    assert len(send_tasks) == 1 and not send_tasks[0].cancelled()
    release_send.set()
    assert await asyncio.wait_for(send_tasks[0], timeout=1.0) is True

    pending, cur2 = notices.peek_prominent_notices()
    assert len(pending) == 1
    assert pending[0]["code"] == f"errors.{alerts.ALERT_CONFIG_ERROR}"
    notices.drain_prominent_notices(cur2)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_server_failed_seq1_does_not_skip_to_seq2_and_retries_batch_in_order(monkeypatch):
    from main_logic import cross_server
    from main_logic.core import notices

    _, cur = notices.peek_prominent_notices()
    if cur:
        notices.drain_prominent_notices(cur)

    batch_resp = (
        True,
        "",
        {
            "status": "settled",
            "summary_alerts": [
                {
                    "instance_id": "inst-batch",
                    "seq": 1,
                    "code": alerts.ALERT_CONFIG_ERROR,
                    "details": {"reason": "auth_or_quota"},
                },
                {
                    "instance_id": "inst-batch",
                    "seq": 2,
                    "code": alerts.ALERT_HARD_CAP_TRIMMED,
                    "details": {"dropped_count": 4},
                },
            ],
        },
    )
    responses = [batch_resp, batch_resp, batch_resp]

    ws_delivered: list[str] = []
    batch_call = {"settlement": 0}
    enqueue_calls = 0

    def _flaky_ws_cb(msg: str) -> bool:
        code = json.loads(msg)["code"]
        if batch_call["settlement"] == 1:
            # First settlement: WS fails for seq=1; seq=2 must NOT even be attempted.
            ws_delivered.append(f"fail:{code}")
            return False
        ws_delivered.append(f"ok:{code}")
        return True

    def _flaky_enqueue(_item, **_kwargs):
        nonlocal enqueue_calls
        enqueue_calls += 1
        # First call (seq=1) fails; subsequent calls would succeed if seq=2 were wrongly tried!
        if enqueue_calls == 1:
            raise RuntimeError("transient prominent notice store error")

    async def _post_stub(*_args, **_kwargs):
        batch_call["settlement"] += 1
        return responses.pop(0)

    monkeypatch.setattr(notices, "enqueue_prominent_notice", _flaky_enqueue)
    monkeypatch.setattr(cross_server, "_post_memory_server", _post_stub)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))

    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(
            queue,
            "Lan",
            config={"bullet": False},
            status_callback=_flaky_ws_cb,
        )
    )
    try:
        # 1: seq=1 fails both WS & fallback -> seq=2 skipped, watermark stays at 0.
        # 2: both seq=1 and seq=2 retried and delivered in order -> watermark advances to 2.
        # 3: both seq=1 and seq=2 deduplicated.
        for _ in range(3):
            queue.put_nowait({"type": "system", "data": "renew session"})
        done = asyncio.get_running_loop().create_future()
        queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
        await asyncio.wait_for(done, timeout=2.0)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert enqueue_calls == 1
    assert ws_delivered == [
        f"fail:{alerts.ALERT_CONFIG_ERROR}",
        f"ok:{alerts.ALERT_CONFIG_ERROR}",
        f"ok:{alerts.ALERT_HARD_CAP_TRIMMED}",
    ]


# ---------------------------------------------------------------------------
# 8. cloud-pr-review regressions (config save notify, dead_letter=False trim
#    guard, healthy config B isolation, split-process trim TTL, shared
#    cross_server watermark & clear_epoch, 429 text narrowing, strict signature)
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_notify_memory_config_changed_endpoint_reconciles_alerts_and_resets_backoff():
    from app import memory_server
    from app.main_server import _register_memory_summary_alert_notice
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    from main_logic.core import notices

    _, cur = notices.peek_prominent_notices()
    if cur:
        notices.drain_prominent_notices(cur)

    name = "NotifySaveChar"
    memory_server.gates._maint_state.pop(name, None)
    snap = _history("notify-save", 6)
    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-bad-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-good-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    active_cfg = dict(cfg_a)

    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(side_effect=lambda _tier: dict(active_cfg))

    async def _send_offline(_msg: str) -> bool:
        return False

    _register_memory_summary_alert_notice(
        {name: SimpleNamespace(session_manager=SimpleNamespace(send_status=_send_offline))}
    )

    with patch.object(memory_server.runtime, "_config_manager", fake_cfg), patch.object(
        memory_server.gates, "_persist_maint_state_locked", MagicMock(),
    ):
        for _ in range(MEMORY_LIVENESS_MAX_ATTEMPTS):
            await memory_server.review._record_compress_backup_failure(
                name, snap, None, config_signature=sig_a,
            )
        alerts.record_summary_failure(
            name, alerts.REASON_AUTH_OR_QUOTA, entered_dead_letter=True,
            config_signature=sig_a, current_config_signature=sig_a,
        )
        await asyncio.sleep(0)
        pending_before, _ = notices.peek_prominent_notices()
        assert any(n["code"] == f"errors.{alerts.ALERT_CONFIG_ERROR}" for n in pending_before)

        # User saves new config B and POST /internal/memory/notify_config_changed fires.
        active_cfg.clear()
        active_cfg.update(cfg_b)
        resp = await memory_server.routes.notify_memory_config_changed()

    assert resp["ok"] is True
    assert resp["changed"] is True
    assert resp["clear_epoch"] >= 1
    assert memory_server.gates._maint_state[name]["compress_backup_fail_attempts"] == 0
    assert alerts.get_summary_health()["healthy"] is True

    pending_after, cur2 = notices.peek_prominent_notices()
    assert not any(n["code"] == f"errors.{alerts.ALERT_CONFIG_ERROR}" for n in pending_after)
    if cur2:
        notices.drain_prominent_notices(cur2)
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_core_api_save_and_subscriptions_notify_memory_server_and_clear_split_notices(monkeypatch):
    from main_logic.core import notices
    from main_routers.config_router import core_config, subscriptions

    _, cur = notices.peek_prominent_notices()
    if cur:
        notices.drain_prominent_notices(cur)

    # 1. Split-process mode (no notice sink): _notify_memory_server_config_changed
    # posts to /internal/memory/notify_config_changed and withdraws recoverable notices
    # while keeping historical trim & unrelated notices intact.
    notices.enqueue_prominent_notice({"code": f"errors.{alerts.ALERT_CONFIG_ERROR}", "message": "stale"})
    notices.enqueue_prominent_notice({"code": f"errors.{alerts.ALERT_HARD_CAP_TRIMMED}", "message": "trim"})
    notices.enqueue_prominent_notice({"code": "notice.keep", "message": "keep"})

    posted_calls: list[tuple[str, float | None]] = []

    class _FakeResp:
        is_success = True
        status_code = 200

        def json(self):
            return {"ok": True, "changed": True, "clear_epoch": 2}

    class _FakeInternalClient:
        async def post(self, url: str, *args, timeout=None, **kwargs):
            posted_calls.append((url, timeout))
            return _FakeResp()

    def _forbid_new_async_client(*_args, **_kwargs):
        raise AssertionError("_notify_memory_server_config_changed must reuse get_internal_http_client()")

    monkeypatch.setattr(httpx, "AsyncClient", _forbid_new_async_client)
    monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: _FakeInternalClient())
    changed = await core_config._notify_memory_server_config_changed()
    assert changed is True
    assert any(u.endswith("/internal/memory/notify_config_changed") and t == 2.0 for u, t in posted_calls)

    remaining, cur2 = notices.peek_prominent_notices()
    remaining_codes = [n["code"] for n in remaining]
    assert f"errors.{alerts.ALERT_CONFIG_ERROR}" not in remaining_codes
    assert f"errors.{alerts.ALERT_HARD_CAP_TRIMMED}" in remaining_codes
    assert "notice.keep" in remaining_codes
    notices.drain_prominent_notices(cur2)

    # 2. subscriptions._changed invokes both _notify_agent_server and _notify_memory_server.
    sub_events: list[str] = []

    async def _fake_agent():
        sub_events.append("agent")

    async def _fake_mem():
        sub_events.append("memory")

    monkeypatch.setattr(subscriptions, "_notify_agent_server", _fake_agent)
    monkeypatch.setattr(subscriptions, "_notify_memory_server", _fake_mem)
    monkeypatch.setattr(subscriptions, "_status", lambda: {"plans": [], "state": {}, "tiers": {}})
    await subscriptions._changed()
    assert sub_events == ["agent", "memory"]

    # 3. core_config.py calls _notify_memory_server_config_changed BEFORE reload_page.
    src = (ROOT / "main_routers" / "config_router" / "core_config.py").read_text(encoding="utf-8")
    notify_idx = src.index("await _notify_memory_server_config_changed()")
    reload_idx = src.index('"type": "reload_page"')
    assert notify_idx < reload_idx


@pytest.mark.unit
@pytest.mark.asyncio
async def test_dead_letter_false_trim_aborts_after_config_change_and_enforce_hard_cap_uses_passed_sig(
    tmp_path, monkeypatch,
):
    from app import memory_server
    import memory.recent as recent_module

    name = "TrimConfigGuardChar"
    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)

    mgr, recent_path = _make_recent_manager(tmp_path, name, api_config=cfg_b)
    mgr.enforce_hard_cap = AsyncMock(return_value="committed")

    # 1. dead_letter=False trim triggered under sig_a sees active config is now sig_b
    # after acquiring settle_lock -> MUST abort without calling enforce_hard_cap!
    with patch.object(memory_server.runtime, "recent_history_manager", mgr), patch.object(
        memory_server.runtime, "_config_manager", mgr._config_manager,
    ):
        outcome = await memory_server.review._trim_backup_if_current(
            name, _history("trim-abort", 6), None, dead_letter=False, request_config_signature=sig_a,
        )
    assert outcome is None
    mgr.enforce_hard_cap.assert_not_awaited()

    # 2. enforce_hard_cap(..., alert_config_signature=sig_a) passes sig_a (NOT live sig_b)
    # to record_hard_cap_trimmed, and alert_config_signature="" sets source_unknown=True so
    # it does not borrow an unrelated current fault reason!
    mgr2, path2 = _make_recent_manager(tmp_path / "sub", name, api_config=cfg_b)
    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", lambda *a, **kw: None)
    monkeypatch.setattr(recent_module, "RECENT_HARD_CAP_TOKENS", 10)
    history = [HumanMessage(content="word " * 12) for _ in range(8)]
    Path(path2).parent.mkdir(parents=True, exist_ok=True)
    Path(path2).write_text(json.dumps(messages_to_dict(history), ensure_ascii=False), encoding="utf-8")

    # Active config B is healthy (no failures).
    alerts.reconcile_config_signature(sig_b)
    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    status = await mgr2.enforce_hard_cap(name, notify_alert=True, alert_config_signature=sig_a)
    assert status == "committed"
    assert len(emitted) == 1
    assert emitted[0]["code"] == alerts.ALERT_HARD_CAP_TRIMMED
    health_b = alerts.get_summary_health(config_signature=sig_b)
    assert health_b["healthy"] is True
    assert health_b["active_alert"] is None
    assert health_b["affected_characters"] == []
    assert health_b["hard_cap_trimmed_at"] is not None

    # Unknown source (legacy dead-letter with alert_config_signature="") never borrows current reason.
    alerts._reset_for_tests()
    emitted.clear()
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))
    alerts.record_summary_failure(
        "OtherChar", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_b, current_config_signature=sig_b,
    )
    Path(path2).write_text(json.dumps(messages_to_dict(history), ensure_ascii=False), encoding="utf-8")
    status2 = await mgr2.enforce_hard_cap(name, notify_alert=True, alert_config_signature="")
    assert status2 == "committed"
    trim_msg = next(m for m in emitted if m["code"] == alerts.ALERT_HARD_CAP_TRIMMED)
    assert "reason" not in trim_msg["details"]


@pytest.mark.unit
def test_stale_hard_cap_trim_keeps_healthy_new_config_b_healthy():
    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    # New config B is healthy (active_alert is None, 0 failures).
    alerts.reconcile_config_signature("sig-B")
    assert alerts.get_summary_health(config_signature="sig-B")["healthy"] is True

    # Historical trim carrying old sig-A arrives after switching to healthy sig-B.
    trim_alert = alerts.record_hard_cap_trimmed(
        "CharA", dropped_count=5, config_signature="sig-A", now_monotonic=100.0,
    )
    assert trim_alert is not None
    assert trim_alert["code"] == alerts.ALERT_HARD_CAP_TRIMMED
    assert len(emitted) == 1

    health_b = alerts.get_summary_health(config_signature="sig-B")
    assert health_b["healthy"] is True
    assert health_b["active_alert"] is None
    assert health_b["affected_characters"] == []
    assert health_b["hard_cap_trimmed_at"] is not None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_split_process_historical_hard_cap_trim_expires_after_ttl(monkeypatch):
    from app import memory_server

    sig = "sig-ttl"
    alerts.record_summary_failure(
        "Lan", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig, current_config_signature=sig, now_monotonic=100.0,
    )
    alerts.record_hard_cap_trimmed("Lan", dropped_count=4, config_signature=sig, now_monotonic=105.0)
    alerts.record_summary_success(config_signature=sig, current_config_signature=sig)

    # Before TTL (600s): historical trim remains queued for split-process delivery.
    assert alerts.has_split_process_summary_alerts(now_monotonic=704.0) is True
    still_there = alerts.get_split_process_summary_alerts(config_signature=sig, now_monotonic=704.0)
    assert [a["code"] for a in still_there] == [alerts.ALERT_HARD_CAP_TRIMMED]

    # Once TTL elapses: pruned automatically and O(1) healthy fast-path returns False!
    assert alerts.has_split_process_summary_alerts(now_monotonic=705.0) is False
    assert alerts.get_split_process_summary_alerts(config_signature=sig, now_monotonic=705.0) == []

    # Controllable monotonic clock through routes._attach_split_process_summary_alert
    # (zero wall-clock flakiness): attached before boundary, evicted at boundary.
    from tests.fake_clock import patch_module_clock

    fake_clock = {"t": 1000.0}
    patch_module_clock(monkeypatch, alerts, monotonic=lambda: fake_clock["t"])
    alerts._reset_for_tests(cooldown_seconds=600.0, instance_id="inst-ttl-clock")
    alerts.record_hard_cap_trimmed("Lan", dropped_count=2, config_signature=sig)
    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(
        return_value={"model": "m1", "base_url": "https://api.example/v1", "api_key": "sk-1"}
    )
    with patch.object(memory_server.runtime, "_config_manager", fake_cfg):
        fake_clock["t"] = 1599.0
        assert alerts.has_split_process_summary_alerts() is True
        attached_before = await memory_server.routes._attach_split_process_summary_alert({"status": "settled"})
        assert [a["code"] for a in attached_before["summary_alerts"]] == [alerts.ALERT_HARD_CAP_TRIMMED]

        fake_clock["t"] = 1600.0
        assert alerts.has_split_process_summary_alerts() is False
        attached_after = await memory_server.routes._attach_split_process_summary_alert({"status": "settled"})
    assert "summary_alerts" not in attached_after
    assert "summary_alert" not in attached_after


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_server_shared_watermark_and_clear_epoch_prevent_replay_and_stale_delete(monkeypatch):
    from main_logic import cross_server
    from main_logic.core import notices

    _, cur = notices.peek_prominent_notices()
    if cur:
        notices.drain_prominent_notices(cur)

    # Part A: Shared process-level watermark prevents cross-character & recreated-connector replay.
    trim_resp = (
        True,
        "",
        {
            "status": "settled",
            "summary_alert_instance_id": "inst-shared",
            "summary_alert_clear_epoch": 1,
            "summary_alerts": [
                {
                    "instance_id": "inst-shared",
                    "seq": 1,
                    "code": alerts.ALERT_HARD_CAP_TRIMMED,
                    "details": {"dropped_count": 3},
                }
            ],
        },
    )
    delivered_by_connector: list[tuple[str, str]] = []
    monkeypatch.setattr(cross_server, "_post_memory_server", AsyncMock(return_value=trim_resp))
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))

    for char_name in ("CharA", "CharB", "CharA"):
        q: asyncio.Queue = asyncio.Queue()
        t = asyncio.create_task(
            cross_server.run_sync_connector(
                q,
                char_name,
                config={"bullet": False},
                status_callback=lambda raw, c=char_name: delivered_by_connector.append((c, json.loads(raw)["code"])),
            )
        )
        try:
            q.put_nowait({"type": "system", "data": "renew session"})
            done = asyncio.get_running_loop().create_future()
            q.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
            await asyncio.wait_for(done, timeout=2.0)
        finally:
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t

    assert delivered_by_connector == [("CharA", alerts.ALERT_HARD_CAP_TRIMMED)]

    # Part B: Delayed stale healthy response from Connector A (clear_epoch=1) MUST NOT delete
    # Connector B's newer enqueued recoverable failure notice (enqueued at clear_epoch=1);
    # only a genuine recovery with clear_epoch=2 withdraws it!
    cross_server.reset_split_process_summary_alert_state()
    seq_responses = [
        # 1. Connector A enqueues Failure #1 at epoch=0
        (
            True,
            "",
            {
                "status": "settled",
                "summary_alert_instance_id": "inst-epoch",
                "summary_alert_clear_epoch": 0,
                "summary_alerts": [
                    {
                        "instance_id": "inst-epoch",
                        "seq": 1,
                        "code": alerts.ALERT_CONFIG_ERROR,
                        "details": {"reason": "auth_or_quota"},
                    }
                ],
            },
        ),
        # 2. Failure #1 recovered (epoch=1) and Failure #2 started at epoch=1; Connector B enqueues seq=2
        (
            True,
            "",
            {
                "status": "settled",
                "summary_alert_instance_id": "inst-epoch",
                "summary_alert_clear_epoch": 1,
                "summary_alerts": [
                    {
                        "instance_id": "inst-epoch",
                        "seq": 2,
                        "code": alerts.ALERT_FAILED_REPEATEDLY,
                        "details": {"reason": "rate_limit_or_network"},
                    }
                ],
            },
        ),
        # 3. Connector A's delayed healthy response from Recovery #1 (epoch=1, no alerts) arrives late!
        (
            True,
            "",
            {
                "status": "settled",
                "summary_alert_instance_id": "inst-epoch",
                "summary_alert_clear_epoch": 1,
            },
        ),
        # 4. Genuine Recovery #2 (epoch=2, no alerts) arrives!
        (
            True,
            "",
            {
                "status": "settled",
                "summary_alert_instance_id": "inst-epoch",
                "summary_alert_clear_epoch": 2,
            },
        ),
    ]
    monkeypatch.setattr(cross_server, "_post_memory_server", AsyncMock(side_effect=lambda *a, **kw: seq_responses.pop(0)))

    async def _run_one_settlement(char_name: str) -> None:
        q2: asyncio.Queue = asyncio.Queue()
        t2 = asyncio.create_task(
            cross_server.run_sync_connector(
                q2,
                char_name,
                config={"bullet": False},
                status_callback=lambda _raw: False,
            )
        )
        try:
            q2.put_nowait({"type": "system", "data": "renew session"})
            done2 = asyncio.get_running_loop().create_future()
            q2.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done2})
            await asyncio.wait_for(done2, timeout=2.0)
        finally:
            t2.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t2

    await _run_one_settlement("CharA")
    await _run_one_settlement("CharB")
    # Delayed epoch=1 healthy response MUST NOT clear Failure #2 (enqueued at epoch=1)!
    await _run_one_settlement("CharA")
    still_queued, _ = notices.peek_prominent_notices()
    assert any(n["code"] == f"errors.{alerts.ALERT_FAILED_REPEATEDLY}" for n in still_queued)

    # Genuine Recovery #2 (epoch=2 > 1) withdraws recoverable notices cleanly.
    await _run_one_settlement("CharB")
    after_recovery, cur3 = notices.peek_prominent_notices()
    assert not any(n["code"] in alerts.RECOVERABLE_PROMINENT_NOTICE_CODES for n in after_recovery)
    if cur3:
        notices.drain_prominent_notices(cur3)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("exc", "expected_reason"),
    [
        (
            _StatusError("Upgrade your billing tier; rate limit exceeded", status_code=429),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (
            _StatusError("Too many requests (100 RPM). See https://openrouter.ai/settings/billing", status_code=429),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (
            _StatusError("Throttled at 60 QPS; visit https://proxy.example/billing", status_code=429),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (
            _StatusError("Please visit https://proxy.example/billing for higher limits", status_code=429),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (
            _StatusError("Billing hard limit reached", status_code=429),
            alerts.REASON_AUTH_OR_QUOTA,
        ),
        (
            _StatusError("You exceeded your current quota, please check your plan and billing details", status_code=429),
            alerts.REASON_AUTH_OR_QUOTA,
        ),
    ],
)
def test_429_without_structured_code_narrows_billing_and_prefers_rate_limit_phrases(exc, expected_reason):
    assert alerts.classify_summary_exception(exc) == expected_reason


@pytest.mark.unit
@pytest.mark.asyncio
async def test_config_signature_includes_is_custom_and_strict_read_failure_preserves_fault():
    base = {
        "provider_type": "openai_compatible",
        "api_protocol": "openai_compatible",
        "model": "llama3",
        "base_url": "http://127.0.0.1:11434/v1",
        "api_key": "",
        "is_custom": False,
    }
    custom = dict(base, is_custom=True)
    assert alerts.compute_memory_config_signature(base) != alerts.compute_memory_config_signature(custom)

    # Strict config_manager failing JSON parse returns "" so GET /summary_health never wipes active 401!
    alerts.record_summary_failure(
        "Lan", alerts.REASON_AUTH_OR_QUOTA, config_signature="sig-real-A", current_config_signature="sig-real-A",
    )

    class _CorruptStrictConfigManager:
        def get_core_config(self, *, strict: bool = False):
            if strict:
                raise json.JSONDecodeError("Expecting value", "{bad", 0)
            return {"DEFAULT": True}

        async def aget_model_api_config(self, model_type: str, *, core_config: dict | None = None):
            return {"model": "default-fallback", "base_url": "https://default.example/v1", "api_key": ""}

    corrupt_sig = await alerts.aget_memory_config_signature(_CorruptStrictConfigManager())
    assert corrupt_sig == ""
    health = alerts.get_summary_health(config_signature=corrupt_sig)
    assert health["healthy"] is False
    assert health["consecutive_failures"] == 1
    assert health["reason"] == alerts.REASON_AUTH_OR_QUOTA

    # Valid strict read passes strict core_config snapshot into aget_model_api_config("memory", core_config=...).
    received_snapshots: list[dict | None] = []

    class _ValidStrictConfigManager:
        def get_core_config(self, *, strict: bool = False):
            assert strict is True
            return {"ENABLE_CUSTOM_API": True}

        async def aget_model_api_config(self, model_type: str, *, core_config: dict | None = None):
            received_snapshots.append(core_config)
            return dict(custom)

    valid_sig = await alerts.aget_memory_config_signature(_ValidStrictConfigManager())
    assert valid_sig == alerts.compute_memory_config_signature(custom)
    assert received_snapshots == [{"ENABLE_CUSTOM_API": True}]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_split_process_clear_epoch_reconciliation_races_on_notify_and_delayed_alerts(monkeypatch):
    from main_logic import cross_server
    from main_logic.core import notices
    from main_routers.config_router import core_config

    _, cur = notices.peek_prominent_notices()
    if cur:
        notices.drain_prominent_notices(cur)

    def _patch_notify_response(payload: dict):
        class _Resp:
            is_success = True
            status_code = 200

            def json(self):
                return dict(payload)

        class _Client:
            async def post(self, *args, **kwargs):
                return _Resp()

        monkeypatch.setattr("utils.internal_http_client.get_internal_http_client", lambda: _Client())

    async def _run_settlement(resp_payload: dict, *, status_cb=None):
        monkeypatch.setattr(
            cross_server,
            "_post_memory_server",
            AsyncMock(return_value=(True, "", resp_payload)),
        )
        monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
        q: asyncio.Queue = asyncio.Queue()
        t = asyncio.create_task(
            cross_server.run_sync_connector(
                q,
                "Lan",
                config={"bullet": False},
                status_callback=status_cb if status_cb is not None else (lambda _raw: False),
            )
        )
        try:
            q.put_nowait({"type": "system", "data": "renew session"})
            done = asyncio.get_running_loop().create_future()
            q.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
            await asyncio.wait_for(done, timeout=2.0)
        finally:
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t

    # (a) Enqueue recoverable alert at epoch=0 while WS is offline.
    await _run_settlement(
        {
            "status": "settled",
            "summary_alert_instance_id": "inst-race2",
            "summary_alert_clear_epoch": 0,
            "summary_alerts": [
                {
                    "instance_id": "inst-race2",
                    "seq": 1,
                    "code": alerts.ALERT_CONFIG_ERROR,
                    "details": {"reason": "auth_or_quota"},
                }
            ],
        }
    )
    assert any(n["code"] == f"errors.{alerts.ALERT_CONFIG_ERROR}" for n in notices.peek_prominent_notices()[0])

    # changed=False & clear_epoch=0 (no config change) MUST keep the valid epoch=0 notice.
    _patch_notify_response({"ok": True, "changed": False, "instance_id": "inst-race2", "clear_epoch": 0})
    await core_config._notify_memory_server_config_changed()
    assert any(n["code"] == f"errors.{alerts.ALERT_CONFIG_ERROR}" for n in notices.peek_prominent_notices()[0])

    # changed=False & clear_epoch=1 (concurrent /summary_health reconciled first) MUST withdraw epoch=0 notice!
    _patch_notify_response({"ok": True, "changed": False, "instance_id": "inst-race2", "clear_epoch": 1})
    await core_config._notify_memory_server_config_changed()
    assert not any(
        n["code"] in alerts.RECOVERABLE_PROMINENT_NOTICE_CODES for n in notices.peek_prominent_notices()[0]
    )

    # (c) Now max_clear_epoch["inst-race2"] == 1: a delayed pre-save epoch=0 response carrying an
    # unseen recoverable seq=2 MUST be dropped (neither delivered to WS nor enqueued), whereas a
    # historical hard-cap trim alert at epoch=0 still delivers!
    ws_received: list[str] = []
    await _run_settlement(
        {
            "status": "settled",
            "summary_alert_instance_id": "inst-race2",
            "summary_alert_clear_epoch": 0,
            "summary_alerts": [
                {
                    "instance_id": "inst-race2",
                    "seq": 2,
                    "code": alerts.ALERT_CONFIG_ERROR,
                    "details": {"reason": "auth_or_quota"},
                },
                {
                    "instance_id": "inst-race2",
                    "seq": 3,
                    "code": alerts.ALERT_HARD_CAP_TRIMMED,
                    "details": {"dropped_count": 2},
                },
            ],
        },
        status_cb=lambda raw: ws_received.append(json.loads(raw)["code"]) or True,
    )
    assert ws_received == [alerts.ALERT_HARD_CAP_TRIMMED]
    assert not any(
        n["code"] in alerts.RECOVERABLE_PROMINENT_NOTICE_CODES for n in notices.peek_prominent_notices()[0]
    )

    # (b) A brand-new sig-B failure enqueued at epoch=1 MUST NOT be deleted when a late
    # changed=True, clear_epoch=1 notify response returns!
    await _run_settlement(
        {
            "status": "settled",
            "summary_alert_instance_id": "inst-race2",
            "summary_alert_clear_epoch": 1,
            "summary_alerts": [
                {
                    "instance_id": "inst-race2",
                    "seq": 4,
                    "code": alerts.ALERT_CONFIG_ERROR,
                    "details": {"reason": "model_or_endpoint"},
                }
            ],
        }
    )
    _patch_notify_response({"ok": True, "changed": True, "instance_id": "inst-race2", "clear_epoch": 1})
    await core_config._notify_memory_server_config_changed()
    remaining, cur2 = notices.peek_prominent_notices()
    assert any(n["code"] == f"errors.{alerts.ALERT_CONFIG_ERROR}" for n in remaining)
    if cur2:
        notices.drain_prominent_notices(cur2)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_free_api_protocol_config_and_clear_backup_failure_config_sig_fast_path():
    from app import memory_server

    # Free-tier text slots expose api_protocol == "free" without api_type; empty api_key is valid.
    assert (
        alerts.classify_summary_config_error(
            {"api_protocol": "free", "api_key": "", "model": "free", "base_url": "https://free.example/v1"}
        )
        is None
    )
    assert (
        alerts.classify_summary_config_error({"api_protocol": "free", "api_key": "", "model": "free"})
        != "missing memory model api_key"
    )

    # _clear_compress_backup_failure lock-free fast-path must also clear when only
    # compress_backup_config_sig is populated in maint_state.
    name = "SigOnlyClearChar"
    memory_server.gates._maint_state[name] = {
        "compress_backup_fail_attempts": 0,
        "compress_backup_fail_fp": None,
        "compress_backup_config_sig": "sig-stale-only",
    }
    try:
        with patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
            await memory_server.review._clear_compress_backup_failure(name)
        assert memory_server.gates._maint_state[name]["compress_backup_config_sig"] is None
    finally:
        memory_server.gates._maint_state.pop(name, None)


# ---------------------------------------------------------------------------
# 9. CodeRabbit R4 regressions (strict-read failure stale guard, source_unknown
#    historical-only trim, 429 quota-over-rate-limit text, fallback epoch race &
#    stranded epoch=0 replacement, pre-commit config-change abort, reset_for_tests)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_strict_read_failure_empty_current_sig_protects_known_config_b_from_late_config_a():
    # Config B is confirmed active and has an active 401 failure.
    alerts.record_summary_failure(
        "CharB",
        alerts.REASON_AUTH_OR_QUOTA,
        config_signature="sig-B",
        current_config_signature="sig-B",
        now_monotonic=100.0,
    )
    assert alerts.get_summary_health()["consecutive_failures"] == 1

    # Strict config read fails (returns "") when a late Config A failure arrives ->
    # MUST NOT clear or overwrite Config B's fault state!
    late_fail = alerts.record_summary_failure(
        "CharA",
        alerts.REASON_MODEL_OR_ENDPOINT,
        config_signature="sig-A",
        current_config_signature="",
        now_monotonic=110.0,
    )
    assert late_fail is None
    health_after_a_fail = alerts.get_summary_health()
    assert health_after_a_fail["healthy"] is False
    assert health_after_a_fail["consecutive_failures"] == 1
    assert health_after_a_fail["reason"] == alerts.REASON_AUTH_OR_QUOTA
    assert health_after_a_fail["affected_characters"] == ["CharB"]

    # Strict config read fails (returns "") when a late Config A success arrives ->
    # MUST NOT clear Config B's active 401 outage!
    cleared_by_a = alerts.record_summary_success(
        config_signature="sig-A",
        current_config_signature="",
    )
    assert cleared_by_a is False
    assert alerts.get_summary_health()["healthy"] is False
    assert alerts.get_summary_health()["consecutive_failures"] == 1

    # Matching Config B failure/success still settles normally even during a transient read error!
    alerts.record_summary_failure(
        "CharB2",
        alerts.REASON_AUTH_OR_QUOTA,
        config_signature="sig-B",
        current_config_signature="",
        now_monotonic=120.0,
    )
    assert alerts.get_summary_health()["consecutive_failures"] == 2
    cleared_by_b = alerts.record_summary_success(
        config_signature="sig-B",
        current_config_signature="",
    )
    assert cleared_by_b is True
    assert alerts.get_summary_health()["healthy"] is True


@pytest.mark.unit
def test_source_unknown_hard_cap_trim_is_historical_only_for_both_healthy_and_faulted_configs():
    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    # 1. Active config B has a 401 fault -> source_unknown trim emits historical alert
    # without adding old character to affected_characters or overwriting B's 401 active_alert.
    alerts.record_summary_failure(
        "CharB",
        alerts.REASON_AUTH_OR_QUOTA,
        config_signature="sig-B",
        current_config_signature="sig-B",
        now_monotonic=100.0,
    )
    trim1 = alerts.record_hard_cap_trimmed(
        "LegacyCharA", dropped_count=6, config_signature="", source_unknown=True, now_monotonic=110.0,
    )
    assert trim1 is not None and trim1["code"] == alerts.ALERT_HARD_CAP_TRIMMED
    assert trim1["details"] == {"dropped_count": 6}
    health_faulted = alerts.get_summary_health(config_signature="sig-B")
    assert health_faulted["active_alert"]["code"] == alerts.ALERT_CONFIG_ERROR
    assert health_faulted["affected_characters"] == ["CharB"]
    assert health_faulted["hard_cap_trimmed_at"] is not None

    # 2. Active config B is healthy -> source_unknown trim still reports trim while keeping B healthy.
    alerts._reset_for_tests()
    emitted.clear()
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))
    alerts.reconcile_config_signature("sig-B")
    trim2 = alerts.record_hard_cap_trimmed(
        "LegacyCharA", dropped_count=3, config_signature="", source_unknown=True, now_monotonic=200.0,
    )
    assert trim2 is not None and trim2["code"] == alerts.ALERT_HARD_CAP_TRIMMED
    assert len(emitted) == 1
    health_ok = alerts.get_summary_health(config_signature="sig-B")
    assert health_ok["healthy"] is True
    assert health_ok["active_alert"] is None
    assert health_ok["affected_characters"] == []
    assert health_ok["hard_cap_trimmed_at"] is not None


@pytest.mark.unit
@pytest.mark.parametrize(
    ("exc", "expected_reason"),
    [
        (
            _StatusError("Rate limit reached: you exceeded your current quota", status_code=429),
            alerts.REASON_AUTH_OR_QUOTA,
        ),
        (
            _StatusError("Too many requests: insufficient balance, please top up", status_code=429),
            alerts.REASON_AUTH_OR_QUOTA,
        ),
        (
            _StatusError("429 Requests per minute quota exceeded; retry after 1 second", status_code=429),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (
            _StatusError("429 Tokens per minute quota exceeded; try again shortly", status_code=429),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
        (
            _StatusError("429 Quota exceeded", status_code=429),
            alerts.REASON_AUTH_OR_QUOTA,
        ),
        (
            _StatusError("Rate limit exceeded (RPM). Upgrade your billing plan.", status_code=429),
            alerts.REASON_RATE_LIMIT_OR_NETWORK,
        ),
    ],
)
def test_429_unstructured_explicit_quota_precedes_rate_limit_while_billing_upgrade_stays_retryable(
    exc, expected_reason,
):
    assert alerts.classify_summary_exception(exc) == expected_reason


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_server_fallback_rechecks_epoch_after_ws_wait_and_replaces_stranded_epoch0(monkeypatch):
    from main_logic import cross_server
    from main_logic.core import notices

    _, cur = notices.peek_prominent_notices()
    if cur:
        notices.drain_prominent_notices(cur)

    # Case 1: While awaiting status_callback for epoch=0 recoverable alert (seq=1),
    # config-save reconciliation advances clear_epoch to 1. When status_callback returns False,
    # fallback MUST drop seq=1 (no prominent notice, watermark NOT advanced), while seq=2
    # historical hard-cap trim in the same batch still enqueues!
    async def _ws_fails_after_reconcile(raw_msg: str) -> bool:
        code = json.loads(raw_msg)["code"]
        if code == alerts.ALERT_CONFIG_ERROR:
            cross_server.reconcile_split_process_recoverable_notices("inst-cb-race", 1)
        return False

    batch = {
        "status": "settled",
        "summary_alert_instance_id": "inst-cb-race",
        "summary_alert_clear_epoch": 0,
        "summary_alerts": [
            {
                "instance_id": "inst-cb-race",
                "seq": 1,
                "code": alerts.ALERT_CONFIG_ERROR,
                "details": {"reason": "auth_or_quota"},
            },
            {
                "instance_id": "inst-cb-race",
                "seq": 2,
                "code": alerts.ALERT_HARD_CAP_TRIMMED,
                "details": {"dropped_count": 3},
            },
        ],
    }
    monkeypatch.setattr(cross_server, "_post_memory_server", AsyncMock(return_value=(True, "", batch)))
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))

    q: asyncio.Queue = asyncio.Queue()
    t = asyncio.create_task(
        cross_server.run_sync_connector(q, "Lan", config={"bullet": False}, status_callback=_ws_fails_after_reconcile)
    )
    try:
        q.put_nowait({"type": "system", "data": "renew session"})
        done = asyncio.get_running_loop().create_future()
        q.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
        await asyncio.wait_for(done, timeout=2.0)
    finally:
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t

    pending1, cur1 = notices.peek_prominent_notices()
    assert [n["code"] for n in pending1] == [f"errors.{alerts.ALERT_HARD_CAP_TRIMMED}"]
    notices.drain_prominent_notices(cur1)

    # Case 2: Unacked epoch=0 recoverable notice is replaced BEFORE enqueueing a newer epoch=1
    # recoverable alert (preserving historical trim & unrelated notices), so epoch=0 is never
    # stranded behind tracked_epoch=1!
    cross_server.reset_split_process_summary_alert_state()
    notices.enqueue_prominent_notice({"code": "notice.unrelated", "message": "keep"})
    notices.enqueue_prominent_notice({"code": f"errors.{alerts.ALERT_HARD_CAP_TRIMMED}", "message": "trim"})

    responses = [
        (
            True,
            "",
            {
                "status": "settled",
                "summary_alert_instance_id": "inst-replace",
                "summary_alert_clear_epoch": 0,
                "summary_alerts": [
                    {
                        "instance_id": "inst-replace",
                        "seq": 1,
                        "code": alerts.ALERT_CONFIG_ERROR,
                        "details": {"reason": "auth_or_quota"},
                    }
                ],
            },
        ),
        (
            True,
            "",
            {
                "status": "settled",
                "summary_alert_instance_id": "inst-replace",
                "summary_alert_clear_epoch": 1,
                "summary_alerts": [
                    {
                        "instance_id": "inst-replace",
                        "seq": 2,
                        "code": alerts.ALERT_FAILED_REPEATEDLY,
                        "details": {"reason": "rate_limit_or_network"},
                    }
                ],
            },
        ),
    ]
    monkeypatch.setattr(cross_server, "_post_memory_server", AsyncMock(side_effect=lambda *a, **kw: responses.pop(0)))
    q2: asyncio.Queue = asyncio.Queue()
    t2 = asyncio.create_task(
        cross_server.run_sync_connector(q2, "Lan", config={"bullet": False}, status_callback=lambda _raw: False)
    )
    try:
        q2.put_nowait({"type": "system", "data": "renew session"})
        q2.put_nowait({"type": "system", "data": "renew session"})
        done2 = asyncio.get_running_loop().create_future()
        q2.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done2})
        await asyncio.wait_for(done2, timeout=2.0)
    finally:
        t2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t2

    pending2, cur2 = notices.peek_prominent_notices()
    codes2 = [n["code"] for n in pending2]
    assert f"errors.{alerts.ALERT_CONFIG_ERROR}" not in codes2
    assert f"errors.{alerts.ALERT_FAILED_REPEATEDLY}" in codes2
    assert f"errors.{alerts.ALERT_HARD_CAP_TRIMMED}" in codes2
    assert "notice.unrelated" in codes2
    notices.drain_prominent_notices(cur2)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_enforce_hard_cap_aborts_when_config_changes_during_tokenization_and_notify_cancels_trim_gate(
    tmp_path, monkeypatch,
):
    from concurrent.futures import Future
    from app import memory_server
    import memory.recent as recent_module

    name = "PreCommitAbortChar"
    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)
    active_cfg = dict(cfg_a)

    mgr, path = _make_recent_manager(tmp_path, name, api_config=cfg_a)
    mgr._config_manager.aget_model_api_config = AsyncMock(side_effect=lambda _tier: dict(active_cfg))
    monkeypatch.setattr(recent_module, "RECENT_HARD_CAP_TOKENS", 10)

    def _switch_config_during_writable_check(*_a, **_kw):
        # Simulate user saving config B while enforce_hard_cap finished tokenization / write check.
        active_cfg.clear()
        active_cfg.update(cfg_b)

    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", _switch_config_during_writable_check)
    history = [HumanMessage(content="word " * 12) for _ in range(8)]
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    raw_before = json.dumps(messages_to_dict(history), ensure_ascii=False)
    Path(path).write_text(raw_before, encoding="utf-8")

    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    status = await mgr.enforce_hard_cap(
        name,
        notify_alert=True,
        alert_config_signature=sig_a,
        abort_on_config_change=True,
    )
    assert status == "skipped"
    assert Path(path).read_text(encoding="utf-8") == raw_before
    assert emitted == []

    # notify_memory_config_changed cancels active pending backup trim_gate futures when config changes.
    alerts._reset_for_tests()
    alerts.reconcile_config_signature(sig_a)
    gate = Future()
    memory_server.review._pending_backup_trims[name] = ([], gate, None, sig_a)
    try:
        with patch.object(memory_server.runtime, "_config_manager", mgr._config_manager):
            resp = await memory_server.routes.notify_memory_config_changed()
        assert resp["changed"] is True
        assert resp["instance_id"] == alerts.get_instance_id()
        assert gate.cancelled() is True
    finally:
        memory_server.review._pending_backup_trims.pop(name, None)
    assert sig_a != sig_b


@pytest.mark.unit
def test_reset_for_tests_restores_default_process_instance_id():
    default_id = alerts._PROCESS_INSTANCE_ID
    alerts._reset_for_tests(instance_id="custom-restart-id")
    assert alerts.get_instance_id() == "custom-restart-id"
    alerts._reset_for_tests()
    assert alerts.get_instance_id() == default_id


# ---------------------------------------------------------------------------
# CodeRabbit R5 regressions: changed=False trim cancel, concurrent fallback
# seq dedup, strict-read empty abort guard, TOCTOU clear_epoch / config_gen
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_notify_config_changed_false_cancels_stale_trim_and_preserves_matching_trim():
    from concurrent.futures import Future
    from app import memory_server

    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)
    assert sig_a != sig_b

    # Another entry point (e.g. GET /summary_health) already reconciled sig_b first.
    alerts.reconcile_config_signature(sig_a)
    alerts.reconcile_config_signature(sig_b)

    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(return_value=dict(cfg_b))

    stale_gate = Future()
    matching_gate = Future()
    stale_name = "StaleTrimChar"
    matching_name = "MatchingTrimChar"
    memory_server.review._pending_backup_trims[stale_name] = ([], stale_gate, None, sig_a)
    memory_server.review._pending_backup_trims[matching_name] = ([], matching_gate, None, sig_b)
    try:
        with patch.object(memory_server.runtime, "_config_manager", fake_cfg):
            resp = await memory_server.routes.notify_memory_config_changed()
        assert resp["ok"] is True
        assert resp["changed"] is False
        assert stale_gate.cancelled() is True
        assert matching_gate.cancelled() is False

        # Empty signature cancels all pending trims.
        assert memory_server.review.cancel_pending_backup_trims("") == 1
        assert matching_gate.cancelled() is True
    finally:
        memory_server.review._pending_backup_trims.pop(stale_name, None)
        memory_server.review._pending_backup_trims.pop(matching_name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_server_concurrent_connectors_fallback_enqueue_dedupes_same_seq(monkeypatch):
    from main_logic import cross_server
    from main_logic.core import notices

    _, cur = notices.peek_prominent_notices()
    if cur:
        notices.drain_prominent_notices(cur)
    cross_server.reset_split_process_summary_alert_state()

    both_in_cb = asyncio.Event()
    release_cb = asyncio.Event()
    in_cb_count = 0

    async def _failing_ws_send(_msg: str) -> bool:
        nonlocal in_cb_count
        in_cb_count += 1
        if in_cb_count == 2:
            both_in_cb.set()
        await release_cb.wait()
        return False

    resp_payload = {
        "status": "settled",
        "summary_alert_instance_id": "inst-concurrent",
        "summary_alert_clear_epoch": 0,
        "summary_alerts": [
            {
                "instance_id": "inst-concurrent",
                "seq": 1,
                "code": alerts.ALERT_CONFIG_ERROR,
                "details": {"reason": "auth_or_quota"},
            }
        ],
    }
    monkeypatch.setattr(cross_server, "_post_memory_server", AsyncMock(return_value=(True, "", resp_payload)))
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))

    q1: asyncio.Queue = asyncio.Queue()
    q2: asyncio.Queue = asyncio.Queue()
    t1 = asyncio.create_task(
        cross_server.run_sync_connector(q1, "CharOne", config={"bullet": False}, status_callback=_failing_ws_send)
    )
    t2 = asyncio.create_task(
        cross_server.run_sync_connector(q2, "CharTwo", config={"bullet": False}, status_callback=_failing_ws_send)
    )
    try:
        done1 = asyncio.get_running_loop().create_future()
        done2 = asyncio.get_running_loop().create_future()
        q1.put_nowait({"type": "system", "data": "renew session"})
        q1.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done1})
        q2.put_nowait({"type": "system", "data": "renew session"})
        q2.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done2})
        await asyncio.wait_for(both_in_cb.wait(), timeout=2.0)
        release_cb.set()
        await asyncio.wait_for(asyncio.gather(done1, done2), timeout=2.0)
    finally:
        release_cb.set()
        t1.cancel()
        t2.cancel()
        for t in (t1, t2):
            with pytest.raises(asyncio.CancelledError):
                await t

    pending, cursor = notices.peek_prominent_notices()
    matching = [n for n in pending if n.get("code") == f"errors.{alerts.ALERT_CONFIG_ERROR}"]
    assert len(matching) == 1
    notices.drain_prominent_notices(cursor)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_enforce_hard_cap_defers_trim_when_strict_config_read_returns_empty(tmp_path, monkeypatch):
    import memory.recent as recent_module

    name = "StrictEmptyAbortChar"
    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)

    mgr, path = _make_recent_manager(tmp_path, name, api_config=cfg_a)
    monkeypatch.setattr(recent_module, "RECENT_HARD_CAP_TOKENS", 10)

    def _failing_strict_core(*, strict: bool = False):
        if strict:
            raise OSError("temporary core_config read failure")
        return {}

    mgr._config_manager.get_core_config = _failing_strict_core

    history = [HumanMessage(content="word " * 12) for _ in range(8)]
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    raw_before = json.dumps(messages_to_dict(history), ensure_ascii=False)
    Path(path).write_text(raw_before, encoding="utf-8")

    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))

    # 1. With _config_manager present and strict read returning "", MUST defer trim ('skipped').
    status_io_err = await mgr.enforce_hard_cap(
        name,
        notify_alert=True,
        alert_config_signature=sig_a,
        abort_on_config_change=True,
    )
    assert status_io_err == "skipped"
    assert Path(path).read_text(encoding="utf-8") == raw_before
    assert emitted == []

    # 2. Even with _config_manager=None, if tracked config already moved to sig_b, MUST defer trim.
    alerts.reconcile_config_signature(sig_b)
    saved_cm = mgr._config_manager
    mgr._config_manager = None
    try:
        with patch.object(recent_module, "assert_cloudsave_writable", lambda *_a, **_kw: None):
            status_known_mismatch = await mgr.enforce_hard_cap(
                name,
                notify_alert=True,
                alert_config_signature=sig_a,
                abort_on_config_change=True,
            )
        assert status_known_mismatch == "skipped"
        assert Path(path).read_text(encoding="utf-8") == raw_before
        assert emitted == []
    finally:
        mgr._config_manager = saved_cm

    # 3. Once strict read recovers and matches config_sig, trim commits normally.
    alerts._reset_for_tests()
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))
    mgr._config_manager.get_core_config = lambda *, strict=False: {"ok": True}
    mgr._config_manager.aget_model_api_config = AsyncMock(return_value=dict(cfg_a))
    status_ok = await mgr.enforce_hard_cap(
        name,
        notify_alert=True,
        alert_config_signature=sig_a,
        abort_on_config_change=True,
    )
    assert status_ok == "committed"
    assert len(json.loads(Path(path).read_text(encoding="utf-8"))) < len(history)
    assert len(emitted) == 1
    assert emitted[0]["code"] == alerts.ALERT_HARD_CAP_TRIMMED


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stale_observed_clear_epoch_and_config_gen_cannot_wipe_newer_config_alert(monkeypatch):
    from app import memory_server

    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)

    # Part 1: Direct epoch TOCTOU check (A active -> B reconciled + 401 -> stale A cannot wipe B).
    alerts.reconcile_config_signature(sig_a)
    epoch_before = alerts.get_clear_epoch()
    alerts.reconcile_config_signature(sig_b)
    b_alert = alerts.record_summary_failure(
        "CharB",
        alerts.REASON_AUTH_OR_QUOTA,
        config_signature=sig_b,
        current_config_signature=sig_b,
    )
    assert b_alert is not None
    assert b_alert["code"] == alerts.ALERT_CONFIG_ERROR

    stale_fail = alerts.record_summary_failure(
        "CharA",
        alerts.REASON_RATE_LIMIT_OR_NETWORK,
        config_signature=sig_a,
        current_config_signature=sig_a,
        observed_clear_epoch=epoch_before,
    )
    assert stale_fail is None
    assert (
        alerts.record_summary_success(
            config_signature=sig_a,
            current_config_signature=sig_a,
            observed_clear_epoch=epoch_before,
        )
        is False
    )
    health = alerts.get_summary_health()
    assert health["healthy"] is False
    assert health["reason"] == alerts.REASON_AUTH_OR_QUOTA
    assert health["consecutive_failures"] == 1
    assert health["affected_characters"] == ["CharB"]
    assert alerts.get_known_config_signature() == sig_b

    # Part 2: Initial empty state ("" -> sig_b keeps clear_epoch=0, bumps config_generation=1).
    alerts._reset_for_tests()
    gen_before = alerts.get_config_generation()
    epoch_zero = alerts.get_clear_epoch()
    alerts.reconcile_config_signature(sig_b)
    alerts.record_summary_failure(
        "CharB",
        alerts.REASON_AUTH_OR_QUOTA,
        config_signature=sig_b,
        current_config_signature=sig_b,
    )
    assert alerts.get_clear_epoch() == epoch_zero
    assert alerts.get_config_generation() > gen_before
    assert (
        alerts.record_summary_failure(
            "CharA",
            alerts.REASON_INVALID_OUTPUT,
            config_signature=sig_a,
            current_config_signature=sig_a,
            observed_clear_epoch=epoch_zero,
            observed_config_generation=gen_before,
        )
        is None
    )
    assert alerts.get_summary_health()["reason"] == alerts.REASON_AUTH_OR_QUOTA
    assert alerts.get_summary_health()["affected_characters"] == ["CharB"]

    # Part 3: End-to-end review._compress_backup_snapshot TOCTOU across await _amutate_maint_state.
    alerts._reset_for_tests()
    alerts.reconcile_config_signature(sig_a)
    active_cfg = dict(cfg_a)
    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(side_effect=lambda _tier: dict(active_cfg))

    async def _fail_a(_msgs, _name, _detailed):
        alerts.record_captured_summary_config_signature(sig_a)
        alerts.record_captured_summary_failure(alerts.REASON_RATE_LIMIT_OR_NETWORK, stage="stage1")
        return None

    fake_mgr = MagicMock()
    fake_mgr.compress_history = _fail_a
    fake_mgr.enforce_hard_cap = AsyncMock(return_value="committed")

    paused_in_mutate = asyncio.Event()
    resume_mutate = asyncio.Event()
    orig_amutate = memory_server.gates._amutate_maint_state

    async def _slow_amutate(lanlan_name, mutator):
        if lanlan_name == "CharA":
            paused_in_mutate.set()
            await resume_mutate.wait()
        return await orig_amutate(lanlan_name, mutator)

    memory_server.gates._maint_state.pop("CharA", None)
    try:
        with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), patch.object(
            memory_server.runtime, "_config_manager", fake_cfg,
        ), patch.object(
            memory_server.gates, "_amutate_maint_state", side_effect=_slow_amutate,
        ), patch.object(
            memory_server.gates, "_persist_maint_state_locked", MagicMock(),
        ):
            task_a = asyncio.create_task(
                memory_server.review._compress_backup_snapshot("CharA", _history("a", 6), (False, "en"), None)
            )
            await asyncio.wait_for(paused_in_mutate.wait(), timeout=2.0)

            # While CharA is waiting on maint_state, user saves config B and CharB hits 401.
            active_cfg.clear()
            active_cfg.update(cfg_b)
            alerts.reconcile_config_signature(sig_b)
            alerts.record_summary_failure(
                "CharB",
                alerts.REASON_AUTH_OR_QUOTA,
                config_signature=sig_b,
                current_config_signature=sig_b,
            )

            resume_mutate.set()
            await asyncio.wait_for(task_a, timeout=2.0)

        health_after = alerts.get_summary_health()
        assert health_after["healthy"] is False
        assert health_after["reason"] == alerts.REASON_AUTH_OR_QUOTA
        assert health_after["consecutive_failures"] == 1
        assert health_after["affected_characters"] == ["CharB"]
        assert alerts.get_known_config_signature() == sig_b
        fake_mgr.enforce_hard_cap.assert_not_awaited()
    finally:
        memory_server.gates._maint_state.pop("CharA", None)


# ---------------------------------------------------------------------------
# 10. Independent review R3 regressions:
#     P1-1 monotonic routes/runtime observation + atomic split snapshot,
#     P1-2 unified stale/read-failed guard before maint_state writes,
#     P1-3 ChatGPT OAuth credential_revision + login/select/logout notify,
#     P2-2 missing api_key / deterministic 4xx classification, P2-5 facade export
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_routes_monotonic_observation_prevents_sig_rollback_and_atomic_split_snapshot():
    from app import memory_server

    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)
    assert sig_a != sig_b

    # --- Part A: GET /summary_health slow pre-save read (cfg_a) cannot roll back sig_b or clear sig_b's 401 ---
    alerts._reset_for_tests()
    alerts.reconcile_config_signature(sig_a)
    active_cfg = dict(cfg_a)
    read1_entered = asyncio.Event()
    release_read1 = asyncio.Event()
    call_count = 0

    async def _get_cfg_a_then_b(_tier: str):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            snap = dict(active_cfg)  # captures cfg_a before save
            read1_entered.set()
            await release_read1.wait()
            return snap
        return dict(active_cfg)

    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(side_effect=_get_cfg_a_then_b)

    with patch.object(memory_server.runtime, "_config_manager", fake_cfg):
        health_task = asyncio.create_task(memory_server.routes.get_summary_health())
        await asyncio.wait_for(read1_entered.wait(), timeout=2.0)

        # User saves cfg_b, notify reconciles to sig_b, then sig_b immediately hits 401.
        active_cfg.clear()
        active_cfg.update(cfg_b)
        notify_resp = await memory_server.routes.notify_memory_config_changed()
        assert notify_resp["changed"] is True
        epoch_after_b = notify_resp["clear_epoch"]
        alerts.record_summary_failure(
            "CharB",
            alerts.REASON_AUTH_OR_QUOTA,
            config_signature=sig_b,
            current_config_signature=sig_b,
        )

        # Now slow pre-save /summary_health resumes with stale cfg_a!
        release_read1.set()
        health_resp = await asyncio.wait_for(health_task, timeout=2.0)

    assert health_resp["healthy"] is False
    assert health_resp["reason"] == alerts.REASON_AUTH_OR_QUOTA
    assert health_resp["affected_characters"] == ["CharB"]
    assert alerts.get_known_config_signature() == sig_b
    assert alerts.get_clear_epoch() == epoch_after_b

    # --- Part B: _attach_split_process_summary_alert slow pre-save read + atomic snapshot ---
    alerts._reset_for_tests()
    alerts.record_summary_failure(
        "CharA",
        alerts.REASON_AUTH_OR_QUOTA,
        config_signature=sig_a,
        current_config_signature=sig_a,
    )
    assert alerts.has_split_process_summary_alerts() is True

    active_cfg = dict(cfg_a)
    split_entered = asyncio.Event()
    release_split = asyncio.Event()
    split_calls = 0

    async def _split_cfg_read(_tier: str):
        nonlocal split_calls
        split_calls += 1
        if split_calls == 1:
            snap = dict(active_cfg)
            split_entered.set()
            await release_split.wait()
            return snap
        return dict(active_cfg)

    fake_cfg2 = MagicMock()
    fake_cfg2.aget_model_api_config = AsyncMock(side_effect=_split_cfg_read)

    with patch.object(memory_server.runtime, "_config_manager", fake_cfg2):
        attach_task = asyncio.create_task(
            memory_server.routes._attach_split_process_summary_alert({"status": "settled"})
        )
        await asyncio.wait_for(split_entered.wait(), timeout=2.0)

        active_cfg.clear()
        active_cfg.update(cfg_b)
        notify_resp2 = await memory_server.routes.notify_memory_config_changed()
        assert notify_resp2["changed"] is True
        b_alert = alerts.record_summary_failure(
            "CharB",
            alerts.REASON_AUTH_OR_QUOTA,
            config_signature=sig_b,
            current_config_signature=sig_b,
        )
        assert b_alert is not None

        release_split.set()
        attached = await asyncio.wait_for(attach_task, timeout=2.0)

    assert attached["summary_alert_instance_id"] == alerts.get_instance_id()
    assert attached["summary_alert_clear_epoch"] == notify_resp2["clear_epoch"]
    assert [a["seq"] for a in attached["summary_alerts"]] == [b_alert["seq"]]
    assert attached["summary_alert"]["seq"] == b_alert["seq"]
    assert alerts.get_known_config_signature() == sig_b

    # Direct atomic get_split_process_alert_snapshot check.
    epoch_now, gen_now = alerts.get_config_observation()
    snap_alerts, snap_inst, snap_epoch = alerts.get_split_process_alert_snapshot(
        config_signature=sig_a,
        observed_clear_epoch=epoch_now - 1,
        observed_config_generation=gen_now - 1,
    )
    assert snap_inst == alerts.get_instance_id()
    assert snap_epoch == epoch_now
    assert len(snap_alerts) == 1 and snap_alerts[0]["seq"] == b_alert["seq"]
    assert alerts.get_known_config_signature() == sig_b


@pytest.mark.unit
@pytest.mark.asyncio
async def test_notify_memory_config_changed_retries_on_concurrent_init_and_serializes_overlap():
    from app import memory_server

    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)

    # Case 1: Empty state -> while notify reads cfg_b on attempt 1, a worker initializes "" -> sig_a.
    # Bounded retry re-reads cfg_b and reconciles sig_a -> sig_b instead of dropping the save!
    alerts._reset_for_tests()
    attempts = 0

    async def _cfg_with_concurrent_init(_tier: str):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            # Concurrent worker initializes "" -> sig_a and records a failure while notify is awaiting.
            alerts.record_summary_failure(
                "CharA",
                alerts.REASON_AUTH_OR_QUOTA,
                config_signature=sig_a,
                current_config_signature=sig_a,
            )
        return dict(cfg_b)

    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(side_effect=_cfg_with_concurrent_init)

    with patch.object(memory_server.runtime, "_config_manager", fake_cfg):
        resp = await memory_server.routes.notify_memory_config_changed()

    assert attempts == 2
    assert resp["ok"] is True
    assert resp["changed"] is True
    assert resp["clear_epoch"] == 1
    assert alerts.get_known_config_signature() == sig_b
    assert alerts.get_summary_health()["healthy"] is True

    # Case 2: Overlapping notify calls serialize via per-loop asyncio.Lock so save B always wins.
    alerts._reset_for_tests()
    first_in_read = asyncio.Event()
    release_first = asyncio.Event()
    active_cfg = dict(cfg_a)
    read_idx = 0

    async def _serialized_reads(_tier: str):
        nonlocal read_idx
        read_idx += 1
        if read_idx == 1:
            snap = dict(active_cfg)
            first_in_read.set()
            await release_first.wait()
            return snap
        return dict(active_cfg)

    fake_cfg2 = MagicMock()
    fake_cfg2.aget_model_api_config = AsyncMock(side_effect=_serialized_reads)

    with patch.object(memory_server.runtime, "_config_manager", fake_cfg2):
        t1 = asyncio.create_task(memory_server.routes.notify_memory_config_changed())
        await asyncio.wait_for(first_in_read.wait(), timeout=2.0)

        active_cfg.clear()
        active_cfg.update(cfg_b)
        t2 = asyncio.create_task(memory_server.routes.notify_memory_config_changed())
        await asyncio.sleep(0)
        # t2 must wait for t1's lock rather than completing out of order.
        assert read_idx == 1
        release_first.set()
        r1, r2 = await asyncio.wait_for(asyncio.gather(t1, t2), timeout=2.0)

    assert r1["changed"] is False  # "" -> sig_a
    assert r2["changed"] is True   # sig_a -> sig_b
    assert alerts.get_known_config_signature() == sig_b


@pytest.mark.unit
@pytest.mark.asyncio
async def test_compress_backup_snapshot_blocks_maint_state_pollution_on_empty_or_stale_observation():
    from app import memory_server

    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)

    # --- Case 1: Model failure + strict read returns "" while active is sig_b ---
    alerts._reset_for_tests()
    alerts.record_summary_failure(
        "CharB", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_b, current_config_signature=sig_b,
    )
    name = "EmptyReadPolluteChar"
    memory_server.gates._maint_state.pop(name, None)

    class _FailingStrictCfg:
        def get_core_config(self, *, strict: bool = False):
            if strict:
                raise OSError("disk hiccup")
            return {}

        async def aget_model_api_config(self, _tier: str, **_kw):
            return dict(cfg_a)

    async def _fail_with_sig_a(_msgs, _name, _detailed):
        alerts.record_captured_summary_config_signature(sig_a)
        alerts.record_captured_summary_failure(alerts.REASON_RATE_LIMIT_OR_NETWORK, stage="stage1")
        return None

    fake_mgr = MagicMock()
    fake_mgr.compress_history = _fail_with_sig_a
    fake_mgr.enforce_hard_cap = AsyncMock(return_value="committed")
    persist_spy = MagicMock()

    try:
        with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), patch.object(
            memory_server.runtime, "_config_manager", _FailingStrictCfg(),
        ), patch.object(memory_server.gates, "_persist_maint_state_locked", persist_spy):
            outcome = await memory_server.review._compress_backup_snapshot(
                name, _history("empty-read", 6), (False, "en"), None,
            )

        assert outcome == "failed"
        assert name not in memory_server.gates._maint_state
        persist_spy.assert_not_called()
        fake_mgr.enforce_hard_cap.assert_not_awaited()
        assert alerts.get_summary_health()["affected_characters"] == ["CharB"]
    finally:
        memory_server.gates._maint_state.pop(name, None)

    # --- Case 2: Model failure + stale observed_* (slow read returns sig_a after active moved to sig_b) ---
    alerts._reset_for_tests()
    alerts.reconcile_config_signature(sig_a)
    name2 = "StaleReadModelFailChar"
    memory_server.gates._maint_state.pop(name2, None)
    post_read_entered = asyncio.Event()
    release_post_read = asyncio.Event()
    read_calls = 0

    async def _slow_post_read(_tier: str):
        nonlocal read_calls
        read_calls += 1
        if read_calls == 2:
            # Post-failure read: pause while active transitions to sig_b, then return stale cfg_a!
            post_read_entered.set()
            await release_post_read.wait()
        return dict(cfg_a)

    fake_cfg_stale = MagicMock()
    fake_cfg_stale.aget_model_api_config = AsyncMock(side_effect=_slow_post_read)
    persist_spy2 = MagicMock()

    try:
        with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), patch.object(
            memory_server.runtime, "_config_manager", fake_cfg_stale,
        ), patch.object(memory_server.gates, "_persist_maint_state_locked", persist_spy2):
            task = asyncio.create_task(
                memory_server.review._compress_backup_snapshot(
                    name2, _history("stale-model", 6), (False, "en"), None,
                )
            )
            await asyncio.wait_for(post_read_entered.wait(), timeout=2.0)
            alerts.reconcile_config_signature(sig_b)
            alerts.record_summary_failure(
                "CharB", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_b, current_config_signature=sig_b,
            )
            release_post_read.set()
            outcome2 = await asyncio.wait_for(task, timeout=2.0)

        assert outcome2 == "failed"
        assert name2 not in memory_server.gates._maint_state
        persist_spy2.assert_not_called()
        assert alerts.get_known_config_signature() == sig_b
        assert alerts.get_summary_health()["affected_characters"] == ["CharB"]
    finally:
        memory_server.gates._maint_state.pop(name2, None)

    # --- Case 3: Persist failure (merge_backup_memo == 'failed') + empty read / stale observation ---
    alerts._reset_for_tests()
    alerts.record_summary_failure(
        "CharB", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_b, current_config_signature=sig_b,
    )
    name3 = "PersistFailStaleChar"
    memory_server.gates._maint_state.pop(name3, None)

    async def _ok_with_sig_a(_msgs, _name, _detailed):
        alerts.record_captured_summary_config_signature(sig_a)
        return [SystemMessage(content="memo")]

    fake_mgr_persist = MagicMock()
    fake_mgr_persist.compress_history = _ok_with_sig_a
    fake_mgr_persist.merge_backup_memo = AsyncMock(return_value="failed")
    persist_spy3 = MagicMock()

    try:
        with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr_persist), patch.object(
            memory_server.runtime, "_config_manager", _FailingStrictCfg(),
        ), patch.object(memory_server.gates, "_persist_maint_state_locked", persist_spy3):
            outcome3 = await memory_server.review._compress_backup_snapshot(
                name3, _history("persist-empty", 6), (False, "en"), None,
            )

        assert outcome3 == "failed"
        assert name3 not in memory_server.gates._maint_state
        persist_spy3.assert_not_called()
        assert alerts.get_summary_health()["reason"] == alerts.REASON_AUTH_OR_QUOTA
        assert alerts.get_summary_health()["affected_characters"] == ["CharB"]
    finally:
        memory_server.gates._maint_state.pop(name3, None)

    # --- Case 4: Fresh external switch sig_a -> sig_b (req == cur == sig_b while tracked is sig_a) ---
    # MUST NOT be rejected as stale; writes maint_state with sig_b and records B's failure!
    alerts._reset_for_tests()
    alerts.reconcile_config_signature(sig_a)
    name4 = "FreshExternalSwitchChar"
    memory_server.gates._maint_state.pop(name4, None)

    async def _fail_with_sig_b(_msgs, _name, _detailed):
        alerts.record_captured_summary_config_signature(sig_b)
        alerts.record_captured_summary_failure(alerts.REASON_AUTH_OR_QUOTA, stage="stage1")
        return None

    fake_mgr_b = MagicMock()
    fake_mgr_b.compress_history = _fail_with_sig_b
    fake_mgr_b.enforce_hard_cap = AsyncMock(return_value="skipped")
    fake_cfg_b = MagicMock()
    fake_cfg_b.aget_model_api_config = AsyncMock(return_value=dict(cfg_b))

    try:
        with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr_b), patch.object(
            memory_server.runtime, "_config_manager", fake_cfg_b,
        ), patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
            outcome4 = await memory_server.review._compress_backup_snapshot(
                name4, _history("fresh-switch", 6), (False, "en"), None,
            )

        assert outcome4 == "failed"
        assert memory_server.gates._maint_state[name4]["compress_backup_fail_attempts"] == 1
        assert memory_server.gates._maint_state[name4]["compress_backup_config_sig"] == sig_b
        assert alerts.get_known_config_signature() == sig_b
        assert alerts.get_summary_health()["affected_characters"] == [name4]
    finally:
        memory_server.gates._maint_state.pop(name4, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chatgpt_credential_revision_and_config_signature_closure(tmp_path, monkeypatch):
    from utils.chatgpt_auth import store as auth_store

    oauth_path = tmp_path / "chatgpt_oauth.json"
    store = auth_store.CredentialStore(oauth_path)

    def _tokens(**kw):
        return {
            "access_token": "tok-access-secret",
            "refresh_token": "tok-refresh-secret",
            "id_token": "tok-id-secret",
            "scope": auth_store.PLAN_SCOPE,
            "token_type": "Bearer",
            "expires_in": 3600,
            **kw,
        }

    chatgpt_cfg = {
        "model": "gpt-5-mini",
        "api_key": "",
        "base_url": "https://api.openai.com/v1",
        "is_custom": True,
        "provider_type": "chatgpt",
        "api_protocol": "chatgpt",
        "subscription": "chatgpt",
    }

    class _FakeCM:
        local_state_dir = tmp_path

        def get_model_api_config(self, _tier: str, **_kw):
            return dict(chatgpt_cfg)

        async def aget_model_api_config(self, _tier: str, **_kw):
            return dict(chatgpt_cfg)

    cm = _FakeCM()

    # Before sign-in, file does not exist -> revision ":0".
    sig_unconnected = await alerts.aget_memory_config_signature(cm)
    assert sig_unconnected == alerts.get_memory_config_signature(cm)
    assert sig_unconnected == alerts.compute_memory_config_signature_for_manager(chatgpt_cfg, cm)

    # First sign-in increments credential_revision -> signature changes and exposes no secrets/PII.
    store.save("acct-1", {"sub": "sub-1", "email": "alice@example.test"}, _tokens())
    rev1 = store.auth_revision()
    assert rev1 == "acct-1:1"
    for forbidden in ("tok-access-secret", "tok-refresh-secret", "alice@example.test", "sub-1"):
        assert forbidden not in rev1
    sig_1 = await alerts.aget_memory_config_signature(cm)
    assert sig_1 != sig_unconnected
    assert sig_1 == alerts.get_memory_config_signature(cm)

    # Silent access_token refresh MUST NOT change credential_revision or signature!
    data = store._read()
    data["accounts"]["acct-1"]["expires_at"] = 0
    store._write(data)
    monkeypatch.setattr(
        auth_store,
        "http_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    200,
                    json=_tokens(access_token="tok-refreshed", refresh_token="tok-refresh-2"),
                )
            )
        ),
    )
    assert store.access_token() == "tok-refreshed"
    assert store.auth_revision() == rev1
    assert await alerts.aget_memory_config_signature(cm) == sig_1

    # invalid_grant during access_token() strips tokens but MUST NOT change auth_revision,
    # so the first 401 failure is attributed to the current config and immediately alerts!
    data = store._read()
    data["accounts"]["acct-1"]["expires_at"] = 0
    store._write(data)
    monkeypatch.setattr(
        auth_store,
        "http_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(400, json={"error": "invalid_grant"})
            )
        ),
    )
    with pytest.raises(auth_store.ChatGPTAuthError) as exc_info:
        store.access_token()
    assert exc_info.value.code == "invalid_grant"
    assert store.auth_revision() == rev1
    assert await alerts.aget_memory_config_signature(cm) == sig_1

    # Re-login on same account via save() increments credential_revision -> signature changes -> clears alert!
    store.save("acct-1", {"sub": "sub-1", "email": "alice@example.test"}, _tokens())
    rev2 = store.auth_revision()
    assert rev2 == "acct-1:2"
    sig_2 = await alerts.aget_memory_config_signature(cm)
    assert sig_2 != sig_1

    # Adding second account + switching via select() changes signature each time.
    store.save("acct-2", {"sub": "sub-2", "email": "bob@example.test"}, _tokens())
    sig_3 = await alerts.aget_memory_config_signature(cm)
    assert sig_3 != sig_2
    store.select("acct-1")
    sig_4 = await alerts.aget_memory_config_signature(cm)
    assert sig_4 != sig_3 and sig_4 != sig_2

    # Sign out changes signature.
    monkeypatch.setattr(
        auth_store,
        "http_client",
        lambda: httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    json={"revocation_endpoint": auth_store.ISSUER + "/revoke"}
                    if req.method == "GET"
                    else {},
                )
            )
        ),
    )
    store.sign_out("acct-1")
    sig_5 = await alerts.aget_memory_config_signature(cm)
    assert sig_5 != sig_4

    # Corrupt or malformed credential_revision in chatgpt_oauth.json raises ChatGPTAuthError
    # and strictly resolves to "" (never leaks ValueError or clears an active fault).
    for bad_rev in ("bad", True, -1):
        bad_payload = {
            "host_id": "urn:uuid:test-host",
            "accounts": {},
            "active": None,
            "credential_revision": bad_rev,
        }
        oauth_path.write_text(json.dumps(bad_payload), encoding="utf-8")
        with pytest.raises(auth_store.ChatGPTAuthError):
            store.auth_revision()
        assert alerts.compute_memory_config_signature_for_manager(chatgpt_cfg, cm) == ""
        assert alerts.get_memory_config_signature(cm) == ""
        assert await alerts.aget_memory_config_signature(cm) == ""

    # Corrupt chatgpt_oauth.json returns "" (strict failure semantics, never clears an active fault).
    oauth_path.write_text("{corrupt", encoding="utf-8")
    assert await alerts.aget_memory_config_signature(cm) == ""
    assert alerts.get_memory_config_signature(cm) == ""

    # Non-ChatGPT config hash is completely unchanged when auth_revision is empty.
    non_chatgpt = {
        "model": "qwen-max",
        "api_key": "sk-1",
        "base_url": "https://example.invalid/v1",
        "provider_type": "openai_compatible",
    }
    assert alerts.compute_memory_config_signature(non_chatgpt) == alerts.compute_memory_config_signature(
        non_chatgpt, auth_revision="",
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chatgpt_routes_and_login_complete_trigger_memory_server_notify(tmp_path, monkeypatch):
    from main_routers.config_router import chatgpt, subscriptions
    from utils.chatgpt_auth import login as login_module
    from utils.chatgpt_auth.store import CredentialStore

    memory_calls: list[str] = []
    agent_calls: list[str] = []

    async def _fake_notify_memory():
        memory_calls.append("memory")

    async def _fake_notify_agent():
        agent_calls.append("agent")

    monkeypatch.setattr(subscriptions, "_notify_memory_server", _fake_notify_memory)
    monkeypatch.setattr(subscriptions, "_notify_agent_server", _fake_notify_agent)
    monkeypatch.setattr(chatgpt, "_change_account", lambda action, account_id: True)

    # 1. /chatgpt/select notifies memory_server.
    res_sel = await chatgpt.chatgpt_select(chatgpt.AccountRequest(account_id="acct-1"))
    assert res_sel == {"success": True}
    assert memory_calls == ["memory"]

    # 2. /chatgpt/logout notifies memory_server even when subscription stays ON (other account left).
    memory_calls.clear()
    agent_calls.clear()
    monkeypatch.setattr(chatgpt, "_turn_off_subscription_without_accounts", lambda: False)
    res_out1 = await chatgpt.chatgpt_logout(chatgpt.AccountRequest(account_id="acct-1"))
    assert res_out1["subscription_turned_off"] is False
    assert memory_calls == ["memory"]
    assert agent_calls == []

    # 3. /chatgpt/logout notifies BOTH agent_server and memory_server when subscription turns OFF.
    memory_calls.clear()
    agent_calls.clear()
    monkeypatch.setattr(chatgpt, "_turn_off_subscription_without_accounts", lambda: True)
    res_out2 = await chatgpt.chatgpt_logout(chatgpt.AccountRequest(account_id="acct-2"))
    assert res_out2["subscription_turned_off"] is True
    assert memory_calls == ["memory"]
    assert agent_calls == ["agent"]

    # 4. LoginAttempt.complete calls on_complete and swallows hook errors without failing sign-in.
    store = CredentialStore(tmp_path / "chatgpt_oauth.json")
    hook_called: list[str] = []
    attempt = login_module.LoginAttempt(
        store,
        timeout=2,
        on_complete=lambda: (hook_called.append("called"), (_ for _ in ()).throw(RuntimeError("hook boom"))),
    )
    try:
        monkeypatch.setattr(
            login_module,
            "http_client",
            lambda: httpx.Client(
                transport=httpx.MockTransport(
                    lambda req: httpx.Response(
                        200,
                        json={
                            "access_token": "at",
                            "refresh_token": "rt",
                            "id_token": "it",
                            "scope": "openid " + login_module.PLAN_SCOPE,
                            "token_type": "Bearer",
                            "expires_in": 3600,
                        }
                        if req.method == "POST"
                        else {"keys": []},
                    )
                )
            ),
        )
        monkeypatch.setattr(login_module, "verify_identity", lambda *_a, **_kw: {"sub": "u-1", "email": "u@test"})
        attempt.complete({"client_id": "issued-new", "code": "auth-code"})
        assert attempt.status == "connected"
        assert hook_called == ["called"]
        assert store.auth_revision() == "issued-new:1"
    finally:
        attempt.done.set()

    # 5. chatgpt_login end-to-end wires on_complete -> schedules _notify_memory_server on the loop.
    memory_calls.clear()
    notify_done = asyncio.Event()

    async def _signal_notify_memory():
        memory_calls.append("memory")
        notify_done.set()

    monkeypatch.setattr(subscriptions, "_notify_memory_server", _signal_notify_memory)
    store2 = CredentialStore(tmp_path / "chatgpt_oauth_e2e.json")
    monkeypatch.setattr(chatgpt, "get_store", lambda: store2)
    monkeypatch.setattr(chatgpt, "_attempt", None)
    login_resp = await chatgpt.chatgpt_login(chatgpt.AccountRequest())
    assert "url" in login_resp
    active_attempt = chatgpt._attempt
    assert active_attempt is not None
    try:
        active_attempt.complete({"client_id": "issued-e2e", "code": "auth-code-2"})
        await asyncio.wait_for(notify_done.wait(), timeout=2.0)
        assert memory_calls == ["memory"]
        assert store2.auth_revision() == "issued-e2e:1"
    finally:
        active_attempt.done.set()
        chatgpt._attempt = None

    # 6. _get_llm captures ChatGPT OAuth auth_revision matching aget_memory_config_signature.
    chatgpt_cfg = {
        "model": "gpt-5-mini",
        "api_key": "",
        "base_url": "https://api.openai.com/v1",
        "is_custom": True,
        "provider_type": "chatgpt",
        "api_protocol": "chatgpt",
        "subscription": "chatgpt",
    }
    mgr_cg, _ = _make_recent_manager(tmp_path, api_config=chatgpt_cfg)
    mgr_cg._config_manager.local_state_dir = tmp_path
    # Point at oauth store file created above by renaming to chatgpt_oauth.json (already exists from step 4).
    expected_cg_sig = await alerts.aget_memory_config_signature(mgr_cg._config_manager)
    stub_llm = _StubLLM([_StatusError("expired", status_code=401)])
    with patch("memory.recent.create_chat_llm", return_value=stub_llm):
        with alerts.capture_summary_config_signature() as sig_box:
            await mgr_cg.compress_history([HumanMessage(content="hi")], "Lan", False)
    assert sig_box[0] == expected_cg_sig
    assert expected_cg_sig != alerts.compute_memory_config_signature(chatgpt_cfg)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_reload_memory_components_uses_monotonic_reconcile_and_cancels_stale_trims(monkeypatch):
    from concurrent.futures import Future
    from app import memory_server

    for attr in (
        "recent_history_manager",
        "settings_manager",
        "time_manager",
        "fact_store",
        "persona_manager",
        "reflection_engine",
        "cursor_store",
        "outbox",
        "event_log",
        "reconciler",
        "fact_dedup_resolver",
        "pinned_fact_store",
        "experience_store",
        "user_profile_store",
    ):
        monkeypatch.setattr(memory_server.runtime, attr, None)
    monkeypatch.setattr(memory_server.runtime, "_defer_time_manager_cleanup", MagicMock())

    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)

    alerts._reset_for_tests()
    alerts.record_summary_failure(
        "CharA", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_a, current_config_signature=sig_a,
    )
    stale_gate = Future()
    matching_gate = Future()
    memory_server.review._pending_backup_trims["ReloadStale"] = ([], stale_gate, None, sig_a)
    memory_server.review._pending_backup_trims["ReloadMatch"] = ([], matching_gate, None, sig_b)

    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(return_value=dict(cfg_b))
    fake_cfg.load_characters = MagicMock(return_value={"猫娘": {}})
    # Verify reload_memory_components invokes areconcile_memory_config_signature cleanly.
    try:
        reconcile_spy = AsyncMock(wraps=alerts.areconcile_memory_config_signature)
        with patch.object(alerts, "areconcile_memory_config_signature", reconcile_spy), patch.object(
            memory_server.runtime, "_config_manager", fake_cfg,
        ), patch.object(
            memory_server.runtime, "CompressedRecentHistoryManager", MagicMock(),
        ), patch.object(
            memory_server.runtime, "ImportantSettingsManager", MagicMock(),
        ), patch.object(
            memory_server.runtime, "TimeIndexedMemory", MagicMock(),
        ), patch.object(
            memory_server.runtime, "FactStore", MagicMock(),
        ), patch.object(
            memory_server.runtime, "PersonaManager", MagicMock(),
        ), patch.object(
            memory_server.runtime, "ReflectionEngine", MagicMock(),
        ), patch.object(
            memory_server.runtime, "CursorStore", MagicMock(),
        ), patch.object(
            memory_server.runtime, "Outbox", MagicMock(),
        ), patch.object(
            memory_server.runtime, "EventLog", MagicMock(),
        ), patch.object(
            memory_server.runtime, "Reconciler", MagicMock(),
        ), patch.object(
            memory_server.runtime, "_register_evidence_handlers", MagicMock(),
        ), patch.object(
            memory_server.review, "reconcile_character_derived_task_admission", AsyncMock(),
        ), patch.object(
            memory_server.review, "reset_compress_backup_backoff_for_config_change", AsyncMock(),
        ), patch("app.memory_server.long_term_sync.register_replay", MagicMock()), patch(
            "app.memory_server.long_term_sync.resume_captures", MagicMock(),
        ), patch("memory.analytics.snapshots.register_snapshot_restore_replay", MagicMock()):
            ok = await memory_server.runtime.reload_memory_components()
        assert ok is True
        assert reconcile_spy.await_count == 1
        assert alerts.get_known_config_signature() == sig_b
        assert alerts.get_summary_health()["healthy"] is True
        assert stale_gate.cancelled() is True
        assert matching_gate.cancelled() is False
    finally:
        memory_server.review._pending_backup_trims.pop("ReloadStale", None)
        memory_server.review._pending_backup_trims.pop("ReloadMatch", None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_deterministic_400_classifies_invalid_request_and_memory_server_exports_notify(
    tmp_path, monkeypatch,
):
    from app import memory_server

    # P2-5: facade symmetry check.
    assert memory_server.notify_memory_config_changed is memory_server.routes.notify_memory_config_changed

    # P2-2: deterministic HTTP 400 (context_length_exceeded) fails fast (1 LLM call),
    # does NOT fire CONFIG_ERROR on first failure, and alerts FAILED_REPEATEDLY with invalid_request at 3.
    mgr, _ = _make_recent_manager(tmp_path)
    exc_400 = _StatusError(
        "This model's maximum context length is 128000 tokens",
        status_code=400,
        code="context_length_exceeded",
    )
    llm = _StubLLM([exc_400])
    mgr._get_llm = lambda: llm
    monkeypatch.setattr("memory.recent.asyncio.sleep", AsyncMock())

    failure_out: dict = {}
    res = await mgr.compress_history([HumanMessage(content="hi")], "Lan", False, failure_out=failure_out)
    assert res is None
    assert llm.calls == 1
    assert failure_out["reason"] == alerts.REASON_INVALID_REQUEST

    alerts._reset_for_tests()
    assert alerts.record_summary_failure("Lan", alerts.REASON_INVALID_REQUEST) is None
    assert alerts.record_summary_failure("Lan", alerts.REASON_INVALID_REQUEST) is None
    third = alerts.record_summary_failure("Lan", alerts.REASON_INVALID_REQUEST)
    assert third is not None
    assert third["code"] == alerts.ALERT_FAILED_REPEATEDLY
    assert third["details"]["reason"] == alerts.REASON_INVALID_REQUEST
    assert alerts.get_summary_health()["reason"] == alerts.REASON_INVALID_REQUEST


# ---------------------------------------------------------------------------
# 11. Independent review R4 regressions:
#     P1-1 ChatGPTAuthError classification & non-retryable abort,
#     P2-2 offline prominent notice dedup by code (merged & split-process),
#     P2-3 transport/timeout priority & segmented compression config_signature
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chatgpt_auth_error_classifies_auth_or_quota_and_aborts_retries_while_503_retries(
    tmp_path, monkeypatch,
):
    import memory.recent as recent_module
    from utils.chatgpt_auth.store import ChatGPTAuthError

    stripped_401 = ChatGPTAuthError(
        "ChatGPT authorization is unavailable. Continue with ChatGPT again.",
        status_code=None,
    )
    expired_grant = ChatGPTAuthError(
        "ChatGPT authorization expired or was denied. Continue with ChatGPT again.",
        code="invalid_grant",
    )
    not_signed_in = ChatGPTAuthError("Sign in to this ChatGPT account first.")
    transient_503 = ChatGPTAuthError(
        "ChatGPT authorization is temporarily unavailable. Try again later.",
        status_code=503,
    )

    for auth_exc in (stripped_401, expired_grant, not_signed_in):
        assert alerts.classify_summary_exception(auth_exc) == alerts.REASON_AUTH_OR_QUOTA
        assert recent_module._is_non_retryable_client_error(auth_exc) is True

    assert alerts.classify_summary_exception(transient_503) == alerts.REASON_RATE_LIMIT_OR_NETWORK
    assert recent_module._is_non_retryable_client_error(transient_503) is False

    monkeypatch.setattr("memory.recent.asyncio.sleep", AsyncMock())

    # Stripped-status ChatGPTAuthError aborts on attempt 1 (no 3x retry) and triggers immediate CONFIG_ERROR!
    mgr, _ = _make_recent_manager(tmp_path)
    llm_auth = _StubLLM([stripped_401])
    mgr._get_llm = lambda: llm_auth
    out_auth: dict = {}
    assert await mgr.compress_history([HumanMessage(content="hi")], "Lan", False, failure_out=out_auth) is None
    assert llm_auth.calls == 1
    assert out_auth["reason"] == alerts.REASON_AUTH_OR_QUOTA

    alerts._reset_for_tests()
    emitted = alerts.record_summary_failure("Lan", out_auth["reason"])
    assert emitted is not None
    assert emitted["code"] == alerts.ALERT_CONFIG_ERROR
    assert emitted["details"]["reason"] == alerts.REASON_AUTH_OR_QUOTA

    # Transient 503 ChatGPTAuthError remains retryable (3 attempts).
    llm_503 = _StubLLM([transient_503])
    mgr._get_llm = lambda: llm_503
    out_503: dict = {}
    assert await mgr.compress_history([HumanMessage(content="hi")], "Lan", False, failure_out=out_503) is None
    assert llm_503.calls == 3
    assert out_503["reason"] == alerts.REASON_RATE_LIMIT_OR_NETWORK


@pytest.mark.unit
@pytest.mark.asyncio
async def test_offline_summary_alert_fallback_deduplicates_by_code_and_keeps_latest_details(monkeypatch):
    from app.main_server import _register_memory_summary_alert_notice
    from main_logic import cross_server
    from main_logic.core import notices

    _, cur0 = notices.peek_prominent_notices()
    if cur0:
        notices.drain_prominent_notices(cur0)

    # 1. Merged single-process offline fallback replaces older same-code entry with latest details
    #    while preserving unrelated notices and advancing cursor _nid.
    alerts._reset_for_tests(cooldown_seconds=10.0)
    notices.enqueue_prominent_notice({"code": "notice.unrelated", "message": "keep"})
    role_state_offline = {"Lan": SimpleNamespace(session_manager=SimpleNamespace(send_status=AsyncMock(return_value=False)))}
    _register_memory_summary_alert_notice(role_state_offline)

    alerts.record_summary_failure("Lan", alerts.REASON_AUTH_OR_QUOTA, now_monotonic=100.0)
    await asyncio.sleep(0.05)
    _, cur_first = notices.peek_prominent_notices()

    # Cooldown elapses -> second offline alert of same code updates details without stacking duplicates.
    alerts.record_summary_failure("Lan", alerts.REASON_AUTH_OR_QUOTA, now_monotonic=200.0)
    await asyncio.sleep(0.05)

    pending, cur_second = notices.peek_prominent_notices()
    assert cur_second > cur_first
    matching = [n for n in pending if n.get("code") == f"errors.{alerts.ALERT_CONFIG_ERROR}"]
    assert len(matching) == 1
    assert matching[0]["details"]["consecutive_failures"] == 2
    assert any(n.get("code") == "notice.unrelated" for n in pending)
    notices.drain_prominent_notices(cur_second)

    # 2. Split-process offline fallback also deduplicates repeated same-code alerts across settlements.
    alerts._reset_for_tests()
    cross_server.reset_split_process_summary_alert_state()
    notices.enqueue_prominent_notice({"code": "notice.unrelated", "message": "keep-split"})
    responses = [
        (
            True,
            "",
            {
                "status": "settled",
                "summary_alert_instance_id": "inst-dedup",
                "summary_alert_clear_epoch": 0,
                "summary_alerts": [
                    {
                        "instance_id": "inst-dedup",
                        "seq": 1,
                        "code": alerts.ALERT_CONFIG_ERROR,
                        "details": {"reason": "auth_or_quota", "consecutive_failures": 1},
                    },
                    {
                        "instance_id": "inst-dedup",
                        "seq": 2,
                        "code": alerts.ALERT_CONFIG_ERROR,
                        "details": {"reason": "auth_or_quota", "consecutive_failures": 5},
                    },
                ],
            },
        ),
    ]
    monkeypatch.setattr(cross_server, "_post_memory_server", AsyncMock(side_effect=lambda *a, **kw: responses.pop(0)))
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))

    q: asyncio.Queue = asyncio.Queue()
    t = asyncio.create_task(
        cross_server.run_sync_connector(q, "Lan", config={"bullet": False}, status_callback=lambda _raw: False)
    )
    try:
        q.put_nowait({"type": "system", "data": "renew session"})
        done = asyncio.get_running_loop().create_future()
        q.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
        await asyncio.wait_for(done, timeout=2.0)
    finally:
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t

    pending2, cur2 = notices.peek_prominent_notices()
    matching2 = [n for n in pending2 if n.get("code") == f"errors.{alerts.ALERT_CONFIG_ERROR}"]
    assert len(matching2) == 1
    assert matching2[0]["details"]["consecutive_failures"] == 5
    assert any(n.get("code") == "notice.unrelated" for n in pending2)
    notices.drain_prominent_notices(cur2)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_transport_timeout_precedes_substring_matching_and_segmented_failure_forwards_config_sig(
    tmp_path, monkeypatch,
):
    import memory.recent as recent_module

    # Transport/timeout errors mentioning "model"/"quota"/"api key" remain rate_limit_or_network.
    assert alerts.classify_summary_exception(TimeoutError("model endpoint timed out")) == (
        alerts.REASON_RATE_LIMIT_OR_NETWORK
    )
    assert alerts.classify_summary_exception(ConnectionError("quota billing endpoint refused")) == (
        alerts.REASON_RATE_LIMIT_OR_NETWORK
    )
    assert alerts.classify_summary_exception(httpx.ReadTimeout("model_not_found upstream timed out")) == (
        alerts.REASON_RATE_LIMIT_OR_NETWORK
    )
    assert alerts.classify_summary_exception(httpx.ConnectError("invalid api key proxy connect failed")) == (
        alerts.REASON_RATE_LIMIT_OR_NETWORK
    )
    # Invalid URL / unsupported protocol remain model_or_endpoint.
    assert alerts.classify_summary_exception(httpx.InvalidURL("Invalid port")) == alerts.REASON_MODEL_OR_ENDPOINT
    assert alerts.classify_summary_exception(
        httpx.UnsupportedProtocol("Request URL is missing an 'http://' or 'https://' protocol.")
    ) == alerts.REASON_MODEL_OR_ENDPOINT

    # Segmented compression failure isolates and forwards config_signature symmetrically with Stage-1/Stage-2.
    cfg = {"model": "m-seg", "base_url": "https://api.example/v1", "api_key": "sk-seg"}
    expected_sig = alerts.compute_memory_config_signature(cfg)
    mgr, _ = _make_recent_manager(tmp_path, api_config=cfg)
    monkeypatch.setattr(recent_module, "RECENT_COMPRESS_INPUT_BUDGET_TOKENS", 1)

    async def _failing_segmented(*_args, **_kwargs):
        alerts.record_captured_summary_config_signature(expected_sig)
        alerts.record_captured_summary_failure(alerts.REASON_AUTH_OR_QUOTA, stage="segmented")
        return None

    mgr._segmented_compress = _failing_segmented
    failure_out: dict = {}
    with alerts.capture_summary_config_signature() as sig_box:
        res = await mgr.compress_history([HumanMessage(content="long message " * 20)], "Lan", False, failure_out=failure_out)
    assert res is None
    assert sig_box[0] == expected_sig
    assert failure_out["reason"] == alerts.REASON_AUTH_OR_QUOTA
    assert failure_out["stage"] == "segmented"
    assert failure_out["config_signature"] == expected_sig
    assert mgr.get_last_compress_failure("Lan")["config_signature"] == expected_sig


# ---------------------------------------------------------------------------
# 12. CodeRabbit R7 regressions:
#     PC #4922568821 bounded /reload reconcile wait + tracked background task,
#     PC #4922568830 WeakValueDictionary reconcile lock GC for contended loops,
#     PC #4922568816 expected_config_generation guard in backoff-reset mutator,
#     PC #4922568834 aconfirm_summary_config_unchanged on clear_epoch advance,
#     PC #4922568810 legacy dead-letter guard_config_signature vs unknown alert
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_reload_memory_components_bounds_reconcile_wait_and_tracks_background_task(monkeypatch):
    import time
    from app import memory_server

    for attr in (
        "recent_history_manager",
        "settings_manager",
        "time_manager",
        "fact_store",
        "persona_manager",
        "reflection_engine",
        "cursor_store",
        "outbox",
        "event_log",
        "reconciler",
        "fact_dedup_resolver",
        "pinned_fact_store",
        "experience_store",
        "user_profile_store",
    ):
        monkeypatch.setattr(memory_server.runtime, attr, None)
    monkeypatch.setattr(memory_server.runtime, "_defer_time_manager_cleanup", MagicMock())
    monkeypatch.setattr(memory_server.runtime, "_RELOAD_SUMMARY_RECONCILE_TIMEOUT_SECONDS", 0.05)

    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)
    alerts._reset_for_tests()
    alerts.record_summary_failure(
        "CharA", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_a, current_config_signature=sig_a,
    )

    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(return_value=dict(cfg_b))
    fake_cfg.load_characters = MagicMock(return_value={"猫娘": {}})
    reconcile_started = asyncio.Event()
    release_reconcile = asyncio.Event()
    real_reconcile = alerts.areconcile_memory_config_signature

    async def _slow_reconcile(cfg_mgr, *args, **kwargs):
        reconcile_started.set()
        await release_reconcile.wait()
        return await real_reconcile(cfg_mgr, *args, **kwargs)

    new_recent_mgr = MagicMock(name="reloaded-recent-mgr")
    with patch.object(alerts, "areconcile_memory_config_signature", _slow_reconcile), patch.object(
        memory_server.runtime, "_config_manager", fake_cfg,
    ), patch.object(
        memory_server.runtime, "CompressedRecentHistoryManager", MagicMock(return_value=new_recent_mgr),
    ), patch.object(
        memory_server.runtime, "ImportantSettingsManager", MagicMock(),
    ), patch.object(
        memory_server.runtime, "TimeIndexedMemory", MagicMock(),
    ), patch.object(
        memory_server.runtime, "FactStore", MagicMock(),
    ), patch.object(
        memory_server.runtime, "PersonaManager", MagicMock(),
    ), patch.object(
        memory_server.runtime, "ReflectionEngine", MagicMock(),
    ), patch.object(
        memory_server.runtime, "CursorStore", MagicMock(),
    ), patch.object(
        memory_server.runtime, "Outbox", MagicMock(),
    ), patch.object(
        memory_server.runtime, "EventLog", MagicMock(),
    ), patch.object(
        memory_server.runtime, "Reconciler", MagicMock(),
    ), patch.object(
        memory_server.runtime, "_register_evidence_handlers", MagicMock(),
    ), patch.object(
        memory_server.review, "reconcile_character_derived_task_admission", AsyncMock(),
    ), patch.object(
        memory_server.review, "reset_compress_backup_backoff_for_config_change", AsyncMock(),
    ), patch("app.memory_server.long_term_sync.register_replay", MagicMock()), patch(
        "app.memory_server.long_term_sync.resume_captures", MagicMock(),
    ), patch("memory.analytics.snapshots.register_snapshot_restore_replay", MagicMock()):
        t0 = time.monotonic()
        ok = await memory_server.runtime.reload_memory_components()
        elapsed = time.monotonic() - t0
        assert ok is True
        assert elapsed < 1.0
        assert memory_server.runtime.recent_history_manager is new_recent_mgr
        assert reconcile_started.is_set()
        pending = list(memory_server.runtime._pending_reload_reconcile_tasks)
        assert len(pending) == 1
        assert not pending[0].done()

        release_reconcile.set()
        await asyncio.gather(*pending)

    assert len(memory_server.runtime._pending_reload_reconcile_tasks) == 0
    assert alerts.get_known_config_signature() == sig_b
    assert alerts.get_summary_health()["healthy"] is True


@pytest.mark.unit
def test_reconcile_lock_evicts_and_allows_contended_closed_event_loop_gc():
    import gc
    import weakref

    alerts._reset_for_tests()
    gc.collect()

    loop = asyncio.new_event_loop()
    loop_ref = weakref.ref(loop)
    order: list[str] = []
    in_critical = 0

    async def _contend():
        nonlocal in_critical
        entered_first = asyncio.Event()
        waiter_queued = asyncio.Event()

        async def _worker(tag: str, first: bool):
            nonlocal in_critical
            if not first:
                await entered_first.wait()
                waiter_queued.set()
            async with alerts._get_reconcile_lock():
                in_critical += 1
                assert in_critical == 1
                order.append(f"{tag}:enter")
                if first:
                    entered_first.set()
                    await waiter_queued.wait()
                    await asyncio.sleep(0)
                order.append(f"{tag}:exit")
                in_critical -= 1

        await asyncio.gather(_worker("A", True), _worker("B", False))

    try:
        loop.run_until_complete(_contend())
    finally:
        loop.close()

    assert order == ["A:enter", "A:exit", "B:enter", "B:exit"]
    del loop
    gc.collect()
    gc.collect()
    assert loop_ref() is None
    assert len(alerts._reconcile_locks) == 0


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stale_notify_config_changed_does_not_wipe_newer_config_backoff_or_aba(monkeypatch):
    from concurrent.futures import Future
    from app import memory_server

    alerts._reset_for_tests()
    state_by_char: dict[str, dict] = {
        "CharX": {
            "compress_backup_fail_attempts": 2,
            "compress_backup_fail_fp": "fp-a-x",
            "compress_backup_generation": [1, 1],
            "compress_backup_config_sig": "sig-A",
        },
        "CharY": {
            "compress_backup_fail_attempts": 2,
            "compress_backup_fail_fp": "fp-a-y",
            "compress_backup_generation": [1, 2],
            "compress_backup_config_sig": "sig-A",
        },
    }
    monkeypatch.setattr(memory_server.gates, "_maint_names", lambda: list(state_by_char.keys()))
    monkeypatch.setattr(memory_server.gates, "_maint_view", lambda n: dict(state_by_char.get(n, {})))

    paused_before_y = asyncio.Event()
    resume_n1_on_y = asyncio.Event()
    pause_once = {"done": False}

    async def _amutate(name, mutator):
        if name == "CharY" and not pause_once["done"]:
            pause_once["done"] = True
            paused_before_y.set()
            await resume_n1_on_y.wait()
        changed, result = mutator(state_by_char[name])
        return result

    monkeypatch.setattr(memory_server.gates, "_amutate_maint_state", _amutate)

    # N1 reconciles A -> B and captures expected_config_generation=gen_b.
    alerts.reconcile_config_signature("sig-A")
    alerts.reconcile_config_signature("sig-B")
    sig_b, gen_b = alerts.get_known_config_state()
    assert sig_b == "sig-B"

    n1_task = asyncio.create_task(
        memory_server.review.reset_compress_backup_backoff_for_config_change(
            "sig-B", expected_config_generation=gen_b,
        )
    )
    await paused_before_y.wait()

    # While N1 is paused inside _amutate_maint_state for CharY, N2 reconciles B -> C
    # and CharY records a failure under sig-C.
    alerts.reconcile_config_signature("sig-C")
    state_by_char["CharY"] = {
        "compress_backup_fail_attempts": 2,
        "compress_backup_fail_fp": "fp-c-y",
        "compress_backup_generation": [1, 3],
        "compress_backup_config_sig": "sig-C",
    }

    resume_n1_on_y.set()
    await n1_task

    # CharX (mutated while gen_b was active) was cleared; CharY's sig-C failure MUST remain intact!
    assert state_by_char["CharX"]["compress_backup_fail_attempts"] == 0
    assert state_by_char["CharX"]["compress_backup_config_sig"] == "sig-B"
    assert state_by_char["CharY"]["compress_backup_fail_attempts"] == 2
    assert state_by_char["CharY"]["compress_backup_fail_fp"] == "fp-c-y"
    assert state_by_char["CharY"]["compress_backup_config_sig"] == "sig-C"

    # ABA check: switching C -> B yields a new config_generation (gen_b2 != gen_b),
    # so stale gen_b still refuses to wipe state or cancel trims!
    alerts.reconcile_config_signature("sig-B")
    sig_b2, gen_b2 = alerts.get_known_config_state()
    assert sig_b2 == "sig-B"
    assert gen_b2 > gen_b

    stale_trim_gate = Future()
    memory_server.review._pending_backup_trims["ABAChar"] = ([], stale_trim_gate, None, "sig-C")
    try:
        assert (
            memory_server.review.cancel_pending_backup_trims(
                "sig-B", cancel_unknown=True, expected_config_generation=gen_b,
            )
            == 0
        )
        assert not stale_trim_gate.cancelled()

        await memory_server.review.reset_compress_backup_backoff_for_config_change(
            "sig-B", expected_config_generation=gen_b,
        )
        assert state_by_char["CharY"]["compress_backup_fail_attempts"] == 2
        assert state_by_char["CharY"]["compress_backup_config_sig"] == "sig-C"

        # Current generation gen_b2 succeeds cleanly.
        assert (
            memory_server.review.cancel_pending_backup_trims(
                "sig-B", cancel_unknown=True, expected_config_generation=gen_b2,
            )
            == 1
        )
        assert stale_trim_gate.cancelled()
        await memory_server.review.reset_compress_backup_backoff_for_config_change(
            "sig-B", expected_config_generation=gen_b2,
        )
        assert state_by_char["CharY"]["compress_backup_fail_attempts"] == 0
        assert state_by_char["CharY"]["compress_backup_config_sig"] == "sig-B"
    finally:
        memory_server.review._pending_backup_trims.pop("ABAChar", None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_hard_cap_trim_rechecks_disk_when_clear_epoch_advances_and_fails_safe_on_exhaustion(
    tmp_path, monkeypatch,
):
    import memory.recent as recent_module

    name = "TrimEpochChar"
    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)

    mgr, recent_path = _make_recent_manager(tmp_path, name, api_config=cfg_a)
    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", lambda *a, **kw: None)
    monkeypatch.setattr(recent_module, "RECENT_HARD_CAP_TOKENS", 10)
    history = [HumanMessage(content="word " * 12) for _ in range(8)]
    Path(recent_path).parent.mkdir(parents=True, exist_ok=True)
    raw_before = json.dumps(messages_to_dict(history), ensure_ascii=False)
    Path(recent_path).write_text(raw_before, encoding="utf-8")

    # Part A: tracked config is sig_a; during attempt 1's disk read, another character succeeds
    # under sig_a (bumping clear_epoch while keeping _state.config_signature == sig_a) AND disk
    # moves to cfg_b. aconfirm_summary_config_unchanged MUST re-read, reconcile sig_b, and abort trim!
    alerts._reset_for_tests()
    alerts.record_summary_failure(
        "OtherChar", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_a, current_config_signature=sig_a,
    )
    calls_a = {"n": 0}

    class _EpochBumpingSwitchConfigManager:
        async def aget_model_api_config(self, model_type: str, *, core_config=None):
            calls_a["n"] += 1
            if calls_a["n"] == 1:
                alerts.record_summary_success(config_signature=sig_a, current_config_signature=sig_a)
            return dict(cfg_b)

    status = await mgr.enforce_hard_cap(
        name,
        notify_alert=True,
        alert_config_signature=sig_a,
        abort_on_config_change=True,
        config_manager=_EpochBumpingSwitchConfigManager(),
    )
    assert status == "skipped"
    assert calls_a["n"] == 2
    assert Path(recent_path).read_text(encoding="utf-8") == raw_before
    assert alerts.get_known_config_signature() == sig_b

    # Part B: repeated clear_epoch bumps exhaust max_attempts -> fail safe (False / skipped).
    alerts._reset_for_tests()
    alerts.reconcile_config_signature(sig_a)
    calls_b = {"n": 0}

    class _AlwaysBumpingConfigManager:
        async def aget_model_api_config(self, model_type: str, *, core_config=None):
            calls_b["n"] += 1
            alerts.record_summary_failure(
                "OtherChar", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_a, current_config_signature=sig_a,
            )
            alerts.record_summary_success(config_signature=sig_a, current_config_signature=sig_a)
            return dict(cfg_a)

    confirmed = await alerts.aconfirm_summary_config_unchanged(
        _AlwaysBumpingConfigManager(), sig_a, max_attempts=3,
    )
    assert confirmed is False
    assert calls_b["n"] == 3


@pytest.mark.unit
@pytest.mark.asyncio
async def test_legacy_dead_letter_trim_separates_guard_sig_from_unknown_alert_attribution(
    tmp_path, monkeypatch,
):
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    import memory.recent as recent_module
    from app import memory_server

    name = "LegacyDeadLetterChar"
    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)

    mgr, recent_path = _make_recent_manager(tmp_path, name, api_config=cfg_a)
    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", lambda *a, **kw: None)
    monkeypatch.setattr(recent_module, "RECENT_HARD_CAP_TOKENS", 10)
    history = [HumanMessage(content="word " * 12) for _ in range(8)]
    Path(recent_path).parent.mkdir(parents=True, exist_ok=True)
    raw_before = json.dumps(messages_to_dict(history), ensure_ascii=False)
    Path(recent_path).write_text(raw_before, encoding="utf-8")

    snapshot = list(history)
    fp = recent_module.build_review_fingerprint(snapshot)
    legacy_state = {
        "compress_backup_fail_attempts": MEMORY_LIVENESS_MAX_ATTEMPTS,
        "compress_backup_fail_fp": fp,
        "compress_backup_generation": None,
        "compress_backup_config_sig": None,
    }

    async def _amutate_legacy(char_name, mutator):
        _changed, result = mutator(legacy_state)
        return result

    monkeypatch.setattr(memory_server.gates, "_amutate_maint_state", _amutate_legacy)

    # Part A: legacy dead-letter admitted under sig_a; disk switches to sig_b before commit
    # AND /summary_health reconciles sig_b first (so notify passes cancel_unknown=False).
    # Both cancel_pending_backup_trims(..., cancel_unknown=False) AND pre-commit guard MUST abort!
    alerts._reset_for_tests()
    alerts.reconcile_config_signature(sig_a)
    active_cfg = {"cfg": dict(cfg_a)}

    class _SwitchableCfg:
        async def aget_model_api_config(self, model_type: str, *, core_config=None):
            return dict(active_cfg["cfg"])

    switch_cfg = _SwitchableCfg()
    observed_pending: dict = {}
    orig_enforce = mgr.enforce_hard_cap

    async def _intercept_enforce(*args, **kwargs):
        entry = memory_server.review._pending_backup_trims.get(name)
        assert entry is not None
        observed_pending["entry_sig"] = entry[3]
        observed_pending["alert_sig"] = kwargs.get("alert_config_signature")
        observed_pending["guard_sig"] = kwargs.get("guard_config_signature")
        observed_pending["abort_on_change"] = kwargs.get("abort_on_config_change")
        # Simulate user saving sig_b and /summary_health reconciling sig_b BEFORE notify runs!
        active_cfg["cfg"] = dict(cfg_b)
        alerts.get_summary_health(config_signature=sig_b)
        observed_pending["cancelled_count"] = memory_server.review.cancel_pending_backup_trims(
            sig_b, cancel_unknown=False,
        )
        observed_pending["gate_cancelled"] = entry[1].cancelled()
        return await orig_enforce(*args, **kwargs)

    with patch.object(mgr, "enforce_hard_cap", _intercept_enforce), patch.object(
        memory_server.runtime, "recent_history_manager", mgr,
    ), patch.object(memory_server.runtime, "_config_manager", switch_cfg):
        outcome_a = await memory_server.review._trim_backup_if_current(
            name, snapshot, None, dead_letter=True, request_config_signature="",
        )

    assert outcome_a == "skipped"
    assert observed_pending["entry_sig"] == sig_a
    assert observed_pending["alert_sig"] == ""
    assert observed_pending["guard_sig"] == sig_a
    assert observed_pending["abort_on_change"] is True
    assert observed_pending["cancelled_count"] == 1
    assert observed_pending["gate_cancelled"] is True
    assert Path(recent_path).read_text(encoding="utf-8") == raw_before

    # Part B: legacy dead-letter admitted under sig_a with config remaining sig_a commits AND
    # preserves source_unknown=True (never borrows unrelated current fault reason).
    alerts._reset_for_tests()
    emitted: list[dict] = []
    alerts.register_notice_sink(lambda msg: emitted.append(json.loads(msg)))
    alerts.record_summary_failure(
        "OtherChar", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_a, current_config_signature=sig_a,
    )
    active_cfg["cfg"] = dict(cfg_a)
    with patch.object(memory_server.runtime, "recent_history_manager", mgr), patch.object(
        memory_server.runtime, "_config_manager", switch_cfg,
    ):
        outcome_b = await memory_server.review._trim_backup_if_current(
            name, snapshot, None, dead_letter=True, request_config_signature="",
        )

    assert outcome_b == "committed"
    trim_msg = next(m for m in emitted if m["code"] == alerts.ALERT_HARD_CAP_TRIMMED)
    assert "reason" not in trim_msg["details"]


# ---------------------------------------------------------------------------
# 13. Independent review R5 regressions (IC #7719315344):
#     P1-1 split-process notice withdrawal even when main_server registers local notice sink,
#     P1-2 CredentialStore.auth_revision short lock_timeout avoids 45s blocking on OAuth refresh,
#     P2-3 single config-signature read on background summary success
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_notify_memory_server_config_changed_reconciles_split_process_even_with_local_notice_sink(
    monkeypatch,
):
    from app.main_server import _register_memory_summary_alert_notice
    from main_logic import cross_server
    from main_logic.core import notices
    from main_routers.config_router import core_config
    import utils.internal_http_client as http_client_mod

    _, cur0 = notices.peek_prominent_notices()
    if cur0:
        notices.drain_prominent_notices(cur0)

    alerts._reset_for_tests(instance_id="main-local-inst")
    cross_server.reset_split_process_summary_alert_state()
    # Mirror real main_server on_startup: local notice sink is ALWAYS registered.
    _register_memory_summary_alert_notice({})
    assert alerts.has_notice_sink() is True

    # Enqueue a split-process recoverable notice tracked under a DIFFERENT memory_server instance_id.
    remote_inst = "remote-memory-inst"
    notices.enqueue_prominent_notice(
        {
            "code": f"errors.{alerts.ALERT_CONFIG_ERROR}",
            "message": "old split-process failure",
            "details": {"reason": "auth_or_quota"},
        },
        deduplicate_by_code=True,
    )
    with cross_server._split_process_alert_state_lock:
        cross_server._split_process_enqueued_recoverable_epoch[remote_inst] = 0

    def _make_resp(inst_id: str, clear_epoch: int, changed: bool = True):
        resp = MagicMock()
        resp.is_success = True
        resp.status_code = 200
        resp.json.return_value = {
            "ok": True,
            "changed": changed,
            "instance_id": inst_id,
            "clear_epoch": clear_epoch,
        }
        return resp

    fake_client = MagicMock()
    fake_client.post = AsyncMock(return_value=_make_resp(remote_inst, clear_epoch=1, changed=True))
    monkeypatch.setattr(http_client_mod, "get_internal_http_client", lambda: fake_client)

    changed = await core_config._notify_memory_server_config_changed()
    assert changed is True
    remaining, cur1 = notices.peek_prominent_notices()
    assert not any(n.get("code") in alerts.RECOVERABLE_PROMINENT_NOTICE_CODES for n in remaining)
    with cross_server._split_process_alert_state_lock:
        assert cross_server._split_process_max_clear_epoch_by_instance.get(remote_inst) == 1
    if cur1:
        notices.drain_prominent_notices(cur1)

    # Merged single-process mode (resp_inst == local get_instance_id() with notice sink registered)
    # skips duplicate split-process reconciliation.
    reconcile_spy = MagicMock(wraps=cross_server.reconcile_split_process_recoverable_notices)
    monkeypatch.setattr(cross_server, "reconcile_split_process_recoverable_notices", reconcile_spy)
    fake_client.post = AsyncMock(
        return_value=_make_resp(alerts.get_instance_id(), clear_epoch=2, changed=True)
    )
    changed_merged = await core_config._notify_memory_server_config_changed()
    assert changed_merged is True
    reconcile_spy.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chatgpt_auth_revision_honors_short_lock_timeout_and_degrades_signature_without_blocking(
    tmp_path, monkeypatch,
):
    import time
    from filelock import Timeout as LockTimeout
    from utils.chatgpt_auth.store import PLAN_SCOPE, CredentialStore

    oauth_path = tmp_path / "chatgpt_oauth.json"
    store_setup = CredentialStore(oauth_path)
    store_setup.save(
        "client-1",
        {"sub": "user-1", "email": "u@example.com"},
        {
            "access_token": "at-1",
            "refresh_token": "rt-1",
            "expires_in": 3600,
            "scope": PLAN_SCOPE,
        },
    )

    chatgpt_cfg = {
        "provider_type": "chatgpt",
        "api_protocol": "chatgpt",
        "model": "gpt-5.4-mini",
        "base_url": "https://chatgpt.com/backend-api/codex",
        "api_key": "",
    }
    fake_cfg = MagicMock()
    fake_cfg.local_state_dir = tmp_path
    fake_cfg.get_model_api_config = MagicMock(return_value=dict(chatgpt_cfg))
    fake_cfg.aget_model_api_config = AsyncMock(return_value=dict(chatgpt_cfg))

    baseline_sig = alerts.get_memory_config_signature(fake_cfg)
    assert baseline_sig

    alerts._reset_for_tests()
    alerts.record_summary_failure(
        "Lan", alerts.REASON_AUTH_OR_QUOTA, config_signature=baseline_sig, current_config_signature=baseline_sig,
    )
    monkeypatch.setattr(alerts, "_CHATGPT_AUTH_REVISION_LOCK_TIMEOUT_SECONDS", 0.05)

    # Simulate an in-flight OAuth refresh/sign_out holding chatgpt_oauth.json.lock.
    holder = CredentialStore(oauth_path)
    with holder.lock:
        t0 = time.monotonic()
        with pytest.raises(LockTimeout):
            CredentialStore(oauth_path).auth_revision(lock_timeout=0.05)
        assert time.monotonic() - t0 < 1.5

        t1 = time.monotonic()
        degraded_sync = alerts.get_memory_config_signature(fake_cfg)
        degraded_async = await alerts.aget_memory_config_signature(fake_cfg)
        assert time.monotonic() - t1 < 1.5
        assert degraded_sync == ""
        assert degraded_async == ""
        # Degraded read preserves active fault state (never clears 401).
        health = alerts.get_summary_health(config_signature=degraded_async)
        assert health["healthy"] is False
        assert health["reason"] == alerts.REASON_AUTH_OR_QUOTA

    # Once the lock is released, signature resolution recovers cleanly.
    assert await alerts.aget_memory_config_signature(fake_cfg) == baseline_sig


@pytest.mark.unit
@pytest.mark.asyncio
async def test_background_compression_success_records_model_success_with_single_config_read(
    tmp_path, monkeypatch,
):
    from app import memory_server

    name = "SingleReadSuccessChar"
    cfg_a = {"model": "m-ok", "base_url": "https://api.example/v1", "api_key": "sk-ok"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    alerts._reset_for_tests()
    alerts.record_summary_failure(
        name, alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_a, current_config_signature=sig_a,
    )

    read_count = {"n": 0}

    class _CountingCfg:
        async def aget_model_api_config(self, model_type: str, *, core_config=None):
            read_count["n"] += 1
            return dict(cfg_a)

    counting_cfg = _CountingCfg()
    mgr = MagicMock()
    mgr.compress_history = AsyncMock(return_value=[SystemMessage(content="memo")])
    mgr.merge_backup_memo = AsyncMock(return_value="merged")
    mgr.acommit_compression_experiences = AsyncMock(return_value=None)

    monkeypatch.setattr(memory_server.gates, "_maint_view", lambda _n: {})
    monkeypatch.setattr(memory_server.long_term_sync, "queue_capture", MagicMock())

    with patch.object(memory_server.runtime, "recent_history_manager", mgr), patch.object(
        memory_server.runtime, "_config_manager", counting_cfg,
    ):
        # _on_compress_done(ok=True) is a no-op with 0 config reads after #4871.
        await memory_server.review._on_compress_done(name, [HumanMessage(content="hi")], ok=True)
        assert read_count["n"] == 0

        # Background compression: 1 pre-call config read + 1 post-success recovery read = 2 total
        # (never duplicated inside _clear_compress_backup_failure).
        res = await memory_server.review._compress_backup_snapshot(
            name, [HumanMessage(content="hello"), AIMessage(content="world")], (False, "zh-CN"), None,
        )
    assert res is not None
    assert read_count["n"] == 2
    assert alerts.get_summary_health(config_signature=sig_a)["healthy"] is True


# ---------------------------------------------------------------------------
# 14. CodeRabbit R8 regressions:
#     PC #4922936740 no-op select / inactive sign_out keep credential_revision,
#     PC #4922936746 transient OAuth server_error / temporarily_unavailable retry,
#     PC #4922936750 external disk edit A->B not blocked by stale tracked _state=A
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_chatgpt_credential_revision_ignores_noop_select_and_inactive_sign_out(tmp_path, monkeypatch):
    from utils.chatgpt_auth import store as auth_store

    def _mock_signout_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                json={"revocation_endpoint": "https://auth.openai.com/oauth/revoke"},
            )
        return httpx.Response(200)

    monkeypatch.setattr(
        auth_store,
        "http_client",
        lambda: httpx.Client(transport=httpx.MockTransport(_mock_signout_handler)),
    )

    oauth_path = tmp_path / "chatgpt_oauth.json"
    store = auth_store.CredentialStore(oauth_path)
    tok = {
        "access_token": "at",
        "refresh_token": "rt",
        "expires_in": 3600,
        "scope": auth_store.PLAN_SCOPE,
    }
    store.save("acct-a", {"sub": "sub-a", "email": "a@example.com"}, tok)
    store.save("acct-b", {"sub": "sub-b", "email": "b@example.com"}, tok)
    rev_active_b = store.auth_revision()
    assert rev_active_b.startswith("acct-b:")

    # Re-selecting the already-active account must NOT bump revision.
    store.select("acct-b")
    assert store.auth_revision() == rev_active_b

    # Signing out an INACTIVE account must NOT bump revision for active acct-b.
    store.sign_out("acct-a")
    assert store.auth_revision() == rev_active_b

    # Re-logging in acct-a (save) and switching active account still bumps revision.
    store.save("acct-a", {"sub": "sub-a", "email": "a@example.com"}, tok)
    rev_relogin_a = store.auth_revision()
    assert rev_relogin_a != rev_active_b
    assert rev_relogin_a.startswith("acct-a:")

    store.select("acct-b")
    rev_switch_b = store.auth_revision()
    assert rev_switch_b != rev_relogin_a
    assert rev_switch_b.startswith("acct-b:")

    # Same-account re-login (save) MUST still bump revision.
    store.save("acct-b", {"sub": "sub-b", "email": "b@example.com"}, tok)
    rev_relogin_b = store.auth_revision()
    assert rev_relogin_b != rev_switch_b

    # Signing out the ACTIVE account MUST bump revision.
    store.sign_out("acct-b")
    rev_signout_b = store.auth_revision()
    assert rev_signout_b != rev_relogin_b
    assert rev_signout_b.startswith("acct-a:")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_chatgpt_transient_oauth_codes_classify_network_and_retry_stage1_and_stage2(
    tmp_path, monkeypatch,
):
    import memory.recent as recent_module
    from utils.chatgpt_auth.store import ChatGPTAuthError

    monkeypatch.setattr("memory.recent.asyncio.sleep", AsyncMock())
    mgr, _ = _make_recent_manager(tmp_path)

    for transient_code in ("temporarily_unavailable", "server_error"):
        exc = ChatGPTAuthError(
            "ChatGPT sign-in is temporarily unavailable. Try again.",
            code=transient_code,
        )
        assert exc.status_code == 401  # default status_code on ChatGPTAuthError
        assert alerts.classify_summary_exception(exc) == alerts.REASON_RATE_LIMIT_OR_NETWORK
        assert recent_module._is_non_retryable_client_error(exc) is False

        # Stage 1 retries 3x.
        llm_s1 = _StubLLM([exc, exc, exc])
        mgr._get_llm = lambda _llm=llm_s1: _llm
        out_s1: dict = {}
        res_s1 = await mgr.compress_history([HumanMessage(content="hi")], "Lan", False, failure_out=out_s1)
        assert res_s1 is None
        assert llm_s1.calls == 3
        assert out_s1["reason"] == alerts.REASON_RATE_LIMIT_OR_NETWORK

        # Stage 2 (further_compress, max_retries=2) also exhausts all retries.
        llm_s2 = _StubLLM([exc, exc])
        mgr._get_llm = lambda _llm=llm_s2: _llm
        out_s2: dict = {}
        res_s2 = await mgr.further_compress("previous summary text", failure_out=out_s2)
        assert res_s2 is None
        assert llm_s2.calls == 2
        assert out_s2["reason"] == alerts.REASON_RATE_LIMIT_OR_NETWORK

    # invalid_grant still classifies as auth_or_quota and aborts on attempt 1 in Stage 1 & Stage 2.
    invalid_grant = ChatGPTAuthError(
        "ChatGPT authorization expired or was denied. Continue with ChatGPT again.",
        code="invalid_grant",
    )
    assert alerts.classify_summary_exception(invalid_grant) == alerts.REASON_AUTH_OR_QUOTA
    assert recent_module._is_non_retryable_client_error(invalid_grant) is True

    llm_ig_s1 = _StubLLM([invalid_grant, invalid_grant, invalid_grant])
    mgr._get_llm = lambda: llm_ig_s1
    out_ig_s1: dict = {}
    assert await mgr.compress_history([HumanMessage(content="hi")], "Lan", False, failure_out=out_ig_s1) is None
    assert llm_ig_s1.calls == 1
    assert out_ig_s1["reason"] == alerts.REASON_AUTH_OR_QUOTA

    llm_ig_s2 = _StubLLM([invalid_grant, invalid_grant, invalid_grant])
    mgr._get_llm = lambda: llm_ig_s2
    out_ig_s2: dict = {}
    assert await mgr.further_compress("previous summary text", failure_out=out_ig_s2) is None
    assert llm_ig_s2.calls == 1
    assert out_ig_s2["reason"] == alerts.REASON_AUTH_OR_QUOTA


@pytest.mark.unit
@pytest.mark.asyncio
async def test_legacy_dead_letter_trim_after_external_disk_edit_reconciles_and_does_not_stall(
    tmp_path, monkeypatch,
):
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    import memory.recent as recent_module
    from app import memory_server

    name = "ExternalEditDeadLetterChar"
    cfg_a = {"model": "m-old", "base_url": "https://api.example/v1", "api_key": "sk-old-A"}
    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_a = alerts.compute_memory_config_signature(cfg_a)
    sig_b = alerts.compute_memory_config_signature(cfg_b)

    mgr, recent_path = _make_recent_manager(tmp_path, name, api_config=cfg_b)
    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", lambda *a, **kw: None)
    monkeypatch.setattr(recent_module, "RECENT_HARD_CAP_TOKENS", 10)
    history = [HumanMessage(content="word " * 12) for _ in range(8)]
    Path(recent_path).parent.mkdir(parents=True, exist_ok=True)
    Path(recent_path).write_text(json.dumps(messages_to_dict(history), ensure_ascii=False), encoding="utf-8")

    # Tracked in-memory state still holds sig_a (user edited core_config.json externally to cfg_b).
    alerts._reset_for_tests()
    alerts.record_summary_failure(
        "OtherChar", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_a, current_config_signature=sig_a,
    )
    assert alerts.get_known_config_signature() == sig_a

    # Direct helper check: fresh disk read == expected sig_b reconciles tracked state A -> B and returns True.
    fake_cfg_b = MagicMock()
    fake_cfg_b.aget_model_api_config = AsyncMock(return_value=dict(cfg_b))
    assert await alerts.aconfirm_summary_config_unchanged(fake_cfg_b, sig_b) is True
    assert alerts.get_known_config_signature() == sig_b
    assert alerts.get_summary_health(config_signature=sig_b)["healthy"] is True

    # End-to-end legacy dead-letter trim with tracked state lagging at sig_a while disk is already cfg_b:
    # admission reads sig_b, pre-commit re-reads sig_b -> reconciles sig_b and commits instead of stalling!
    alerts._reset_for_tests()
    alerts.reconcile_config_signature(sig_a)
    snapshot = list(history)
    legacy_state = {
        "compress_backup_fail_attempts": MEMORY_LIVENESS_MAX_ATTEMPTS,
        "compress_backup_fail_fp": recent_module.build_review_fingerprint(snapshot),
        "compress_backup_generation": None,
        "compress_backup_config_sig": None,
    }

    async def _amutate_legacy(_name, mutator):
        _changed, result = mutator(legacy_state)
        return result

    monkeypatch.setattr(memory_server.gates, "_amutate_maint_state", _amutate_legacy)
    with patch.object(memory_server.runtime, "recent_history_manager", mgr), patch.object(
        memory_server.runtime, "_config_manager", fake_cfg_b,
    ):
        outcome = await memory_server.review._trim_backup_if_current(
            name, snapshot, None, dead_letter=True, request_config_signature="",
        )
    assert outcome == "committed"
    assert alerts.get_known_config_signature() == sig_b


# ---------------------------------------------------------------------------
# 15. Independent review R6 regressions (IC #7720789968):
#     P1-1 read_cache.invalidate() under NEKO_CONFIG_READ_CACHE=1 across
#          notify_memory_config_changed, reload_memory_components, and
#          aconfirm_summary_config_unchanged;
#     P1-2 clear_if_unknown=True on explicit config change vs healthy/passive;
#     P1-3 Depends(_refuse_browsers) on POST /internal/memory/notify_config_changed;
#     Item 4 HTTP 400 narrow overrides, ChatGPTResponseError, and config precheck
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_read_cache_invalidation_under_enabled_cache_for_notify_reload_and_trim_confirm(
    tmp_path, monkeypatch, clean_user_data_dir,
):
    from app import memory_server
    from tests.fake_clock import patch_module_clock
    from utils.config_manager import get_config_manager, read_cache
    from utils.subscriptions.store import SubscriptionStore

    monkeypatch.setenv("NEKO_CONFIG_READ_CACHE", "1")
    patch_module_clock(monkeypatch, read_cache, monotonic=lambda: 1000.0)
    read_cache.invalidate()
    cm = get_config_manager("N.E.K.O")
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    cm.ensure_local_state_directory()
    core_path = cm.config_dir / "core_config.json"
    subs_path = cm.local_state_dir / "subscriptions.json"
    saved = {p: (p.read_bytes() if p.exists() else None) for p in (core_path, subs_path)}
    try:
        def _write_raw(path: Path, data: dict) -> None:
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        base_core = {
            "coreApi": "qwen",
            "assistApi": "qwen",
            "assistApiKeyQwen": "sk-key-v1",
            "assistApiKeyDoubao": "sk-doubao-sub",
        }
        _write_raw(core_path, base_core)
        subs_path.unlink(missing_ok=True)

        # Prime read_cache with v1 config and record an active fault on v1.
        cfg_v1 = cm.get_model_api_config("memory")
        assert cfg_v1["api_key"] == "sk-key-v1"
        sig_v1 = await alerts.aget_memory_config_signature(cm)
        assert sig_v1

        alerts._reset_for_tests()
        alerts.record_summary_failure(
            "Lan", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_v1, current_config_signature=sig_v1,
        )

        # Simulate split-process save: another process rewrites core_config.json within the 2s TTL!
        _write_raw(core_path, dict(base_core, assistApiKeyQwen="sk-key-v2"))
        # Confirm cache IS actually stale before notify (proving test is non-vacuous).
        assert cm.get_model_api_config("memory")["api_key"] == "sk-key-v1"

        with patch.object(memory_server.runtime, "_config_manager", cm), patch.object(
            memory_server.review, "reset_compress_backup_backoff_for_config_change", AsyncMock(),
        ):
            resp = await memory_server.routes.notify_memory_config_changed()
        assert resp["ok"] is True
        assert resp["changed"] is True
        assert resp["clear_epoch"] == 1
        assert cm.get_model_api_config("memory")["api_key"] == "sk-key-v2"
        sig_v2 = alerts.get_known_config_signature()
        assert sig_v2 and sig_v2 != sig_v1

        # Re-prime cache with v2, then simulate another process writing subscriptions.json
        # within the 2s TTL (writing via a separate staging path so read_cache is NOT invalidated):
        # aconfirm_summary_config_unchanged MUST invalidate read_cache and detect the subscription change!
        staged_subs = tmp_path / "external_subs.json"
        ext_store = SubscriptionStore(staged_subs)
        ext_store.set_tier("ark_coding_plan", "memory", "doubao-seed-2.1-pro")
        ext_store.set_enabled("ark_coding_plan", True)
        subs_path.write_bytes(staged_subs.read_bytes())

        # Cached read still sees stale v2 before aconfirm_summary_config_unchanged runs.
        assert cm.get_model_api_config("memory")["api_key"] == "sk-key-v2"
        assert await alerts.aconfirm_summary_config_unchanged(cm, sig_v2) is False
        sig_v3 = alerts.get_known_config_signature()
        assert sig_v3 and sig_v3 != sig_v2
        assert cm.get_model_api_config("memory")["subscription"] == "ark_coding_plan"

        # Re-prime cache with v3, then simulate another process disabling subscription & changing key
        # within the 2s TTL: reload_memory_components MUST invalidate read_cache and reconcile v4!
        subs_path.unlink(missing_ok=True)
        _write_raw(core_path, dict(base_core, assistApiKeyQwen="sk-key-v4"))
        assert cm.get_model_api_config("memory")["subscription"] == "ark_coding_plan"

        for attr in (
            "recent_history_manager",
            "settings_manager",
            "time_manager",
            "fact_store",
            "persona_manager",
            "reflection_engine",
            "cursor_store",
            "outbox",
            "event_log",
            "reconciler",
            "fact_dedup_resolver",
            "pinned_fact_store",
            "experience_store",
            "user_profile_store",
        ):
            monkeypatch.setattr(memory_server.runtime, attr, None)
        monkeypatch.setattr(memory_server.runtime, "_defer_time_manager_cleanup", MagicMock())
        monkeypatch.setattr(cm, "load_characters", MagicMock(return_value={"猫娘": {}}))

        with patch.object(memory_server.runtime, "_config_manager", cm), patch.object(
            memory_server.runtime, "CompressedRecentHistoryManager", MagicMock(),
        ), patch.object(
            memory_server.runtime, "ImportantSettingsManager", MagicMock(),
        ), patch.object(
            memory_server.runtime, "TimeIndexedMemory", MagicMock(),
        ), patch.object(
            memory_server.runtime, "FactStore", MagicMock(),
        ), patch.object(
            memory_server.runtime, "PersonaManager", MagicMock(),
        ), patch.object(
            memory_server.runtime, "ReflectionEngine", MagicMock(),
        ), patch.object(
            memory_server.runtime, "CursorStore", MagicMock(),
        ), patch.object(
            memory_server.runtime, "Outbox", MagicMock(),
        ), patch.object(
            memory_server.runtime, "EventLog", MagicMock(),
        ), patch.object(
            memory_server.runtime, "Reconciler", MagicMock(),
        ), patch.object(
            memory_server.runtime, "_register_evidence_handlers", MagicMock(),
        ), patch.object(
            memory_server.review, "reconcile_character_derived_task_admission", AsyncMock(),
        ), patch.object(
            memory_server.review, "reset_compress_backup_backoff_for_config_change", AsyncMock(),
        ), patch("app.memory_server.long_term_sync.register_replay", MagicMock()), patch(
            "app.memory_server.long_term_sync.resume_captures", MagicMock(),
        ), patch("memory.analytics.snapshots.register_snapshot_restore_replay", MagicMock()):
            ok = await memory_server.runtime.reload_memory_components()
        assert ok is True
        assert cm.get_model_api_config("memory")["api_key"] == "sk-key-v4"
        sig_v4 = alerts.get_known_config_signature()
        assert sig_v4 and sig_v4 != sig_v3
    finally:
        for p, data in saved.items():
            if data is None:
                p.unlink(missing_ok=True)
            else:
                p.write_bytes(data)
        read_cache.invalidate()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_explicit_config_change_clears_active_fault_recorded_with_empty_signature(monkeypatch):
    from app import memory_server

    cfg_fixed = {"model": "m-fixed", "base_url": "https://api.example/v1", "api_key": "sk-fixed"}
    sig_fixed = alerts.compute_memory_config_signature(cfg_fixed)
    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(return_value=dict(cfg_fixed))

    # Case A: active fault recorded while _state.config_signature == "" (e.g. strict read/lock timeout).
    alerts._reset_for_tests()
    cleared_calls: list[int] = []
    alerts.register_notice_sink(lambda _msg: None, on_clear=lambda: cleared_calls.append(1))
    first_alert = alerts.record_summary_failure(
        "Lan", alerts.REASON_AUTH_OR_QUOTA, config_signature="", current_config_signature="",
    )
    assert first_alert is not None
    assert alerts.get_known_config_signature() == ""
    assert alerts.get_clear_epoch() == 0

    with patch.object(memory_server.runtime, "_config_manager", fake_cfg), patch.object(
        memory_server.review, "reset_compress_backup_backoff_for_config_change", AsyncMock(),
    ):
        resp = await memory_server.routes.notify_memory_config_changed()

    assert resp["ok"] is True
    assert resp["changed"] is True
    assert resp["clear_epoch"] == 1
    assert len(cleared_calls) == 1
    assert alerts.get_known_config_signature() == sig_fixed
    health = alerts.get_summary_health(config_signature=sig_fixed)
    assert health["healthy"] is True
    assert health["consecutive_failures"] == 0
    assert health["active_alert"] is None

    # Case B: healthy state with _state.config_signature == "" does NOT spuriously bump clear_epoch!
    alerts._reset_for_tests()
    cleared_calls.clear()
    alerts.register_notice_sink(lambda _msg: None, on_clear=lambda: cleared_calls.append(1))
    with patch.object(memory_server.runtime, "_config_manager", fake_cfg), patch.object(
        memory_server.review, "reset_compress_backup_backoff_for_config_change", AsyncMock(),
    ):
        resp_healthy = await memory_server.routes.notify_memory_config_changed()

    assert resp_healthy["ok"] is True
    assert resp_healthy["changed"] is False
    assert resp_healthy["clear_epoch"] == 0
    assert cleared_calls == []
    assert alerts.get_known_config_signature() == sig_fixed


@pytest.mark.unit
def test_notify_memory_config_changed_refuses_browser_origin_and_allows_internal_calls(monkeypatch):
    from fastapi.testclient import TestClient
    from app import memory_server

    cfg = {"model": "m-csrf", "base_url": "https://api.example/v1", "api_key": "sk-csrf"}
    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(return_value=dict(cfg))
    monkeypatch.setattr(memory_server.runtime, "_memory_runtime_init_completed", True)
    monkeypatch.setattr(memory_server.runtime, "_memory_storage_blocked_after_init", False)
    monkeypatch.setattr(memory_server.runtime, "_config_manager", fake_cfg)
    monkeypatch.setattr(
        memory_server.review, "reset_compress_backup_backoff_for_config_change", AsyncMock(),
    )

    client = TestClient(
        memory_server.runtime.app,
        base_url="http://127.0.0.1:48915",
        client=("127.0.0.1", 50000),
    )
    try:
        for browser_headers in (
            {"Origin": "https://evil.example"},
            {"Sec-Fetch-Site": "cross-site"},
        ):
            r_blocked = client.post(
                "/internal/memory/notify_config_changed",
                headers=browser_headers,
            )
            assert r_blocked.status_code == 403
            assert r_blocked.json()["detail"]["reason"] == "untrusted_origin"

        r_ok = client.post("/internal/memory/notify_config_changed")
        assert r_ok.status_code == 200
        assert r_ok.json()["ok"] is True
    finally:
        client.close()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_http_400_narrow_overrides_chatgpt_response_error_and_config_precheck_symmetry(
    tmp_path, monkeypatch,
):
    import memory.recent as recent_module
    from utils.llm_client.chatgpt_client import ChatGPTResponseError

    # 4a: Ordinary HTTP 400 content-moderation/parameter messages stay invalid_request
    #     instead of triggering false MEMORY_SUMMARY_CONFIG_ERROR via broad substrings.
    assert alerts.classify_summary_exception(
        _StatusError("Request rejected: forbidden content detected", status_code=400)
    ) == alerts.REASON_INVALID_REQUEST
    assert alerts.classify_summary_exception(
        _StatusError("Malformed payload: invalid token in JSON body", status_code=400)
    ) == alerts.REASON_INVALID_REQUEST
    assert alerts.classify_summary_exception(
        _StatusError("Parameter error: requested tool does not exist", status_code=400)
    ) == alerts.REASON_INVALID_REQUEST
    assert alerts.classify_summary_exception(
        _StatusError("Validation error: forbidden parameter value", status_code=422)
    ) == alerts.REASON_INVALID_REQUEST

    # High-confidence provider HTTP 400 billing/key/model signals still override accurately.
    assert alerts.classify_summary_exception(
        _StatusError("Access denied: Arrearage - account overdue", status_code=400, code="Arrearage")
    ) == alerts.REASON_AUTH_OR_QUOTA
    assert alerts.classify_summary_exception(
        _StatusError("insufficient_balance on account", status_code=400)
    ) == alerts.REASON_AUTH_OR_QUOTA
    assert alerts.classify_summary_exception(
        _StatusError("invalid_api_key provided", status_code=400)
    ) == alerts.REASON_AUTH_OR_QUOTA
    assert alerts.classify_summary_exception(
        _StatusError("model_not_found: gpt-99", status_code=400, code="model_not_found")
    ) == alerts.REASON_MODEL_OR_ENDPOINT

    # 4b: ChatGPTResponseError 429 plan-usage limit classifies as auth_or_quota & aborts on attempt 1
    #     in Stage 1 & Stage 2; content safety block classifies as invalid_request & aborts on attempt 1;
    #     transient stream cutoff remains rate_limit_or_network & retryable.
    plan_limit = ChatGPTResponseError(
        "ChatGPT plan usage is unavailable or its limit was reached. Check ChatGPT Settings → Usage.",
        status_code=429,
    )
    usage_limit = ChatGPTResponseError(
        "ChatGPT usage limit reached. Check ChatGPT Settings → Usage and retry later.",
        status_code=429,
    )
    safety_block = ChatGPTResponseError("ChatGPT blocked the response due to content_policy.")
    stream_cutoff = ChatGPTResponseError("ChatGPT stream ended before completion. Please retry.")

    for lim_exc in (plan_limit, usage_limit):
        assert alerts.classify_summary_exception(lim_exc) == alerts.REASON_AUTH_OR_QUOTA
        assert recent_module._is_non_retryable_client_error(lim_exc) is True

    assert alerts.classify_summary_exception(safety_block) == alerts.REASON_INVALID_REQUEST
    assert recent_module._is_non_retryable_client_error(safety_block) is True
    assert alerts.classify_summary_exception(stream_cutoff) == alerts.REASON_RATE_LIMIT_OR_NETWORK
    assert recent_module._is_non_retryable_client_error(stream_cutoff) is False

    monkeypatch.setattr("memory.recent.asyncio.sleep", AsyncMock())
    mgr, _ = _make_recent_manager(tmp_path)

    llm_lim_s1 = _StubLLM([plan_limit, plan_limit, plan_limit])
    mgr._get_llm = lambda: llm_lim_s1
    out_s1: dict = {}
    assert await mgr.compress_history([HumanMessage(content="hi")], "Lan", False, failure_out=out_s1) is None
    assert llm_lim_s1.calls == 1
    assert out_s1["reason"] == alerts.REASON_AUTH_OR_QUOTA

    llm_lim_s2 = _StubLLM([usage_limit, usage_limit])
    mgr._get_llm = lambda: llm_lim_s2
    out_s2: dict = {}
    assert await mgr.further_compress("previous summary", failure_out=out_s2) is None
    assert llm_lim_s2.calls == 1
    assert out_s2["reason"] == alerts.REASON_AUTH_OR_QUOTA

    llm_safety = _StubLLM([safety_block, safety_block, safety_block])
    mgr._get_llm = lambda: llm_safety
    out_safety: dict = {}
    assert await mgr.compress_history([HumanMessage(content="hi")], "Lan", False, failure_out=out_safety) is None
    assert llm_safety.calls == 1
    assert out_safety["reason"] == alerts.REASON_INVALID_REQUEST

    # 4c: classify_summary_config_error reuses _is_chatgpt_oauth_config symmetrically.
    assert alerts.classify_summary_config_error(
        {"model": "gpt-5.4-mini", "api_protocol": "chatgpt", "base_url": "", "api_key": ""}
    ) is None
    assert alerts.classify_summary_config_error(
        {"model": "gpt-5.4-mini", "subscription": "chatgpt", "base_url": "", "api_key": ""}
    ) is None
    assert alerts.classify_summary_config_error(
        {"model": "gpt-4o-mini", "provider_type": "openai", "base_url": "https://api.openai.com/v1", "api_key": ""}
    ) == "missing memory model api_key"


# ---------------------------------------------------------------------------
# 16. Independent review R7 regressions (IC #7721536916):
#     Item 1 passive reads must not claim unknown-origin active fault before
#            explicit notify_memory_config_changed(clear_if_unknown=True);
#     Item 2 _get_llm() strict core_config read prevents false CONFIG_ERROR;
#     Item 3 split-process multi-role summary alert broadcast symmetry;
#     Item 4 stale unknown-origin failure/success ignored against known config;
#     Item 5-1 shutdown_event_handler drains _pending_reload_reconcile_tasks
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_passive_reads_do_not_claim_unknown_origin_fault_before_explicit_config_notify():
    from app import memory_server

    cfg_b = {"model": "m-new", "base_url": "https://api.example/v1", "api_key": "sk-new-B"}
    sig_b = alerts.compute_memory_config_signature(cfg_b)
    fake_cfg = MagicMock()
    fake_cfg.aget_model_api_config = AsyncMock(return_value=dict(cfg_b))

    alerts._reset_for_tests()
    cleared_calls: list[int] = []
    alerts.register_notice_sink(lambda _msg: None, on_clear=lambda: cleared_calls.append(1))

    # Unknown-origin active failure recorded while tracked config_signature == "".
    first = alerts.record_summary_failure(
        "Lan", alerts.REASON_AUTH_OR_QUOTA, config_signature="", current_config_signature="",
    )
    assert first is not None
    assert alerts.get_known_config_signature() == ""

    # Passive reads (GET /summary_health and split-process snapshot) seeing sig_b MUST NOT claim it!
    health_before = alerts.get_summary_health(config_signature=sig_b)
    assert health_before["healthy"] is False
    assert alerts.get_known_config_signature() == ""
    alerts.register_notice_sink(None, on_clear=lambda: cleared_calls.append(1))
    _split_alerts, _inst, ep_before = alerts.get_split_process_alert_snapshot(config_signature=sig_b)
    assert ep_before == 0
    assert alerts.get_known_config_signature() == ""
    assert cleared_calls == []

    # Re-attach sink to observe explicit clear_if_unknown=True notification firing on_clear.
    alerts.register_notice_sink(lambda _msg: None, on_clear=lambda: cleared_calls.append(1))
    with patch.object(memory_server.runtime, "_config_manager", fake_cfg), patch.object(
        memory_server.review, "reset_compress_backup_backoff_for_config_change", AsyncMock(),
    ):
        resp = await memory_server.routes.notify_memory_config_changed()

    assert resp["ok"] is True
    assert resp["changed"] is True
    assert resp["clear_epoch"] == 1
    assert cleared_calls == [1]
    assert alerts.get_known_config_signature() == sig_b
    assert alerts.get_summary_health(config_signature=sig_b)["healthy"] is True

    # Healthy startup still initializes "" -> sig_b without bumping clear_epoch.
    alerts._reset_for_tests()
    h_init = alerts.get_summary_health(config_signature=sig_b)
    assert h_init["healthy"] is True
    assert alerts.get_known_config_signature() == sig_b
    assert alerts.get_clear_epoch() == 0

    # A new failure with explicit req_sig == cur_sig == sig_b still claims sig_b cleanly.
    alerts._reset_for_tests()
    alerts.record_summary_failure(
        "Lan", alerts.REASON_AUTH_OR_QUOTA, config_signature="", current_config_signature="",
    )
    assert alerts.get_known_config_signature() == ""
    alerts.record_summary_failure(
        "Lan", alerts.REASON_AUTH_OR_QUOTA, config_signature=sig_b, current_config_signature=sig_b,
    )
    assert alerts.get_known_config_signature() == sig_b


@pytest.mark.unit
@pytest.mark.asyncio
async def test_get_llm_uses_strict_core_config_read_so_transient_io_errors_retry_without_false_config_alert(
    tmp_path, monkeypatch, clean_user_data_dir,
):
    from utils.config_manager import get_config_manager

    monkeypatch.setattr("memory.recent.asyncio.sleep", AsyncMock())

    # Part A: transient PermissionError / JSONDecodeError from get_core_config(strict=True)
    # raises SummaryConfigReadError, retries 3x as rate_limit_or_network, and NEVER pollutes sig_box!
    for raw_exc in (
        PermissionError("Access denied by antivirus"),
        json.JSONDecodeError("Expecting value", "{bad", 0),
    ):
        read_calls = {"n": 0}

        class _FlakyStrictCM:
            def get_core_config(self, *, strict: bool = False):
                read_calls["n"] += 1
                if strict:
                    raise raw_exc
                return {"coreApi": "qwen", "assistApi": "qwen", "assistApiKeyQwen": ""}

            def get_model_api_config(self, model_type: str, *, _core_config=None):
                return {"model": "qwen-max", "base_url": "https://dashscope.example/v1", "api_key": ""}

        mgr, _ = _make_recent_manager(tmp_path)
        mgr._config_manager = _FlakyStrictCM()

        with pytest.raises(alerts.SummaryConfigReadError) as exc_info:
            mgr._get_llm()
        assert alerts.classify_summary_exception(exc_info.value) == alerts.REASON_RATE_LIMIT_OR_NETWORK

        read_calls["n"] = 0
        failure_out: dict = {}
        with alerts.capture_summary_config_signature() as sig_box:
            res = await mgr.compress_history([HumanMessage(content="hi")], "Lan", False, failure_out=failure_out)
        assert res is None
        assert read_calls["n"] == 3
        assert sig_box[0] == ""
        assert failure_out["reason"] == alerts.REASON_RATE_LIMIT_OR_NETWORK

    # Part B: missing core_config.json (brand-new unconfigured user) still resolves default config
    # via get_core_config(strict=True) and reports SummaryConfigError("missing memory model api_key")!
    cm = get_config_manager("N.E.K.O")
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    core_path = cm.config_dir / "core_config.json"
    saved = core_path.read_bytes() if core_path.exists() else None
    try:
        core_path.unlink(missing_ok=True)
        mgr_missing, _ = _make_recent_manager(tmp_path)
        mgr_missing._config_manager = cm
        with pytest.raises(alerts.SummaryConfigError) as cfg_exc:
            mgr_missing._get_llm()
        assert alerts.classify_summary_exception(cfg_exc.value) == alerts.REASON_AUTH_OR_QUOTA
    finally:
        if saved is not None:
            core_path.write_bytes(saved)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_split_process_multi_role_alert_broadcasts_to_online_role_without_prominent_fallback(
    monkeypatch,
):
    from starlette.websockets import WebSocketState
    from app.main_server import character_runtime
    from main_logic import cross_server
    from main_logic.core import notices

    _, cur0 = notices.peek_prominent_notices()
    if cur0:
        notices.drain_prominent_notices(cur0)

    cross_server.reset_split_process_summary_alert_state()

    ws_b = SimpleNamespace(
        client_state=WebSocketState.CONNECTED,
        send_text=AsyncMock(return_value=None),
    )
    ws_a_closed = SimpleNamespace(
        client_state=WebSocketState.DISCONNECTED,
        send_text=AsyncMock(return_value=None),
    )
    fake_roles = {
        "CharA": SimpleNamespace(session_manager=SimpleNamespace(websocket=ws_a_closed)),
        "CharB": SimpleNamespace(session_manager=SimpleNamespace(websocket=ws_b)),
    }
    monkeypatch.setattr(character_runtime, "role_state", fake_roles)

    responses = [
        (
            True,
            "",
            {
                "status": "settled",
                "summary_alert_instance_id": "inst-multi",
                "summary_alert_clear_epoch": 0,
                "summary_alerts": [
                    {
                        "instance_id": "inst-multi",
                        "seq": 1,
                        "code": alerts.ALERT_CONFIG_ERROR,
                        "details": {"reason": "auth_or_quota"},
                    }
                ],
            },
        ),
        (
            True,
            "",
            {
                "status": "settled",
                "summary_alert_instance_id": "inst-multi",
                "summary_alert_clear_epoch": 0,
                "summary_alerts": [
                    {
                        "instance_id": "inst-multi",
                        "seq": 2,
                        "code": alerts.ALERT_CONFIG_ERROR,
                        "details": {"reason": "auth_or_quota", "consecutive_failures": 2},
                    }
                ],
            },
        ),
    ]
    monkeypatch.setattr(cross_server, "_post_memory_server", AsyncMock(side_effect=lambda *a, **kw: responses.pop(0)))
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))

    async def _settle_char_a():
        q: asyncio.Queue = asyncio.Queue()
        t = asyncio.create_task(
            cross_server.run_sync_connector(
                q,
                "CharA",
                config={"bullet": False},
                status_callback=lambda _raw: False,
                summary_alert_callback=character_runtime._broadcast_summary_alert_status,
            )
        )
        try:
            q.put_nowait({"type": "system", "data": "renew session"})
            done = asyncio.get_running_loop().create_future()
            q.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
            await asyncio.wait_for(done, timeout=2.0)
        finally:
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t

    # 1. CharA is disconnected, but CharB is connected -> live toast reaches CharB, NO prominent fallback!
    await _settle_char_a()
    assert ws_b.send_text.await_count == 1
    sent_obj = json.loads(ws_b.send_text.await_args.args[0])
    assert sent_obj["type"] == "status"
    assert json.loads(sent_obj["message"])["code"] == alerts.ALERT_CONFIG_ERROR
    pending_1, _ = notices.peek_prominent_notices()
    assert not any(n.get("code") == f"errors.{alerts.ALERT_CONFIG_ERROR}" for n in pending_1)

    # 2. All roles disconnected -> gracefully falls back to prominent_notice queue!
    ws_b.client_state = WebSocketState.DISCONNECTED
    await _settle_char_a()
    pending_2, cur2 = notices.peek_prominent_notices()
    assert any(n.get("code") == f"errors.{alerts.ALERT_CONFIG_ERROR}" for n in pending_2)
    if cur2:
        notices.drain_prominent_notices(cur2)


@pytest.mark.unit
def test_stale_unknown_origin_failure_and_success_ignored_when_active_config_is_known():
    alerts._reset_for_tests()
    alerts.reconcile_config_signature("sig-B")
    _sig, active_gen = alerts.get_known_config_state()
    assert active_gen >= 1

    # Record one real failure under sig-B.
    alerts.record_summary_failure(
        "Lan", alerts.REASON_INVALID_OUTPUT, config_signature="sig-B", current_config_signature="sig-B",
    )
    assert alerts.get_summary_health()["consecutive_failures"] == 1

    # Stale observation with empty req_sig & empty cur_sig MUST NOT mutate or clear sig-B!
    stale_fail = alerts.record_summary_failure(
        "Lan",
        alerts.REASON_AUTH_OR_QUOTA,
        config_signature="",
        current_config_signature="",
        observed_config_generation=active_gen - 1,
    )
    assert stale_fail is None
    assert alerts.get_summary_health()["consecutive_failures"] == 1
    assert alerts.get_summary_health()["reason"] == alerts.REASON_INVALID_OUTPUT

    stale_ok = alerts.record_summary_success(
        config_signature="",
        current_config_signature="",
        observed_config_generation=active_gen - 1,
    )
    assert stale_ok is False
    assert alerts.get_summary_health()["consecutive_failures"] == 1
    assert alerts.get_summary_health()["healthy"] is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_memory_server_shutdown_drains_and_cancels_pending_reload_reconcile_tasks(monkeypatch):
    from app import memory_server

    never_done = asyncio.Event()

    async def _hung_reconcile():
        await never_done.wait()

    hung_task = asyncio.create_task(_hung_reconcile())
    memory_server.runtime._pending_reload_reconcile_tasks.add(hung_task)
    hung_task.add_done_callback(memory_server.runtime._pending_reload_reconcile_tasks.discard)

    monkeypatch.setattr(memory_server.runtime, "_recent_sync_wake_task", None)
    monkeypatch.setattr(memory_server.runtime, "embedding_warmup_worker", None)
    monkeypatch.setattr(memory_server.runtime, "time_manager", None)
    monkeypatch.setattr(memory_server.runtime, "_deferred_time_managers", [])
    monkeypatch.setattr(memory_server.long_term_sync, "close", AsyncMock(return_value=None))
    monkeypatch.setattr(
        "app.memory_server.knowledge_routes.stop_knowledge_runtime",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        "utils.token_tracker.TokenTracker.get_instance",
        lambda: SimpleNamespace(submit_save=lambda **_kw: None),
    )

    try:
        await memory_server.runtime.shutdown_event_handler()
        assert hung_task.cancelled()
        assert len(memory_server.runtime._pending_reload_reconcile_tasks) == 0
    finally:
        if not hung_task.done():
            hung_task.cancel()
        memory_server.runtime._pending_reload_reconcile_tasks.discard(hung_task)
