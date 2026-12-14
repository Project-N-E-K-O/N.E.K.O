# -*- coding: utf-8 -*-
"""Unit tests for background summary failure alerts and read-only summary health."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from utils import memory_summary_alerts as alerts
from utils.llm_client import AIMessage, HumanMessage, SystemMessage, messages_to_dict


ROOT = Path(__file__).resolve().parents[2]
LOCALES_DIR = ROOT / "static" / "locales"
LOCALE_FILES = ("en.json", "zh-CN.json", "zh-TW.json", "ja.json", "ko.json", "ru.json", "es.json", "pt.json")


class _StatusError(Exception):
    def __init__(self, message: str, *, status_code: int | None = None, body: object = None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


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
    from memory.recent import CompressedRecentHistoryManager

    recent_path = str(tmp_path / "recent.json")
    mgr = object.__new__(CompressedRecentHistoryManager)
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
            alerts.REASON_MODEL_OR_ENDPOINT,
        ),
        (RuntimeError("URL has no host"), alerts.REASON_MODEL_OR_ENDPOINT),
        (alerts.SummaryConfigError("missing memory model name"), alerts.REASON_MODEL_OR_ENDPOINT),
        (_StatusError("Rate limit reached", status_code=429), alerts.REASON_RATE_LIMIT_OR_NETWORK),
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

    # Verify app-websocket.js gives summary alert codes 8000ms important toast handling
    # without putting them into criticalErrorCodes (which hides voice preparing spinner).
    ws_source = (ROOT / "static" / "app" / "app-websocket.js").read_text(encoding="utf-8")
    for code in alert_codes:
        assert f"'{code}'" in ws_source
    crit_line = next(line for line in ws_source.splitlines() if "var criticalErrorCodes =" in line)
    for code in alert_codes:
        assert code not in crit_line
