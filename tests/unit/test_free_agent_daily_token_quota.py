# -*- coding: utf-8 -*-
"""Comprehensive tests for free Agent API daily token quota limits.

Covers:
1. Core quota limits (500 requests, 2M non-cached input tokens, 1M output tokens).
2. Cache-read exclusion across OpenAI Chat Completions, OpenAI Responses, StepFun,
   DeepSeek, Anthropic native (with and without cache creation / OpenAI aliases),
   and NekoPower UsageEvent payloads, with zero local tokenization.
3. Cross-day rollover and backward compatibility with legacy ``agent_quota.json``
   files containing only ``date`` + ``count`` or ``date`` + ``used``.
4. BYOK isolation and non-agent ``free-access`` isolation (main dialogue / memory /
   recognition must never consume Agent free quota).
5. Async non-blocking wrappers and concurrent accumulation safety.
6. Backward-compatible 2-arg and 3-arg quota-exceeded notifiers, edge-triggered
   post-call notifications without burst spam, and unified ``character_runtime``
   WebSocket payloads.
7. All 8 locale files and ``translateStatusMessage`` rendering in Node for
   requests / input_tokens / output_tokens / legacy payloads.
8. NekoPower built-in runtime (turn #1 prepaid, multi-turn mid-run stop before
   next upstream call, summary/ephemeral/idle compaction, BYOK skip), dsh
   forwarder + driver usage flow, and ``app/agent_server/nekopower_mount``.
"""

from __future__ import annotations

import ast
import asyncio
import json
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2 as httpx
import pytest

from nekopower.dsh.forward import ModelForwarder
from nekopower.runtime.model import usage_from_metadata
from nekopower.runtime.protocol import ModelConfig
# Autouse, but its conftest only reaches tests/unit/nekopower: a first round that takes over a
# second on a loaded runner would answer "received", with no commission id, to the dispatches here.
from tests.unit.nekopower.conftest import _generous_dispatch_first_round  # noqa: F401
from utils.config_manager import ConfigManager, extract_billable_tokens

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCALES_DIR = REPO_ROOT / "static" / "locales"
ALL_LOCALES = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


@pytest.fixture(autouse=True)
def _isolate_quota_state():
    """Isolate class-level quota notifier and throttle state between tests."""
    saved_notifier = ConfigManager._quota_exceeded_notifier
    saved_last = ConfigManager._quota_notify_last_monotonic
    ConfigManager._quota_exceeded_notifier = None
    ConfigManager._quota_notify_last_monotonic = 0.0
    try:
        yield
    finally:
        ConfigManager._quota_exceeded_notifier = saved_notifier
        ConfigManager._quota_notify_last_monotonic = saved_last


def _make_cm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, agent_model: str = "free-agent-model") -> ConfigManager:
    cm = ConfigManager.__new__(ConfigManager)
    cm.config_dir = tmp_path
    cm.project_config_dir = tmp_path
    cm.app_name = "N.E.K.O"
    cm._verbose = False
    monkeypatch.setattr(cm, "get_model_api_config", lambda model_type: {"model": agent_model})
    monkeypatch.setattr(cm, "ensure_config_directory", lambda: None)
    return cm


# ---------------------------------------------------------------------------
# 1. Defaults & zero local tokenization
# ---------------------------------------------------------------------------


def test_default_free_agent_daily_limits_match_spec():
    assert ConfigManager._free_agent_daily_limit == 500
    assert ConfigManager._free_agent_daily_input_token_limit == 2_000_000
    assert ConfigManager._free_agent_daily_output_token_limit == 1_000_000


def test_quota_module_never_imports_or_calls_local_tokenizers():
    quota_path = REPO_ROOT / "utils" / "config_manager" / "quota.py"
    tree = ast.parse(quota_path.read_bytes(), filename=str(quota_path))
    forbidden_names = {"tiktoken", "count_tokens", "truncate_to_tokens", "tokenize"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not any(bad in alias.name for bad in forbidden_names)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not any(bad in mod for bad in forbidden_names)
            for alias in node.names:
                assert alias.name not in forbidden_names
        elif isinstance(node, ast.Name):
            assert node.id not in forbidden_names


# ---------------------------------------------------------------------------
# 2. Cache-read exclusion across all provider usage schemas
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        # OpenAI Chat Completions: prompt_tokens includes cached_tokens -> subtract.
        (
            {
                "prompt_tokens": 1000,
                "completion_tokens": 120,
                "total_tokens": 1120,
                "prompt_tokens_details": {"cached_tokens": 800},
            },
            (200, 120),
        ),
        # OpenAI Responses API: input_tokens includes input_tokens_details.cached_tokens -> subtract.
        (
            {
                "input_tokens": 1000,
                "output_tokens": 90,
                "input_tokens_details": {"cached_tokens": 750},
            },
            (250, 90),
        ),
        # OpenAI Responses SDK / SimpleNamespace with nested non-dict input_tokens_details.
        (
            SimpleNamespace(
                input_tokens=1000,
                output_tokens=200,
                input_tokens_details=SimpleNamespace(cached_tokens=800),
            ),
            (200, 200),
        ),
        # OpenAI Responses dict carrying None-valued optional Anthropic cache keys.
        (
            {
                "input_tokens": 1000,
                "output_tokens": 200,
                "input_tokens_details": {"cached_tokens": 800},
                "cache_read_input_tokens": None,
                "cache_creation_input_tokens": None,
                "cache_creation": None,
            },
            (200, 200),
        ),
        # ChatGPT Responses wrapper (carries both input_tokens and prompt_tokens + details).
        (
            {
                "input_tokens": 1200,
                "output_tokens": 80,
                "input_tokens_details": {"cached_tokens": 1000},
                "prompt_tokens": 1200,
                "completion_tokens": 80,
                "prompt_tokens_details": {"cached_tokens": 1000},
            },
            (200, 80),
        ),
        # StepFun top-level cached_tokens.
        (
            {
                "prompt_tokens": 1500,
                "cached_tokens": 1200,
                "completion_tokens": 60,
            },
            (300, 60),
        ),
        # DeepSeek top-level prompt_cache_hit_tokens.
        (
            {
                "prompt_tokens": 2000,
                "prompt_cache_hit_tokens": 1700,
                "completion_tokens": 50,
            },
            (300, 50),
        ),
        # Anthropic native without cache write: input_tokens ALREADY excludes cache_read_input_tokens!
        # Must NOT subtract cache_read_input_tokens (which would wrongly clamp to 0).
        (
            {
                "input_tokens": 200,
                "cache_read_input_tokens": 800,
                "output_tokens": 55,
            },
            (200, 55),
        ),
        # Anthropic native with cache write: fresh + cache_write billed, cache_read excluded.
        (
            {
                "input_tokens": 200,
                "cache_read_input_tokens": 9000,
                "cache_creation_input_tokens": 500,
                "output_tokens": 75,
            },
            (700, 75),
        ),
        # Anthropic with cache_creation sub-breakdown when cache_creation_input_tokens omitted.
        (
            {
                "input_tokens": 100,
                "cache_read_input_tokens": 5000,
                "cache_creation": {"ephemeral_5m_input_tokens": 300, "ephemeral_1h_input_tokens": 200},
                "output_tokens": 40,
            },
            (600, 40),
        ),
        # Anthropic enriched with OpenAI aliases (_anthropic_usage_with_openai_aliases).
        (
            {
                "input_tokens": 200,
                "cache_read_input_tokens": 800,
                "cache_creation_input_tokens": 500,
                "output_tokens": 45,
                "prompt_tokens": 1500,
                "completion_tokens": 45,
                "total_tokens": 1545,
            },
            (700, 45),
        ),
        # Plugin gateway normalized Anthropic usage (prompt_tokens = input + cache_read + cache_write).
        (
            {
                "prompt_tokens": 1500,
                "completion_tokens": 45,
                "total_tokens": 1545,
                "prompt_tokens_details": {"cached_tokens": 800},
            },
            (700, 45),
        ),
        # NekoPower UsageEvent dict shape.
        (
            {"input": 300, "output": 70, "cache_read": 50_000, "cache_write": 150},
            (450, 70),
        ),
        # Clamping / invalid / boolean fields are rejected safely.
        (
            {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 500}, "completion_tokens": -5},
            (0, 0),
        ),
        (
            {"prompt_tokens": True, "completion_tokens": False},
            (0, 0),
        ),
        (None, (0, 0)),
        ({}, (0, 0)),
    ],
)
def test_extract_billable_tokens_handles_all_provider_shapes(usage, expected):
    assert extract_billable_tokens(usage) == expected


def test_usage_from_metadata_handles_stepfun_and_openai_responses_cached_tokens():
    stepfun = usage_from_metadata(
        {"prompt_tokens": 1000, "cached_tokens": 800, "completion_tokens": 50}
    )
    assert (stepfun.input, stepfun.cache_read, stepfun.output) == (200, 800, 50)

    deepseek = usage_from_metadata(
        {"prompt_tokens": 1000, "prompt_cache_hit_tokens": 700, "completion_tokens": 40}
    )
    assert (deepseek.input, deepseek.cache_read, deepseek.output) == (300, 700, 40)

    responses = usage_from_metadata(
        {"input_tokens": 1000, "input_tokens_details": {"cached_tokens": 850}, "output_tokens": 30}
    )
    assert (responses.input, responses.cache_read, responses.output) == (150, 850, 30)

    responses_with_none_anthropic_keys = usage_from_metadata(
        {
            "input_tokens": 1000,
            "input_tokens_details": {"cached_tokens": 800},
            "cache_read_input_tokens": None,
            "cache_creation_input_tokens": None,
            "output_tokens": 200,
        }
    )
    assert (
        responses_with_none_anthropic_keys.input,
        responses_with_none_anthropic_keys.cache_read,
        responses_with_none_anthropic_keys.output,
    ) == (200, 800, 200)

    responses_nested_obj = usage_from_metadata(
        {
            "input_tokens": 1000,
            "input_tokens_details": SimpleNamespace(cached_tokens=800),
            "output_tokens": 200,
        }
    )
    assert (responses_nested_obj.input, responses_nested_obj.cache_read, responses_nested_obj.output) == (
        200,
        800,
        200,
    )


def test_unlimited_cache_reads_never_exhaust_input_token_quota(tmp_path, monkeypatch):
    cm = _make_cm(tmp_path, monkeypatch)
    # 50M cached read tokens + only 1,000 non-cached input tokens must stay far below 2M cap.
    info = cm.record_free_daily_tokens(
        usage={
            "prompt_tokens": 50_001_000,
            "prompt_tokens_details": {"cached_tokens": 50_000_000},
            "completion_tokens": 500,
        },
        source="cache_test",
    )
    assert info["input_tokens"] == 1_000
    assert info["output_tokens"] == 500
    assert info["exceeded"] is False

    # Same for Anthropic with huge cache_read_input_tokens.
    info2 = cm.record_free_daily_tokens(
        usage={
            "input_tokens": 500,
            "cache_read_input_tokens": 80_000_000,
            "output_tokens": 200,
        },
        source="cache_test_anthropic",
    )
    assert info2["input_tokens"] == 1_500
    assert info2["output_tokens"] == 700
    assert info2["exceeded"] is False

    ok, req_info = cm.consume_free_daily_quota(source="cache_test")
    assert ok is True
    assert req_info["exceeded"] is False


# ---------------------------------------------------------------------------
# 3. Exhaustion gating, notifications, legacy JSON, cross-day reset
# ---------------------------------------------------------------------------


def test_input_and_output_token_limits_block_subsequent_calls_without_consuming_request(tmp_path, monkeypatch):
    events: list[tuple[int, int, str]] = []
    ConfigManager.register_quota_exceeded_notifier(
        lambda used, limit, reason="requests": events.append((used, limit, reason))
    )
    cm = _make_cm(tmp_path, monkeypatch)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_limit", 500)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_input_token_limit", 10_000)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_output_token_limit", 5_000)

    # First call consumes 1 request and crosses 10k non-cached input tokens.
    ok, _ = cm.consume_free_daily_quota(source="t1")
    assert ok is True
    rec = cm.record_free_daily_tokens(input_tokens=10_500, output_tokens=100, source="t1")
    assert rec["exceeded"] is True
    assert rec["exceeded_reason"] == "input_tokens"
    assert events == [(10_500, 10_000, "input_tokens")]

    # Second recording while already over limit must NOT spam another notification.
    ConfigManager._quota_notify_last_monotonic = 0.0
    cm.record_free_daily_tokens(input_tokens=500, output_tokens=50, source="t1_late")
    assert len(events) == 1

    # Next pre-call reservation is rejected due to input_tokens and does NOT increment used request count!
    ok2, info2 = cm.consume_free_daily_quota(source="t2")
    assert ok2 is False
    assert info2["used"] == 1
    assert info2["exceeded"] is True
    assert info2["exceeded_reason"] == "input_tokens"
    assert info2["exceeded_used"] == 11_000
    assert info2["exceeded_limit"] == 10_000
    assert events[-1] == (11_000, 10_000, "input_tokens")


def test_output_token_limit_blocks_and_notifies_with_output_reason(tmp_path, monkeypatch):
    events: list[tuple[int, int, str]] = []
    ConfigManager.register_quota_exceeded_notifier(
        lambda used, limit, reason="requests": events.append((used, limit, reason))
    )
    cm = _make_cm(tmp_path, monkeypatch)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_limit", 500)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_input_token_limit", 2_000_000)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_output_token_limit", 4_000)

    ok, _ = cm.consume_free_daily_quota(source="out1")
    assert ok is True
    rec = cm.record_free_daily_tokens(input_tokens=200, output_tokens=4_100, source="out1")
    assert rec["exceeded"] is True
    assert rec["exceeded_reason"] == "output_tokens"
    assert events == [(4_100, 4_000, "output_tokens")]

    ConfigManager._quota_notify_last_monotonic = 0.0
    ok2, info2 = cm.consume_free_daily_quota(source="out2")
    assert ok2 is False
    assert info2["used"] == 1
    assert info2["exceeded_reason"] == "output_tokens"
    assert info2["exceeded_used"] == 4_100
    assert info2["exceeded_limit"] == 4_000
    assert events[-1] == (4_100, 4_000, "output_tokens")


def test_legacy_two_arg_notifier_stays_compatible_on_token_exhaustion(tmp_path, monkeypatch):
    legacy_calls: list[tuple[int, int]] = []
    ConfigManager.register_quota_exceeded_notifier(lambda used, limit: legacy_calls.append((used, limit)))
    cm = _make_cm(tmp_path, monkeypatch)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_input_token_limit", 1_000)

    cm.record_free_daily_tokens(input_tokens=1_200, output_tokens=10, source="legacy_cb")
    assert legacy_calls == [(1_200, 1_000)]


def test_legacy_agent_quota_json_with_date_and_count_is_readable(tmp_path, monkeypatch):
    import utils.config_manager.quota as quota_mod

    fixed_today = date(2026, 11, 30)

    class _FixedDate(date):
        @classmethod
        def today(cls):
            return fixed_today

    monkeypatch.setattr(quota_mod, "date", _FixedDate)
    cm = _make_cm(tmp_path, monkeypatch)
    today = fixed_today.isoformat()
    (tmp_path / "agent_quota.json").write_text(
        json.dumps({"date": today, "count": 499}),
        encoding="utf-8",
    )

    status = cm.get_agent_quota_status()
    assert status["used"] == 499
    assert status["input_tokens"] == 0
    assert status["output_tokens"] == 0
    assert status["exceeded"] is False

    ok, info = cm.consume_agent_daily_quota(source="legacy_count")
    assert ok is True
    assert info["used"] == 500
    ok2, info2 = cm.consume_agent_daily_quota(source="legacy_count")
    assert ok2 is False
    assert info2["exceeded_reason"] == "requests"


def test_cross_day_rollover_resets_requests_and_tokens(tmp_path, monkeypatch):
    cm = _make_cm(tmp_path, monkeypatch)
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    (tmp_path / "agent_quota.json").write_text(
        json.dumps(
            {
                "date": yesterday,
                "used": 500,
                "input_tokens": 3_000_000,
                "output_tokens": 1_500_000,
            }
        ),
        encoding="utf-8",
    )

    status = cm.get_agent_quota_status()
    assert (status["used"], status["input_tokens"], status["output_tokens"]) == (0, 0, 0)
    assert status["exceeded"] is False

    ok, info = cm.consume_agent_daily_quota(source="new_day")
    assert ok is True
    assert info["used"] == 1
    assert info["input_tokens"] == 0
    assert info["output_tokens"] == 0


# ---------------------------------------------------------------------------
# 4. BYOK isolation & non-agent free-access isolation
# ---------------------------------------------------------------------------


def test_byok_is_never_metered_or_limited_for_tokens(tmp_path, monkeypatch):
    calls: list[Any] = []
    ConfigManager.register_quota_exceeded_notifier(lambda *args, **kwargs: calls.append((args, kwargs)))
    cm = _make_cm(tmp_path, monkeypatch, agent_model="claude-sonnet-5-5")
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_limit", 0)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_input_token_limit", 0)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_output_token_limit", 0)

    ok, info = cm.consume_agent_daily_quota(source="byok")
    assert ok is True
    assert info["limited"] is False

    rec = cm.record_agent_daily_tokens(input_tokens=5_000_000, output_tokens=2_000_000, source="byok")
    assert rec["limited"] is False
    assert rec["exceeded"] is False
    assert not (tmp_path / "agent_quota.json").exists()
    assert calls == []


@pytest.mark.asyncio
async def test_non_agent_free_access_llm_call_never_touches_agent_quota(tmp_path, monkeypatch):
    """Main dialogue / memory / recognition calls with free-access must NOT meter agent quota."""
    from utils.llm_client.openai_client import ChatOpenAI

    cm = _make_cm(tmp_path, monkeypatch, agent_model="free-agent-model")
    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda *a, **kw: cm)

    class _FakeUsage:
        def model_dump(self):
            return {"prompt_tokens": 500_000, "completion_tokens": 200_000, "total_tokens": 700_000}

    class _FakeResp:
        choices = [SimpleNamespace(message=SimpleNamespace(content="hi"), finish_reason="stop")]
        usage = _FakeUsage()

    class _FakeCompletions:
        async def create(self, **_kwargs):
            return _FakeResp()

    client = ChatOpenAI.__new__(ChatOpenAI)
    client.model = "free-model"
    client.base_url = "https://free.example/v1"
    client.api_key = "free-access"
    client._closed = False
    client._aclient = SimpleNamespace(
        api_key="free-access",
        chat=SimpleNamespace(completions=_FakeCompletions()),
    )
    client._params = lambda messages, **overrides: {"model": "free-model", "messages": messages}

    resp = await client.ainvoke([{"role": "user", "content": "hello"}])
    assert resp.content == "hi"
    assert not (tmp_path / "agent_quota.json").exists()
    status = cm.get_agent_quota_status()
    assert (status["used"], status["input_tokens"], status["output_tokens"]) == (0, 0, 0)


# ---------------------------------------------------------------------------
# 5. Concurrency & async off-loop execution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_async_token_recording_offloads_via_to_thread_and_accumulates_concurrently(tmp_path, monkeypatch):
    cm = _make_cm(tmp_path, monkeypatch)
    to_thread_calls: list[str] = []
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(fn, *args, **kwargs):
        to_thread_calls.append(getattr(fn, "__name__", str(fn)))
        return await real_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr("utils.config_manager.quota.asyncio.to_thread", spy_to_thread)

    await asyncio.gather(
        *[
            cm.arecord_free_daily_tokens(input_tokens=1_000, output_tokens=250, source=f"c{i}")
            for i in range(20)
        ]
    )
    status = await cm.aget_agent_quota_status()
    assert status["input_tokens"] == 20_000
    assert status["output_tokens"] == 5_000
    assert "record_free_daily_tokens" in to_thread_calls
    assert "get_agent_quota_status" in to_thread_calls


# ---------------------------------------------------------------------------
# 6. Unified character_runtime notification & 8-language frontend i18n
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_character_runtime_broadcasts_unified_payload_for_all_quota_exhaustion_reasons(monkeypatch):
    from app.main_server import character_runtime as cr

    sent: list[dict[str, Any]] = []

    async def fake_broadcast(payload: dict[str, Any]):
        sent.append(payload)

    monkeypatch.setattr(cr, "_broadcast_to_all_connected", fake_broadcast)
    monkeypatch.setattr(cr, "_get_session_manager", lambda _name: None)

    await cr._handle_agent_event(
        {"event_type": "agent_quota_exceeded", "used": 2_050_000, "limit": 2_000_000, "reason": "input_tokens"}
    )
    await cr._handle_agent_event(
        {"event_type": "agent_quota_exceeded", "used": 1_010_000, "limit": 1_000_000, "reason": "output_tokens"}
    )
    await cr._handle_agent_event(
        {"event_type": "agent_quota_exceeded", "used": 500, "limit": 500, "reason": "requests"}
    )
    await cr._handle_agent_event({"event_type": "agent_quota_exceeded", "used": 500, "limit": 500})

    assert len(sent) == 4
    payloads = [json.loads(item["message"]) for item in sent]
    for payload in payloads:
        assert payload == {"code": "AGENT_QUOTA_EXCEEDED"}
        assert "details" not in payload
        assert "reason" not in payload


def test_all_eight_locales_have_unified_quota_copy_and_translate_status_message():
    expected_copy = {
        "zh-CN": "喵能力模型今日免费额度已用完，请明日再试。",
        "zh-TW": "喵能力模型今日免費額度已用完，請明日再試。",
        "en": "Today's free NekoPower model quota has been used up. Please try again tomorrow.",
        "ja": "にゃんパワーモデルの本日の無料枠を使い切りました。明日お試しください。",
        "ko": "오늘의 냥파워 모델 무료 한도를 모두 사용했습니다. 내일 다시 시도해 주세요.",
        "ru": "Сегодняшний бесплатный лимит модели NekoPower исчерпан. Попробуйте завтра.",
        "es": "Se ha agotado la cuota gratuita de hoy del modelo NekoPower. Inténtelo de nuevo mañana.",
        "pt": "A cota gratuita de hoje do modelo NekoPower foi esgotada. Por favor, tente novamente amanhã.",
    }
    line_counts = set()
    for lang in ALL_LOCALES:
        path = LOCALES_DIR / f"{lang}.json"
        raw_bytes = path.read_bytes()
        assert b"\r\n" not in raw_bytes, f"{lang}.json must use LF line endings"
        raw = raw_bytes.decode("utf-8")
        line_counts.add(len(raw.splitlines()))
        data = json.loads(raw)
        errors = data["errors"]
        assert "AGENT_QUOTA_EXCEEDED_INPUT_TOKENS" not in errors
        assert "AGENT_QUOTA_EXCEEDED_OUTPUT_TOKENS" not in errors
        val = errors["AGENT_QUOTA_EXCEEDED"]
        assert val == expected_copy[lang]
        assert "{{used}}" not in val and "{{limit}}" not in val
    assert len(line_counts) == 1, f"Locale line counts diverged: {line_counts}"

    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required to validate static/i18n-i18next.js")
    from tests.node_harness import run_node_script

    locales_dir_js = json.dumps(str(LOCALES_DIR))
    bootstrap_path_js = json.dumps(str(REPO_ROOT / "static" / "i18n-i18next.js"))
    script = (
        f"const localesDir = {locales_dir_js};\n"
        f"const bootstrapPath = {bootstrap_path_js};\n"
        + r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(bootstrapPath, 'utf8');
const start = source.indexOf('function looksLikeApiKeyRejected(');
const end = source.lastIndexOf('})();');
if (start === -1 || end <= start) {
  throw new Error('Could not locate translateStatusMessage in static/i18n-i18next.js');
}
const snippet = source.slice(start, end) + '\n;translateStatusMessage;';

function runWith(dict) {
  const ctx = {
    i18next: {
      exists(key) {
        return key.split('.').reduce((acc, k) => (acc && acc[k] !== undefined ? acc[k] : undefined), dict) !== undefined;
      },
      t(key, opts) {
        let val = key.split('.').reduce((acc, k) => (acc && acc[k] !== undefined ? acc[k] : undefined), dict);
        if (typeof val !== 'string') return key;
        for (const [k, v] of Object.entries(opts || {})) {
          val = val.replace(new RegExp('\\{\\{' + k + '\\}\\}', 'g'), String(v));
        }
        return val;
      },
    },
  };
  return vm.runInNewContext(snippet, ctx);
}

const allLangs = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt'];
const perLocale = {};
for (const lang of allLangs) {
  const dict = JSON.parse(fs.readFileSync(localesDir + '/' + lang + '.json', 'utf8'));
  const t = runWith(dict);
  perLocale[lang] = {
    bare: t(JSON.stringify({ code: 'AGENT_QUOTA_EXCEEDED' })),
    req: t(JSON.stringify({ code: 'AGENT_QUOTA_EXCEEDED', details: { used: 500, limit: 500, reason: 'requests' } })),
    in_tok: t(JSON.stringify({ code: 'AGENT_QUOTA_EXCEEDED', details: { used: 2000500, limit: 2000000, reason: 'input_tokens' } })),
    out_tok: t(JSON.stringify({ code: 'AGENT_QUOTA_EXCEEDED', details: { used: 1000250, limit: 1000000, reason: 'output_tokens' } })),
  };
}
process.stdout.write(JSON.stringify({ perLocale }));
"""
    )
    proc = run_node_script(
        node,
        script,
        rerun_safe=True,
        capture_output=True,
        check=True,
    )
    rendered = json.loads(proc.stdout)
    for lang in ALL_LOCALES:
        entry = rendered["perLocale"][lang]
        for variant in ("bare", "req", "in_tok", "out_tok"):
            assert entry[variant] == expected_copy[lang]
            assert "500" not in entry[variant]
            assert "2,000" not in entry[variant]
            assert "1,000" not in entry[variant]
            assert "{{" not in entry[variant]


# ---------------------------------------------------------------------------
# 7. NekoPower built-in runtime, dsh forwarder, and agent_server mount wiring
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_nekopower_mount_token_meter_wires_to_config_manager(tmp_path, monkeypatch):
    from app.agent_server import nekopower_mount

    cm = _make_cm(tmp_path, monkeypatch)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_input_token_limit", 1_000)
    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda *a, **kw: cm)

    assert await nekopower_mount._record_task_agent_tokens("c1", 600, 100) is True
    assert await nekopower_mount._record_task_agent_tokens("c1", 500, 50) is False
    status = cm.get_agent_quota_status()
    assert status["input_tokens"] == 1_100
    assert status["output_tokens"] == 150
    assert status["exceeded_reason"] == "input_tokens"


@pytest.mark.asyncio
async def test_nekopower_builtin_free_session_meters_tokens_and_stops_next_turn_before_upstream(tmp_path, monkeypatch):
    from tests.unit.nekopower.fakes import ScriptedLLM, call, finish as stop, usage
    from tests.unit.nekopower.host_fakes import (
        FakeDecisionLLM,
        fake_model,
        make_host,
        scripted_runtime,
        wait_status,
    )
    from utils.llm_client.messages import LLMStreamChunk

    cm = _make_cm(tmp_path / "cfg", monkeypatch)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_limit", 500)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_input_token_limit", 1_000)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_output_token_limit", 1_000)

    async def req_meter(_cid: str) -> bool:
        allowed, _ = await cm.aconsume_free_daily_quota(source="nekopower.task_agent", units=1)
        return allowed

    async def tok_meter(_cid: str, in_tok: int, out_tok: int) -> bool:
        info = await cm.arecord_free_daily_tokens(
            input_tokens=in_tok, output_tokens=out_tok, source="nekopower.task_agent"
        )
        return not bool(info.get("exceeded"))

    # Turn 1 reports 1,200 non-cached input tokens (1,200 fresh + 5,000 cached read = 6,200 prompt)
    # and requests a tool call. Turn 2 must be stopped in _cb_budget BEFORE hitting upstream!
    turn1 = [
        call("todo_write", {"todos": []}),
        LLMStreamChunk(
            content="",
            usage_metadata={
                "prompt_tokens": 6_200,
                "prompt_tokens_details": {"cached_tokens": 5_000},
                "completion_tokens": 100,
                "total_tokens": 6_300,
            },
        ),
        stop("tool_calls"),
    ]
    turn2 = [
        call("report", {"status": "ready", "summary": "should never run"}),
        usage(prompt=200, completion=20),
        stop("tool_calls"),
    ]
    llm = ScriptedLLM([turn1, turn2])
    host = make_host(
        tmp_path / "host",
        None,
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
        runtime_factory=scripted_runtime(lambda _spec: llm),
        task_agent_meter=req_meter,
        task_agent_token_meter=tok_meter,
    )
    try:
        receipt = await host.dispatch("run step 1 then step 2", lanlan_name="Lan", lang="en")
        failed = await wait_status(host, receipt.commission_id, "failed")
        assert "quota" in (failed.status_reason or "").lower()
        assert len(llm.requests) == 1
        status = cm.get_agent_quota_status()
        assert status["used"] == 1
        assert status["input_tokens"] == 1_200
        assert status["output_tokens"] == 100
        assert status["exceeded_reason"] == "input_tokens"
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_nekopower_byok_session_never_meters_requests_or_tokens(tmp_path, monkeypatch):
    from tests.unit.nekopower.fakes import ScriptedLLM, call, finish as stop, usage
    from tests.unit.nekopower.host_fakes import (
        FakeDecisionLLM,
        make_host,
        scripted_runtime,
        wait_status,
    )

    req_calls: list[str] = []
    tok_calls: list[tuple[str, int, int]] = []

    async def req_meter(cid: str) -> bool:
        req_calls.append(cid)
        return True

    async def tok_meter(cid: str, in_tok: int, out_tok: int) -> bool:
        tok_calls.append((cid, in_tok, out_tok))
        return True

    async def byok_model() -> dict[str, Any]:
        return {"model": "user-paid-model", "base_url": "https://paid.test/v1", "api_key": "sk-user-owned"}

    llm = ScriptedLLM(
        [
            [
                call("report", {"status": "ready", "summary": "all done"}),
                usage(prompt=90_000, completion=4_000),
                stop("tool_calls"),
            ]
        ]
    )
    host = make_host(
        tmp_path / "host",
        None,
        task_agent_model=byok_model,
        decision_llm=FakeDecisionLLM(),
        runtime_factory=scripted_runtime(lambda _spec: llm),
        task_agent_meter=req_meter,
        task_agent_token_meter=tok_meter,
    )
    try:
        receipt = await host.dispatch("do a paid task", lanlan_name="Lan", lang="en")
        done = await wait_status(host, receipt.commission_id, "done")
        assert done.status == "done"
        assert req_calls == []
        assert tok_calls == []
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_dsh_forwarder_usage_flows_through_usage_from_metadata_to_token_quota(tmp_path, monkeypatch):
    """Verify dsh forwarder streaming SSE usage (including StepFun top-level cached_tokens)
    excludes cache hits and accurately feeds ConfigManager token quota."""
    cm = _make_cm(tmp_path, monkeypatch)
    captured: list[tuple[str, dict[str, Any]]] = []

    def on_usage(session_id: str, raw_usage: dict[str, Any], _took: Any) -> None:
        captured.append((session_id, raw_usage))

    sse_body = (
        b'data: {"id":"1","choices":[{"index":0,"delta":{"content":"hi"}}]}\n\n'
        b'data: {"id":"1","choices":[],"usage":{"prompt_tokens":10000,"cached_tokens":7500,"completion_tokens":400}}\n\n'
        b"data: [DONE]\n\n"
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sse_body, headers={"content-type": "text/event-stream"})

    forwarder = ModelForwarder(
        on_usage,
        report_tool="report",
        transport=httpx.MockTransport(handler),
    )
    forwarder.bind(
        "proc1",
        "slot0",
        "sess1",
        ModelConfig(model="free-agent-model", base_url="https://free.test/v1", api_key="free-access"),
    )

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(10)
        return {"type": "http.disconnect"}

    async def send(_msg: dict[str, Any]) -> None:
        return None

    req_body = json.dumps({"model": "slot0", "stream": True, "messages": [{"role": "user", "content": "hi"}]}).encode()
    try:
        await forwarder.serve("proc1", req_body, receive, send)
    finally:
        await forwarder.aclose()

    assert len(captured) == 1
    assert captured[0][0] == "sess1"
    parsed = usage_from_metadata(captured[0][1])
    assert (parsed.input, parsed.cache_read, parsed.output) == (2_500, 7_500, 400)

    info = await cm.arecord_free_daily_tokens(
        input_tokens=parsed.input + parsed.cache_write,
        output_tokens=parsed.output,
        source="nekopower.dsh",
    )
    assert info["input_tokens"] == 2_500
    assert info["output_tokens"] == 400


# ---------------------------------------------------------------------------
# 8. Regression tests for Codex & CodeRabbit review findings
# ---------------------------------------------------------------------------


def test_usage_from_metadata_checks_both_details_dicts_and_top_level_cache_read_input_tokens():
    # prompt_tokens_details lacks cached_tokens, while input_tokens_details carries it.
    mixed = usage_from_metadata(
        {
            "prompt_tokens": 1_500,
            "prompt_tokens_details": {"audio_tokens": 0},
            "input_tokens_details": {"cached_tokens": 1_000},
            "completion_tokens": 75,
        }
    )
    assert (mixed.input, mixed.cache_read, mixed.output) == (500, 1_000, 75)
    assert extract_billable_tokens(
        {
            "prompt_tokens": 1_500,
            "prompt_tokens_details": {"audio_tokens": 0},
            "input_tokens_details": {"cached_tokens": 1_000},
            "completion_tokens": 75,
        }
    ) == (500, 75)

    # prompt_tokens + top-level cache_read_input_tokens (without input_tokens) subtracts cache reads.
    top_cache_read = usage_from_metadata(
        {
            "prompt_tokens": 1_000,
            "cache_read_input_tokens": 700,
            "completion_tokens": 50,
        }
    )
    assert (top_cache_read.input, top_cache_read.cache_read, top_cache_read.output) == (300, 700, 50)
    assert extract_billable_tokens(
        {
            "prompt_tokens": 1_000,
            "cache_read_input_tokens": 700,
            "completion_tokens": 50,
        }
    ) == (300, 50)


def test_invoke_quota_notifier_preserves_optional_third_arg_and_never_retries_body_errors():
    import utils.config_manager.quota as quota_mod

    sentinel = object()
    opt_calls: list[tuple[int, int, Any]] = []

    def legacy_with_opt_third(used, limit, schedule=sentinel):
        opt_calls.append((used, limit, schedule))

    quota_mod._invoke_quota_notifier(legacy_with_opt_third, 2_000_500, 2_000_000, "input_tokens")
    assert opt_calls == [(2_000_500, 2_000_000, sentinel)]

    req_pos_calls: list[tuple[int, int, str]] = []

    def three_required_pos(used, limit, kind):
        req_pos_calls.append((used, limit, kind))

    quota_mod._invoke_quota_notifier(three_required_pos, 1_000_500, 1_000_000, "output_tokens")
    assert req_pos_calls == [(1_000_500, 1_000_000, "output_tokens")]

    kw_calls: list[tuple[int, int, str]] = []

    def kw_reason(used, limit, *, reason="requests"):
        kw_calls.append((used, limit, reason))

    quota_mod._invoke_quota_notifier(kw_reason, 500, 500, "requests")
    assert kw_calls == [(500, 500, "requests")]

    var_pos_calls: list[tuple[int, int, tuple[Any, ...]]] = []

    def var_pos_reason(used, limit, *reason):
        var_pos_calls.append((used, limit, reason))

    quota_mod._invoke_quota_notifier(var_pos_reason, 2_000_100, 2_000_000, "input_tokens")
    assert var_pos_calls == [(2_000_100, 2_000_000, ())]

    pos_only_calls: list[tuple[int, int, str]] = []

    def pos_only_reason(used, limit, reason="requests", /):
        pos_only_calls.append((used, limit, reason))

    quota_mod._invoke_quota_notifier(pos_only_reason, 1_000_100, 1_000_000, "output_tokens")
    assert pos_only_calls == [(1_000_100, 1_000_000, "output_tokens")]

    var_kw_calls: list[tuple[int, int, dict[str, Any]]] = []

    def var_kw_reason(used, limit, **reason):
        var_kw_calls.append((used, limit, reason))

    quota_mod._invoke_quota_notifier(var_kw_reason, 500, 500, "requests")
    assert var_kw_calls == [(500, 500, {"reason": "requests"})]

    # A TypeError / ValueError raised inside the notifier body must NOT trigger a 2-arg retry.
    attempts = 0

    def failing_notifier(used, limit, reason="requests"):
        nonlocal attempts
        attempts += 1
        raise TypeError("internal notifier bug")

    with pytest.raises(TypeError, match="internal notifier bug"):
        quota_mod._invoke_quota_notifier(failing_notifier, 500, 500, "requests")
    assert attempts == 1


def test_record_daily_tokens_write_failure_does_not_notify_or_report_uncommitted_counts(tmp_path, monkeypatch):
    import utils.config_manager.quota as quota_mod

    notified: list[tuple[int, int, str]] = []
    ConfigManager.register_quota_exceeded_notifier(
        lambda used, limit, reason="requests": notified.append((used, limit, reason))
    )
    cm = _make_cm(tmp_path, monkeypatch)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_input_token_limit", 1_000)

    cm.record_free_daily_tokens(input_tokens=600, output_tokens=50, source="seed")
    assert notified == []

    def fail_write(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(quota_mod, "atomic_write_json", fail_write)
    info = cm.record_free_daily_tokens(input_tokens=800, output_tokens=100, source="failed_write")
    assert info["input_tokens"] == 600
    assert info["output_tokens"] == 50
    assert info["exceeded"] is False
    assert notified == []


def test_quota_reads_date_inside_lock_so_midnight_rollover_never_overwrites_new_day(tmp_path, monkeypatch):
    import utils.config_manager.quota as quota_mod

    day1 = date(2026, 11, 30)
    day2 = date(2026, 12, 1)
    in_lock = {"active": False}

    class _FakeDate:
        @staticmethod
        def today():
            return day2 if in_lock["active"] else day1

    real_file_lock = quota_mod._agent_quota_file_lock

    from contextlib import contextmanager

    @contextmanager
    def spy_file_lock(path):
        with real_file_lock(path):
            in_lock["active"] = True
            try:
                yield
            finally:
                in_lock["active"] = False

    cm = _make_cm(tmp_path, monkeypatch)
    (tmp_path / "agent_quota.json").write_text(
        json.dumps({"date": day1.isoformat(), "used": 499, "input_tokens": 1_999_000, "output_tokens": 999_000}),
        encoding="utf-8",
    )
    monkeypatch.setattr(quota_mod, "date", _FakeDate)
    monkeypatch.setattr(quota_mod, "_agent_quota_file_lock", spy_file_lock)

    ok, reserve_info = cm.consume_free_daily_quota(source="midnight_reserve")
    assert ok is True
    assert reserve_info["date"] == day2.isoformat()
    assert reserve_info["used"] == 1
    assert reserve_info["input_tokens"] == 0

    tok_info = cm.record_free_daily_tokens(input_tokens=500, output_tokens=100, source="midnight_tokens")
    assert tok_info["date"] == day2.isoformat()
    assert tok_info["used"] == 1
    assert tok_info["input_tokens"] == 500
    assert tok_info["output_tokens"] == 100
    saved = json.loads((tmp_path / "agent_quota.json").read_text(encoding="utf-8"))
    assert saved == {"date": day2.isoformat(), "used": 1, "input_tokens": 500, "output_tokens": 100}


def test_cross_process_file_lock_serializes_concurrent_quota_updates(tmp_path):
    """Two separate OS processes concurrently updating agent_quota.json must never lose updates."""
    import sys

    worker_code = """
import sys
from datetime import date
from pathlib import Path
import utils.config_manager.quota as quota_mod
from utils.config_manager import ConfigManager

fixed_today = date(2026, 11, 30)

class _FixedDate(date):
    @classmethod
    def today(cls):
        return fixed_today

quota_mod.date = _FixedDate

cfg_dir = Path(sys.argv[1])
iters = int(sys.argv[2])
cm = ConfigManager.__new__(ConfigManager)
cm.config_dir = cfg_dir
cm.ensure_config_directory = lambda: cfg_dir.mkdir(parents=True, exist_ok=True)
cm.is_agent_free = lambda: True

for i in range(iters):
    ok, _ = cm.consume_free_daily_quota(source=f"proc:{i}")
    assert ok, f"unexpected rejection at iter {i}"
    cm.record_free_daily_tokens(input_tokens=1000, output_tokens=200, source=f"proc:{i}")
"""
    iters = 20
    procs: list[subprocess.Popen[str]] = []
    try:
        for _ in range(2):
            procs.append(
                subprocess.Popen(
                    [sys.executable, "-c", worker_code, str(tmp_path), str(iters)],
                    cwd=str(REPO_ROOT),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
        for proc in procs:
            out, err = proc.communicate(timeout=30)
            assert proc.returncode == 0, f"worker failed (rc={proc.returncode}): stdout={out!r} stderr={err!r}"
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()

    saved = json.loads((tmp_path / "agent_quota.json").read_text(encoding="utf-8"))
    assert saved["date"] == "2026-11-30"
    assert saved["used"] == 2 * iters
    assert saved["input_tokens"] == 2 * iters * 1_000
    assert saved["output_tokens"] == 2 * iters * 200
    assert (tmp_path / "agent_quota.json.lock").exists()


@pytest.mark.asyncio
async def test_nekopower_cb_budget_refreshes_shared_quota_exhausted_by_sibling_surface(tmp_path, monkeypatch):
    """When plugin gateway or card assist exhausts shared free tokens mid-task,
    the running free task agent must stop in _cb_budget BEFORE sending turn 2."""
    from tests.unit.nekopower.fakes import ScriptedLLM, call, finish as stop, usage
    from tests.unit.nekopower.host_fakes import (
        FakeDecisionLLM,
        fake_model,
        make_host,
        scripted_runtime,
        wait_status,
    )
    from utils.llm_client.messages import LLMStreamChunk

    cm = _make_cm(tmp_path / "cfg", monkeypatch)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_limit", 500)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_input_token_limit", 1_000)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_output_token_limit", 1_000)

    async def req_meter(_cid: str) -> bool:
        allowed, _ = await cm.aconsume_free_daily_quota(source="nekopower.task_agent", units=1)
        return allowed

    async def tok_meter(_cid: str, in_tok: int, out_tok: int) -> bool:
        info = await cm.arecord_free_daily_tokens(
            input_tokens=in_tok, output_tokens=out_tok, source="nekopower.task_agent"
        )
        # Simulate sibling surface (e.g. plugin gateway / card assist in another process)
        # exhausting the shared token quota right after Turn 1 finishes under cap!
        if not info.get("exceeded"):
            await cm.arecord_free_daily_tokens(input_tokens=900, output_tokens=0, source="plugin:sibling")
        return not bool(info.get("exceeded"))

    async def quota_check(_cid: str) -> bool:
        info = await cm.aget_agent_quota_status(metered=True, notify_if_exceeded=True)
        return not bool(info.get("exceeded"))

    # Turn 1 uses only 200 input tokens (< 1,000 cap), so TaskAgentManager's local _quota_out
    # remains False. Sibling surface burns 900 more tokens (total 1,100 >= 1,000).
    # _cb_budget must refresh shared quota via quota_check and stop Turn 2 BEFORE upstream!
    turn1 = [
        call("todo_write", {"todos": []}),
        LLMStreamChunk(
            content="",
            usage_metadata={"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250},
        ),
        stop("tool_calls"),
    ]
    turn2 = [
        call("report", {"status": "ready", "summary": "should never hit upstream"}),
        usage(prompt=100, completion=20),
        stop("tool_calls"),
    ]
    llm = ScriptedLLM([turn1, turn2])
    host = make_host(
        tmp_path / "host",
        None,
        task_agent_model=fake_model,
        decision_llm=FakeDecisionLLM(),
        runtime_factory=scripted_runtime(lambda _spec: llm),
        task_agent_meter=req_meter,
        task_agent_token_meter=tok_meter,
        task_agent_quota_check=quota_check,
    )
    try:
        receipt = await host.dispatch("step 1 then step 2", lanlan_name="Lan", lang="en")
        failed = await wait_status(host, receipt.commission_id, "failed")
        assert "quota" in (failed.status_reason or "").lower()
        assert len(llm.requests) == 1
        assert host.task_agents._quota_out is True
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_idle_compact_end_service_meters_residual_free_usage_once_and_skips_byok(tmp_path):
    """Residual usage events drained in _end_service.gone() must record free tokens once and skip BYOK."""
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    recorded_free: list[tuple[str, int, int]] = []

    async def tok_meter(cid: str, in_tok: int, out_tok: int) -> bool:
        recorded_free.append((cid, in_tok, out_tok))
        return True

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_token_meter=tok_meter,
    )

    class _FakeRuntime:
        async def close(self, _sid: str) -> None:
            return None

    try:
        # 1) Free service teardown with a residual usage event records billable tokens once.
        q_free: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        await q_free.put(
            {"type": "usage", "input": 400, "cache_write": 100, "cache_read": 9_000, "output": 80}
        )
        await q_free.put({"type": "ended", "reason": "closed"})
        await host.task_agents._end_service(
            "sess-free", _FakeRuntime(), q_free, True, free=True, usage_key="comm-free"
        )
        assert recorded_free == [("comm-free", 500, 80)]

        # 2) BYOK service teardown (free=False) drains usage without calling tok_meter.
        q_byok: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        await q_byok.put({"type": "usage", "input": 10_000, "output": 2_000})
        await q_byok.put({"type": "ended", "reason": "closed"})
        await host.task_agents._end_service(
            "sess-byok", _FakeRuntime(), q_byok, True, free=False, usage_key="comm-byok"
        )
        assert recorded_free == [("comm-free", 500, 80)]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_on_usage_fallback_uses_fallback_free_flag_for_both_request_and_token_metering(tmp_path):
    """Fallback turns must meter against free request+token quotas iff session.fallback_free is True."""
    from nekopower.host.task_agents.types import _Session
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    req_calls: list[str] = []
    tok_calls: list[tuple[str, int, int]] = []

    async def req_meter(cid: str) -> bool:
        req_calls.append(cid)
        return True

    async def tok_meter(cid: str, in_tok: int, out_tok: int) -> bool:
        tok_calls.append((cid, in_tok, out_tok))
        return True

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_meter=req_meter,
        task_agent_token_meter=tok_meter,
    )
    try:
        # 1) Free primary falling back to a PAID model must NOT meter free requests or tokens.
        s_free_paid_fb = _Session(
            commission_id="comm-free-paid-fb",
            session_id="sess-free-paid-fb",
            free=True,
            fallback_free=False,
        )
        await host.task_agents._on_usage(
            s_free_paid_fb,
            {"type": "usage", "fallback": True, "input": 4_000, "cache_write": 500, "cache_read": 8_000, "output": 900},
        )
        assert req_calls == []
        assert tok_calls == []

        # 2) Paid primary falling back to a FREE model: primary is skipped, fallback meters both request & billable tokens.
        s_paid_free_fb = _Session(
            commission_id="comm-paid-free-fb",
            session_id="sess-paid-free-fb",
            free=False,
            fallback_free=True,
        )
        await host.task_agents._on_usage(
            s_paid_free_fb,
            {"type": "usage", "fallback": False, "input": 3_000, "output": 500},
        )
        assert req_calls == []
        assert tok_calls == []

        await host.task_agents._on_usage(
            s_paid_free_fb,
            {"type": "usage", "fallback": True, "input": 500, "cache_write": 200, "cache_read": 9_000, "output": 120},
        )
        assert req_calls == ["comm-paid-free-fb"]
        assert tok_calls == [("comm-paid-free-fb", 700, 120)]

        # 3) Closing session with a late free fallback usage event still records billable tokens.
        s_paid_free_fb.closing = True
        await host.task_agents._on_usage(
            s_paid_free_fb,
            {"type": "usage", "fallback": True, "input": 300, "cache_read": 1_000, "output": 40},
        )
        assert req_calls == ["comm-paid-free-fb"]
        assert tok_calls == [("comm-paid-free-fb", 700, 120), ("comm-paid-free-fb", 300, 40)]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_byok_primary_with_free_fallback_denies_fallback_when_quota_exhausted_and_recovers(tmp_path):
    """BYOK primary + free fallback must receive deny_fallback=True without killing the primary, then recover."""
    from nekopower.host.task_agents.types import _Session
    from nekopower.host.task_agents.untold import Given
    from nekopower.runtime import protocol
    from nekopower.runtime.session import TaskAgentSession
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    quota_ok = {"value": False}

    async def quota_check(_cid: str) -> bool:
        return quota_ok["value"]

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_quota_check=quota_check,
    )
    failed_ids: list[str] = []
    closed_sids: list[str] = []

    async def spy_fail(cid: str, *_a: Any, **_kw: Any) -> None:
        failed_ids.append(cid)

    async def spy_close(sess: Any) -> None:
        closed_sids.append(sess.session_id)

    host.task_agents._fail = spy_fail
    host.task_agents._close_session = spy_close
    try:
        sess = _Session(
            commission_id="comm-byok-fb",
            session_id="sess-byok-fb",
            free=False,
            fallback_free=True,
        )
        host.task_agents._sessions["comm-byok-fb"] = sess
        host.task_agents._held_by["sess-byok-fb"] = "comm-byok-fb"

        # 1) Quota exhausted -> host denies fallback without failing/closing the BYOK primary session.
        verdict1 = await host.task_agents._cb_budget("sess-byok-fb", {})
        assert verdict1 == {"deny_fallback": True}
        assert failed_ids == []
        assert closed_sids == []

        # Also merges deny_fallback=True when another verdict (such as graceful wind-up notice) is returned.
        host.task_agents._graceful_wind_up["comm-byok-fb"] = 2
        # (Sent, and withdrawn before it was taken.)
        sess.wind_up_notice = Given(1)
        verdict_merged = await host.task_agents._cb_budget("sess-byok-fb", {})
        assert isinstance(verdict_merged, dict)
        assert verdict_merged.get("deny_fallback") is True
        assert isinstance(verdict_merged.get("notice"), str) and verdict_merged["notice"]
        host.task_agents._graceful_wind_up.pop("comm-byok-fb", None)

        # 2) Runtime side: _budget_spent latches _fallback_quota_blocked and _allow/_prepare block fallback cleanly.
        primary_cfg = protocol.ModelConfig(
            model="paid-primary",
            base_url="https://paid.example/v1",
            api_key="sk-paid",
            context_window=64_000,
            max_output_tokens=4_096,
        )
        fallback_cfg = protocol.ModelConfig(
            model="free-agent-model",
            base_url="https://free.example/v1",
            api_key="free-access",
            context_window=64_000,
            max_output_tokens=4_096,
        )
        spec = protocol.TaskAgentSpec(
            session_id="sess-byok-fb",
            workdir=str(tmp_path),
            session_dir=str(tmp_path / "sess"),
            model=protocol.ModelConfig(
                model=primary_cfg.model,
                base_url=primary_cfg.base_url,
                api_key=primary_cfg.api_key,
                context_window=primary_cfg.context_window,
                max_output_tokens=primary_cfg.max_output_tokens,
                fallback_model=fallback_cfg,
            ),
        )
        budget_replies: list[dict[str, Any]] = [verdict1, {}]

        class _FakeHostBridge:
            capabilities = frozenset({"budget"})

            async def call(self, _sid: str, method: str, _payload: dict[str, Any]) -> dict[str, Any]:
                assert method == "budget"
                return budget_replies.pop(0)

        rt_session = TaskAgentSession(
            spec,
            _FakeHostBridge(),
            lambda _ev: None,
        )
        rt_session._pending_taken_flush = False
        rt_session._has_managed_context = lambda: False

        assert await rt_session._budget_spent(None) is False
        assert rt_session._fallback_quota_blocked is True
        assert rt_session._allow_model_fallback(fallback_cfg) is False
        prep = await rt_session._prepare_model_fallback(fallback_cfg, "server_error", 503)
        assert prep.abort_reason is not None
        assert "free agent daily quota exceeded" in prep.abort_reason
        assert "managed content" not in prep.abort_reason

        # 3) Quota recovers (e.g. next day) -> host clears deny_fallback and runtime re-enables fallback.
        quota_ok["value"] = True
        host.task_agents._quota_asked_again_at = 0.0
        verdict2 = await host.task_agents._cb_budget("sess-byok-fb", {})
        assert verdict2 is None
        assert await rt_session._budget_spent(None) is False
        assert rt_session._fallback_quota_blocked is False
        assert rt_session._allow_model_fallback(fallback_cfg) is True
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_cb_budget_returns_stop_even_when_close_session_raises_on_quota_exhaustion(tmp_path):
    """If _close_session raises a non-cancel exception during free quota stop, _cb_budget still returns stop=True."""
    from nekopower.host.task_agents.types import _Session
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    async def quota_check(_cid: str) -> bool:
        return False

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_quota_check=quota_check,
    )
    steps: list[str] = []

    async def failing_fail(cid: str, *_a: Any, **_kw: Any) -> None:
        steps.append(f"fail:{cid}")
        raise RuntimeError("ledger write error")

    async def failing_end_children(cid: str) -> None:
        steps.append(f"end_children:{cid}")
        raise RuntimeError("child cancel error")

    async def failing_close(sess: Any) -> None:
        steps.append(f"close:{sess.session_id}")
        raise RuntimeError("close session transport error")

    host.task_agents._fail = failing_fail
    host.task_agents._end_what_it_started = failing_end_children
    host.task_agents._close_session = failing_close
    try:
        sess = _Session(commission_id="comm-close-err", session_id="sess-close-err", free=True)
        host.task_agents._sessions["comm-close-err"] = sess
        host.task_agents._held_by["sess-close-err"] = "comm-close-err"

        verdict = await host.task_agents._cb_budget("sess-close-err", {})
        assert verdict == {"stop": True}
        assert steps == [
            "fail:comm-close-err",
            "end_children:comm-close-err",
            "close:sess-close-err",
        ]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_cb_budget_blocks_exhausted_free_session_before_graceful_wind_up_notice(tmp_path):
    """An exhausted free session must stop before graceful wind-up can grant an inline notice turn."""
    from config.prompts.prompts_nekopower import SUBAGENT_GRACEFUL_WIND_UP_NOTICE
    from nekopower.host.task_agents.types import _Session
    from nekopower.host.task_agents.untold import Given
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    quota_ok = {"value": False}

    async def quota_check(_cid: str) -> bool:
        return quota_ok["value"]

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_quota_check=quota_check,
    )
    failed_ids: list[str] = []

    async def spy_fail(cid: str, *_a: Any, **_kw: Any) -> None:
        failed_ids.append(cid)

    async def spy_close(_sess: Any) -> None:
        return None

    host.task_agents._fail = spy_fail
    host.task_agents._close_session = spy_close
    try:
        # 1) Exhausted free session whose wind-up notice was withdrawn is stopped immediately (no notice turn).
        sess_blocked = _Session(
            commission_id="comm-wu-blocked",
            session_id="sess-wu-blocked",
            free=True,
            wind_up_notice=Given(1),
        )
        host.task_agents._sessions["comm-wu-blocked"] = sess_blocked
        host.task_agents._held_by["sess-wu-blocked"] = "comm-wu-blocked"
        host.task_agents._graceful_wind_up["comm-wu-blocked"] = 2

        verdict_blocked = await host.task_agents._cb_budget("sess-wu-blocked", {})
        assert verdict_blocked == {"stop": True}
        assert failed_ids == ["comm-wu-blocked"]

        # 2) Non-exhausted free session preserves the inline wind-up notice flow unchanged.
        quota_ok["value"] = True
        host.task_agents._quota_out = False
        host.task_agents._quota_asked_again_at = 0.0
        sess_ok = _Session(
            commission_id="comm-wu-ok",
            session_id="sess-wu-ok",
            free=True,
            wind_up_notice=Given(1),
        )
        host.task_agents._sessions["comm-wu-ok"] = sess_ok
        host.task_agents._held_by["sess-wu-ok"] = "comm-wu-ok"
        host.task_agents._graceful_wind_up["comm-wu-ok"] = 2

        verdict_ok = await host.task_agents._cb_budget("sess-wu-ok", {})
        assert verdict_ok == {"notice": SUBAGENT_GRACEFUL_WIND_UP_NOTICE}
        assert host.task_agents._graceful_wind_up["comm-wu-ok"] == 1
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_cb_budget_midnight_crossing_quota_check_uses_pre_check_timestamp(tmp_path):
    """A quota_check started just before local midnight and returning after midnight must not lock out the new day."""
    from datetime import datetime
    from nekopower.host.task_agents.types import _Session, _until_tomorrow
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    day1_before_midnight = datetime(2026, 11, 30, 23, 59, 59).timestamp()
    day2_just_after_midnight = day1_before_midnight + 2.0
    expected_day2_retry = day1_before_midnight + _until_tomorrow(day1_before_midnight)
    wrong_day3_retry = day2_just_after_midnight + _until_tomorrow(day2_just_after_midnight)
    assert wrong_day3_retry - expected_day2_retry >= 86_000.0

    clock_state = {"now": day1_before_midnight}
    # 1) Day-1 entry check denies; 2) Day-2 entry check recovers; 3) Day-2 post-standing_over() recheck confirms ok.
    probe_results = [False, True, True]
    probe_calls: list[str] = []

    async def crossing_quota_check(cid: str) -> bool:
        probe_calls.append(cid)
        result = probe_results.pop(0)
        # Advance clock across local midnight while the first check is in flight.
        if len(probe_calls) == 1:
            clock_state["now"] = day2_just_after_midnight
        return result

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_quota_check=crossing_quota_check,
    )
    host.ledger._clock = lambda: clock_state["now"]
    try:
        sess = _Session(
            commission_id="comm-midnight",
            session_id="sess-midnight",
            free=False,
            fallback_free=True,
        )
        host.task_agents._sessions["comm-midnight"] = sess
        host.task_agents._held_by["sess-midnight"] = "comm-midnight"

        verdict1 = await host.task_agents._cb_budget("sess-midnight", {})
        assert verdict1 == {"deny_fallback": True}
        assert probe_calls == ["comm-midnight"]
        assert host.task_agents._quota_out is True
        # Lockout deadline must be pinned to Day 2 retry (computed from pre-check timestamp),
        # NOT Day 3 (~24h later) from the post-midnight timestamp.
        assert host.task_agents._quota_asked_again_at == pytest.approx(expected_day2_retry, rel=0, abs=1.0)
        assert host.task_agents._quota_asked_again_at < wrong_day3_retry - 43_200.0

        # Once past the brief Day 2 midnight grace window (still early on Day 2), _cb_budget
        # re-probes on entry and again after awaiting standing_over() (protecting against concurrent exhaustion).
        clock_state["now"] = expected_day2_retry + 1.0
        verdict2 = await host.task_agents._cb_budget("sess-midnight", {})
        assert verdict2 is None
        assert probe_calls == ["comm-midnight", "comm-midnight", "comm-midnight"]
        assert host.task_agents._quota_out is False
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_on_usage_free_fallback_exhaustion_notes_quota_without_killing_byok_primary(tmp_path):
    """When a free fallback request exhausts daily quota on a BYOK primary session,
    _on_usage must record _quota_out=True (so _cb_budget denies future fallback) without killing the primary."""
    from nekopower.host.task_agents.types import _Session
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    async def req_meter(_cid: str) -> bool:
        return False

    async def tok_meter(_cid: str, _in_tok: int, _out_tok: int) -> bool:
        return True

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_meter=req_meter,
        task_agent_token_meter=tok_meter,
    )
    killed: list[str] = []

    async def spy_fail(cid: str, *_a: Any, **_kw: Any) -> None:
        killed.append(f"fail:{cid}")

    async def spy_end_children(cid: str) -> None:
        killed.append(f"end:{cid}")

    async def spy_close(sess: Any) -> None:
        killed.append(f"close:{sess.session_id}")

    host.task_agents._fail = spy_fail
    host.task_agents._end_what_it_started = spy_end_children
    host.task_agents._close_session = spy_close
    try:
        sess = _Session(
            commission_id="comm-byok-fb-limit",
            session_id="sess-byok-fb-limit",
            free=False,
            fallback_free=True,
        )
        host.task_agents._sessions["comm-byok-fb-limit"] = sess
        host.task_agents._held_by["sess-byok-fb-limit"] = "comm-byok-fb-limit"

        await host.task_agents._on_usage(
            sess,
            {"type": "usage", "fallback": True, "input": 400, "output": 80},
        )
        assert killed == []
        assert host.task_agents._quota_out is True
        # Subsequent _cb_budget denies fallback while keeping the BYOK primary alive.
        verdict = await host.task_agents._cb_budget("sess-byok-fb-limit", {})
        assert verdict == {"deny_fallback": True}
        assert killed == []
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_check_shared_free_quota_blocked_ignores_stale_true_after_concurrent_denial(tmp_path):
    """A concurrent _note_quota(False) during await quota_check must not be overwritten by a stale True result,
    and if the denial already cleared/expired before the probe returns, it reflects the live unblocked state."""
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_stale_probe(_cid: str) -> bool:
        entered.set()
        await release.wait()
        return True

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_quota_check=slow_stale_probe,
    )
    probe_task: asyncio.Task[bool] | None = None
    try:
        # 1) Active concurrent denial stays blocked when stale probe resolves True.
        probe_task = asyncio.create_task(host.task_agents._check_shared_free_quota_blocked("comm-race"))
        await asyncio.wait_for(entered.wait(), timeout=2.0)

        host.task_agents._note_quota(False)
        assert host.task_agents._quota_out is True

        release.set()
        blocked = await asyncio.wait_for(probe_task, timeout=2.0)
        assert blocked is True
        assert host.task_agents._quota_out is True

        # 2) Denial that occurred and then cleared/recovered while the probe was in flight yields False.
        host.task_agents._note_quota(True)
        entered.clear()
        release.clear()
        probe_task = asyncio.create_task(host.task_agents._check_shared_free_quota_blocked("comm-race-clear"))
        await asyncio.wait_for(entered.wait(), timeout=2.0)

        host.task_agents._note_quota(False)
        host.task_agents._note_quota(True)
        assert host.task_agents._quota_out is False

        release.set()
        blocked_after_recovery = await asyncio.wait_for(probe_task, timeout=2.0)
        assert blocked_after_recovery is False
        assert host.task_agents._quota_out is False
    finally:
        if probe_task is not None and not probe_task.done():
            probe_task.cancel()
            await asyncio.gather(probe_task, return_exceptions=True)
        await host.shutdown()


@pytest.mark.asyncio
async def test_on_usage_stale_meter_success_does_not_clear_concurrent_denial(tmp_path):
    """A concurrent _note_quota(False) while _on_usage awaits meter must not be wiped by a stale allowed=True."""
    from nekopower.host.task_agents.types import _Session
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_meter(_cid: str) -> bool:
        entered.set()
        await release.wait()
        return True

    async def ok_tok_meter(_cid: str, _in_tok: int, _out_tok: int) -> bool:
        return True

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_meter=slow_meter,
        task_agent_token_meter=ok_tok_meter,
    )
    usage_task: asyncio.Task[None] | None = None
    try:
        sess = _Session(commission_id="comm-stale-ok", session_id="sess-stale-ok", free=True)
        usage_task = asyncio.create_task(
            host.task_agents._on_usage(sess, {"type": "usage", "input": 100, "output": 20})
        )
        await asyncio.wait_for(entered.wait(), timeout=2.0)

        # Sibling turn hits quota exhaustion while this turn's meter call is still awaiting.
        host.task_agents._note_quota(False)
        assert host.task_agents._quota_out is True

        release.set()
        await asyncio.wait_for(usage_task, timeout=2.0)
        assert host.task_agents._quota_out is True
    finally:
        if usage_task is not None and not usage_task.done():
            usage_task.cancel()
            await asyncio.gather(usage_task, return_exceptions=True)
        await host.shutdown()


@pytest.mark.asyncio
async def test_cb_budget_rechecks_shared_free_quota_after_usage_limit_approval(tmp_path):
    """If shared free quota runs out while waiting for user approval of extra per-commission usage,
    free primary must stop and BYOK+free fallback must deny_fallback after decision.allow."""
    from types import SimpleNamespace
    from nekopower.host.task_agents.types import _Session
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    quota_ok = {"value": True}

    async def quota_check(_cid: str) -> bool:
        return quota_ok["value"]

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_quota_check=quota_check,
    )
    stopped: list[str] = []

    async def spy_fail(cid: str, *_a: Any, **_kw: Any) -> None:
        stopped.append(f"fail:{cid}")

    async def spy_end_children(cid: str) -> None:
        stopped.append(f"end:{cid}")

    async def spy_close(sess: Any) -> None:
        stopped.append(f"close:{sess.session_id}")

    async def fake_usage_limit() -> int:
        return 100

    async def fake_ask_each_time(_cid: str, _kind: Any, **_kw: Any) -> Any:
        # Shared free quota becomes exhausted while waiting for the user to approve extra usage.
        quota_ok["value"] = False
        return SimpleNamespace(allow=True)

    host.task_agents._fail = spy_fail
    host.task_agents._end_what_it_started = spy_end_children
    host.task_agents._close_session = spy_close
    host.task_agents._usage_limit = fake_usage_limit
    host.task_agents._permissions.ask_each_time = fake_ask_each_time

    async def fake_allow_usage(_cid: str, _amount: int) -> None:
        return None

    host.ledger.allow_usage = fake_allow_usage
    try:
        # 1) Free primary session: quota runs out during approval -> stops instead of returning None.
        sess_free = _Session(commission_id="comm-ap-free", session_id="sess-ap-free", free=True)
        host.task_agents._sessions["comm-ap-free"] = sess_free
        host.task_agents._held_by["sess-ap-free"] = "comm-ap-free"

        async def fake_get_free(cid: str) -> Any:
            return SimpleNamespace(id=cid, status="working", parent_id=None, usage_refused=0, wind_up_left=None)

        async def fake_standing_free(cid: str) -> Any:
            return SimpleNamespace(root=cid, used=150, allowed=100, refused=False, wind_up_left=None)

        host.ledger.get = fake_get_free
        host.ledger.usage_standing = fake_standing_free

        verdict_free = await host.task_agents._cb_budget("sess-ap-free", {})
        assert verdict_free == {"stop": True}
        assert stopped == ["fail:comm-ap-free", "end:comm-ap-free", "close:sess-ap-free"]

        # 2) BYOK primary + free fallback: quota runs out during approval -> returns deny_fallback=True without killing.
        quota_ok["value"] = True
        host.task_agents._quota_out = False
        host.task_agents._quota_asked_again_at = 0.0
        stopped.clear()

        sess_byok = _Session(
            commission_id="comm-ap-byok",
            session_id="sess-ap-byok",
            free=False,
            fallback_free=True,
        )
        host.task_agents._sessions["comm-ap-byok"] = sess_byok
        host.task_agents._held_by["sess-ap-byok"] = "comm-ap-byok"

        verdict_byok = await host.task_agents._cb_budget("sess-ap-byok", {})
        assert verdict_byok == {"deny_fallback": True}
        assert stopped == []
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_summary_and_ephemeral_usage_propagate_actual_fallback_flag_to_token_metering(tmp_path):
    """_summarize and _run_ephemeral must emit accurate fallback flags so BYOK+free fallback meters
    free tokens and free+BYOK fallback skips free token metering."""
    from nekopower.host.task_agents.types import _Session
    from nekopower.runtime.host import NoHost
    from nekopower.runtime.model import LLMClientProvider
    from nekopower.runtime.protocol import ModelConfig
    from nekopower.runtime.session import TaskAgentSession
    from tests.unit.nekopower.fakes import Recorder, ScriptedLLM, finish as stop, make_spec, say, usage
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    class _HttpError(RuntimeError):
        def __init__(self, status_code: int, message: str) -> None:
            super().__init__(message)
            self.status_code = status_code

    model_cfg = ModelConfig(
        model="primary-model",
        base_url="http://primary.test/v1",
        api_key="sk-primary",
        context_window=64_000,
        max_output_tokens=4_096,
        fallback_model=ModelConfig(
            model="fallback-model",
            base_url="http://fallback.test/v1",
            api_key="free-access",
            context_window=64_000,
            max_output_tokens=4_096,
        ),
    )
    rt_dir = tmp_path / "rt"
    rt_dir.mkdir(parents=True, exist_ok=True)
    spec = make_spec(rt_dir, model=model_cfg)
    primary_llm = ScriptedLLM(
        [
            # 1) Main turn succeeds on primary.
            [say("Main reply."), usage(prompt=100, completion=10), stop()],
            # 2) Ephemeral primary succeeds directly (fallback=False).
            [say("Direct side answer."), usage(prompt=200, completion=20), stop()],
            # 3) Ephemeral primary fails 503 -> falls back (fallback=True).
            [_HttpError(503, "Service Unavailable")],
            # 4) Summarize primary fails 503 -> falls back (fallback=True).
            [_HttpError(503, "Service Unavailable")],
        ]
    )
    fallback_llm = ScriptedLLM(
        [
            # Fallback for ephemeral #3
            [say("Fallback side answer."), usage(prompt=500, completion=50), stop()],
            # Fallback for summarize #4
            [say("<summary>Fallback summary.</summary>"), usage(prompt=700, completion=70), stop()],
        ]
    )
    recorder = Recorder()

    async def p_factory() -> ScriptedLLM:
        return primary_llm

    async def f_factory() -> ScriptedLLM:
        return fallback_llm

    provider = LLMClientProvider(
        spec.model,
        client_factory=p_factory,
        fallback_client_factory=f_factory,
    )
    session = await TaskAgentSession.open(spec, NoHost(), recorder, model=provider)
    try:
        session.prompt("Initial prompt")
        ended = await recorder.wait_ended()
        assert ended["reason"] == "completed"

        # 1) Ephemeral answered by primary -> fallback=False
        mark = len(recorder.events)
        session.ask_ephemeral("ephem-primary", "Q1?")
        await recorder.wait_for(
            lambda e: e.get("type") == "ephemeral_answer" and e.get("ask_id") == "ephem-primary",
            start=mark,
        )
        ephem_primary_usage = [e for e in recorder.events[mark:] if e.get("type") == "usage" and e.get("ephemeral")]
        assert len(ephem_primary_usage) == 1
        assert not ephem_primary_usage[0].get("fallback")

        # 2) Ephemeral answered by fallback -> fallback=True (without mutating main-turn last_fallback_info)
        mark = len(recorder.events)
        session.ask_ephemeral("ephem-fb", "Q2?")
        await recorder.wait_for(
            lambda e: e.get("type") == "ephemeral_answer" and e.get("ask_id") == "ephem-fb",
            start=mark,
        )
        ephem_fb_usage = [e for e in recorder.events[mark:] if e.get("type") == "usage" and e.get("ephemeral")]
        assert len(ephem_fb_usage) == 1
        assert ephem_fb_usage[0].get("fallback") is True
        assert provider.last_fallback_info is None

        # 3) Summarize answered by fallback -> fallback=True
        mark = len(recorder.events)
        summary_text, _sum_usage = await session._summarize(
            list(session.harness.message_list),
            max_tokens=512,
            no_tools=True,
        )
        assert summary_text == "<summary>Fallback summary.</summary>"
        sum_fb_usage = [e for e in recorder.events[mark:] if e.get("type") == "usage" and e.get("summary")]
        assert len(sum_fb_usage) == 1
        assert sum_fb_usage[0].get("fallback") is True
    finally:
        await session.close()

    # Feed emitted summary/ephemeral UsageEvents into host _on_usage under both session modes.
    metered_tokens: list[tuple[str, int, int]] = []

    async def tok_meter(cid: str, in_tok: int, out_tok: int) -> bool:
        metered_tokens.append((cid, in_tok, out_tok))
        return True

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_token_meter=tok_meter,
    )
    try:
        # Case A: BYOK primary + FREE fallback -> primary ephemeral skipped; fallback ephemeral & summary metered.
        s_byok_free_fb = _Session(
            commission_id="comm-byok-free-fb",
            session_id="sess-byok-free-fb",
            free=False,
            fallback_free=True,
        )
        await host.task_agents._on_usage(s_byok_free_fb, ephem_primary_usage[0])
        await host.task_agents._on_usage(s_byok_free_fb, ephem_fb_usage[0])
        await host.task_agents._on_usage(s_byok_free_fb, sum_fb_usage[0])
        assert metered_tokens == [
            ("comm-byok-free-fb", 500, 50),
            ("comm-byok-free-fb", 700, 70),
        ]

        # Case B: FREE primary + BYOK fallback -> primary ephemeral metered; fallback ephemeral & summary skipped.
        metered_tokens.clear()
        s_free_byok_fb = _Session(
            commission_id="comm-free-byok-fb",
            session_id="sess-free-byok-fb",
            free=True,
            fallback_free=False,
        )
        await host.task_agents._on_usage(s_free_byok_fb, ephem_primary_usage[0])
        await host.task_agents._on_usage(s_free_byok_fb, ephem_fb_usage[0])
        await host.task_agents._on_usage(s_free_byok_fb, sum_fb_usage[0])
        assert metered_tokens == [("comm-free-byok-fb", 200, 20)]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_check_shared_free_quota_blocked_reprobes_once_when_pre_midnight_refusal_returns_after_reset(tmp_path):
    """A pre-midnight quota_check returning False after the next-day reset window must re-probe at most once."""
    from datetime import datetime
    from nekopower.host.task_agents.types import _until_tomorrow
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    day1_before_midnight = datetime(2026, 11, 30, 23, 59, 59).timestamp()
    day2_reset_at = day1_before_midnight + _until_tomorrow(day1_before_midnight)
    day2_after_reset = day2_reset_at + 5.0

    clock_state = {"now": day1_before_midnight}
    probe_results = [False, True]
    probe_calls: list[str] = []

    async def crossing_probe(cid: str) -> bool:
        probe_calls.append(cid)
        res = probe_results.pop(0)
        if len(probe_calls) == 1:
            clock_state["now"] = day2_after_reset
        return res

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_quota_check=crossing_probe,
    )
    host.ledger._clock = lambda: clock_state["now"]
    try:
        # 1) First probe returns stale Day-1 False after Day-2 reset -> automatically re-probes once and unblocks.
        blocked = await host.task_agents._check_shared_free_quota_blocked("comm-reprobe-ok")
        assert blocked is False
        assert probe_calls == ["comm-reprobe-ok", "comm-reprobe-ok"]
        assert host.task_agents._quota_out is False

        # 2) If Day-2 re-probe ALSO returns False, stops after at most 2 probes (no infinite loop) and blocks.
        clock_state["now"] = day1_before_midnight
        probe_calls.clear()
        probe_results[:] = [False, False]
        blocked_still = await host.task_agents._check_shared_free_quota_blocked("comm-reprobe-deny")
        assert blocked_still is True
        assert probe_calls == ["comm-reprobe-deny", "comm-reprobe-deny"]
        assert host.task_agents._quota_out is True
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_on_usage_midnight_crossing_metering_pins_lockout_to_pre_await_timestamp(tmp_path):
    """_on_usage must capture req_checked_at and tok_checked_at separately before each meter await and pick
    the denying meter's pre-await timestamp when pinning _quota_asked_again_at."""
    from datetime import datetime
    from nekopower.host.task_agents.types import _Session, _until_tomorrow
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    day1_before_midnight = datetime(2026, 11, 30, 23, 59, 59).timestamp()
    day2_just_after_midnight = day1_before_midnight + 2.0
    expected_day2_retry = day1_before_midnight + _until_tomorrow(day1_before_midnight)
    expected_day3_retry = day2_just_after_midnight + _until_tomorrow(day2_just_after_midnight)

    clock_state = {"now": day1_before_midnight}
    req_behavior = {"result": True, "cross_midnight": False}
    tok_behavior = {"result": False, "cross_midnight": True}

    async def scripted_req_meter(_cid: str) -> bool:
        if req_behavior["cross_midnight"]:
            clock_state["now"] = day2_just_after_midnight
        return req_behavior["result"]

    async def scripted_tok_meter(_cid: str, _in_tok: int, _out_tok: int) -> bool:
        if tok_behavior["cross_midnight"]:
            clock_state["now"] = day2_just_after_midnight
        return tok_behavior["result"]

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_meter=scripted_req_meter,
        task_agent_token_meter=scripted_tok_meter,
    )
    host.ledger._clock = lambda: clock_state["now"]
    try:
        def _reset_day1() -> None:
            clock_state["now"] = day1_before_midnight
            host.task_agents._quota_out = False
            host.task_agents._quota_asked_again_at = 0.0

        sess_main = _Session(
            commission_id="comm-mid-main",
            session_id="sess-mid-main",
            free=False,
            fallback_free=True,
        )

        # 1) summary=True branch: token meter starts on Day 1, crosses midnight, denies -> Day-2 reset.
        _reset_day1()
        tok_behavior.update(result=False, cross_midnight=True)
        sess_sum = _Session(commission_id="comm-mid-sum", session_id="sess-mid-sum", free=True)
        await host.task_agents._on_usage(
            sess_sum,
            {"type": "usage", "summary": True, "input": 500, "output": 50},
        )
        assert host.task_agents._quota_out is True
        assert host.task_agents._quota_asked_again_at == pytest.approx(expected_day2_retry, rel=0, abs=1.0)
        assert host.task_agents._quota_asked_again_at < expected_day3_retry - 43_200.0

        # 2) Request meter succeeds on Day 1; ONLY token meter starts on Day 1, crosses midnight, denies -> Day-2 reset.
        _reset_day1()
        req_behavior.update(result=True, cross_midnight=False)
        tok_behavior.update(result=False, cross_midnight=True)
        await host.task_agents._on_usage(
            sess_main,
            {"type": "usage", "fallback": True, "input": 500, "output": 50},
        )
        assert host.task_agents._quota_out is True
        assert host.task_agents._quota_asked_again_at == pytest.approx(expected_day2_retry, rel=0, abs=1.0)

        # 3) Request meter starts on Day 1, crosses midnight, denies; token meter starts on Day 2 and allows -> Day-2 reset.
        _reset_day1()
        req_behavior.update(result=False, cross_midnight=True)
        tok_behavior.update(result=True, cross_midnight=False)
        await host.task_agents._on_usage(
            sess_main,
            {"type": "usage", "fallback": True, "input": 500, "output": 50},
        )
        assert host.task_agents._quota_out is True
        assert host.task_agents._quota_asked_again_at == pytest.approx(expected_day2_retry, rel=0, abs=1.0)

        # 4) Request meter crosses midnight and succeeds; token meter starts on Day 2 and denies -> Day-3 reset.
        _reset_day1()
        req_behavior.update(result=True, cross_midnight=True)
        tok_behavior.update(result=False, cross_midnight=False)
        await host.task_agents._on_usage(
            sess_main,
            {"type": "usage", "fallback": True, "input": 500, "output": 50},
        )
        assert host.task_agents._quota_out is True
        assert host.task_agents._quota_asked_again_at == pytest.approx(expected_day3_retry, rel=0, abs=1.0)
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_cb_budget_rechecks_shared_free_quota_after_usage_limit_refusal(tmp_path):
    """If shared free quota runs out while waiting for a usage-limit answer and the user refuses,
    free primary must stop instead of receiving wind-up turns, and BYOK+free fallback must merge deny_fallback=True."""
    from types import SimpleNamespace
    from nekopower.host.task_agents.types import _Session
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    quota_ok = {"value": True}
    exhaust_during_ask = {"value": True}
    exhaust_during_append = {"value": False}

    async def quota_check(_cid: str) -> bool:
        return quota_ok["value"]

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_quota_check=quota_check,
    )
    stopped: list[str] = []

    async def spy_fail(cid: str, *_a: Any, **_kw: Any) -> None:
        stopped.append(f"fail:{cid}")

    async def spy_end_children(cid: str) -> None:
        stopped.append(f"end:{cid}")

    async def spy_close(sess: Any) -> None:
        stopped.append(f"close:{sess.session_id}")

    async def fake_usage_limit() -> int:
        return 100

    async def fake_ask_refuse(_cid: str, _kind: Any, **_kw: Any) -> Any:
        if exhaust_during_ask["value"]:
            quota_ok["value"] = False
        return SimpleNamespace(allow=False)

    async def fake_get(cid: str) -> Any:
        return SimpleNamespace(id=cid, status="working", parent_id=None, usage_refused=0, wind_up_left=None)

    async def fake_standing(cid: str) -> Any:
        return SimpleNamespace(root=cid, used=150, allowed=100, refused=False, wind_up_left=None)

    async def fake_append_event(*_a: Any, **_kw: Any) -> None:
        if exhaust_during_append["value"]:
            quota_ok["value"] = False
        return None

    host.task_agents._fail = spy_fail
    host.task_agents._end_what_it_started = spy_end_children
    host.task_agents._close_session = spy_close
    host.task_agents._usage_limit = fake_usage_limit
    host.task_agents._permissions.ask_each_time = fake_ask_refuse
    host.ledger.get = fake_get
    host.ledger.usage_standing = fake_standing
    host.ledger.append_event = fake_append_event
    try:
        # 1) Free primary: quota runs out during wait + user refuses -> stops immediately (no wind-up notice).
        sess_free = _Session(commission_id="comm-ref-free", session_id="sess-ref-free", free=True)
        host.task_agents._sessions["comm-ref-free"] = sess_free
        host.task_agents._held_by["sess-ref-free"] = "comm-ref-free"

        verdict_free = await host.task_agents._cb_budget("sess-ref-free", {})
        assert verdict_free == {"stop": True}
        assert stopped == ["fail:comm-ref-free", "end:comm-ref-free", "close:sess-ref-free"]
        assert sess_free.wind_up_left is None

        # 2) BYOK primary + free fallback: quota runs out during wait + user refuses -> wind-up notice + deny_fallback=True.
        quota_ok["value"] = True
        host.task_agents._quota_out = False
        host.task_agents._quota_asked_again_at = 0.0
        stopped.clear()

        sess_byok = _Session(
            commission_id="comm-ref-byok",
            session_id="sess-ref-byok",
            free=False,
            fallback_free=True,
        )
        host.task_agents._sessions["comm-ref-byok"] = sess_byok
        host.task_agents._held_by["sess-ref-byok"] = "comm-ref-byok"

        verdict_byok = await host.task_agents._cb_budget("sess-ref-byok", {})
        assert isinstance(verdict_byok, dict)
        assert verdict_byok.get("deny_fallback") is True
        assert isinstance(verdict_byok.get("notice"), str) and verdict_byok["notice"]
        assert stopped == []

        # 3) Free primary with quota STILL available + user refuses -> preserves normal wind-up notice unchanged.
        quota_ok["value"] = True
        exhaust_during_ask["value"] = False
        exhaust_during_append["value"] = False
        host.task_agents._quota_out = False
        host.task_agents._quota_asked_again_at = 0.0
        stopped.clear()

        sess_free_ok = _Session(commission_id="comm-ref-ok", session_id="sess-ref-ok", free=True)
        host.task_agents._sessions["comm-ref-ok"] = sess_free_ok
        host.task_agents._held_by["sess-ref-ok"] = "comm-ref-ok"

        verdict_ok = await host.task_agents._cb_budget("sess-ref-ok", {})
        assert isinstance(verdict_ok, dict)
        assert "deny_fallback" not in verdict_ok
        assert isinstance(verdict_ok.get("notice"), str) and verdict_ok["notice"]
        assert stopped == []

        # 4) Quota exhausts DURING usage_refused ledger write:
        #    free primary stops without setting/decrementing wind_up_left; BYOK+free fallback gets notice + deny_fallback.
        quota_ok["value"] = True
        exhaust_during_ask["value"] = False
        exhaust_during_append["value"] = True
        host.task_agents._quota_out = False
        host.task_agents._quota_asked_again_at = 0.0
        stopped.clear()

        sess_free_app = _Session(commission_id="comm-app-free", session_id="sess-app-free", free=True)
        host.task_agents._sessions["comm-app-free"] = sess_free_app
        host.task_agents._held_by["sess-app-free"] = "comm-app-free"

        verdict_app_free = await host.task_agents._cb_budget("sess-app-free", {})
        assert verdict_app_free == {"stop": True}
        assert stopped == ["fail:comm-app-free", "end:comm-app-free", "close:sess-app-free"]
        assert sess_free_app.wind_up_left is None
        assert "comm-app-free" not in host.task_agents._winding_up

        quota_ok["value"] = True
        host.task_agents._quota_out = False
        host.task_agents._quota_asked_again_at = 0.0
        stopped.clear()

        sess_byok_app = _Session(
            commission_id="comm-app-byok",
            session_id="sess-app-byok",
            free=False,
            fallback_free=True,
        )
        host.task_agents._sessions["comm-app-byok"] = sess_byok_app
        host.task_agents._held_by["sess-app-byok"] = "comm-app-byok"

        verdict_app_byok = await host.task_agents._cb_budget("sess-app-byok", {})
        assert isinstance(verdict_app_byok, dict)
        assert verdict_app_byok.get("deny_fallback") is True
        assert isinstance(verdict_app_byok.get("notice"), str) and verdict_app_byok["notice"]
        assert stopped == []
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_note_quota_false_is_monotonic_and_true_clears_asked_again_at(tmp_path):
    """A stale pre-midnight refusal must never shorten a newer day's lockout, a new-day refusal with
    now=... must advance an expired lockout even while _quota_out is True, and _note_quota(True) clears it."""
    from datetime import datetime
    from nekopower.host.task_agents.types import _until_tomorrow
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    day1_night = datetime(2026, 11, 30, 23, 59, 59).timestamp()
    day2_reset = day1_night + _until_tomorrow(day1_night)
    day2_morning = datetime(2026, 12, 1, 9, 0, 0).timestamp()
    day3_reset = day2_morning + _until_tomorrow(day2_morning)

    host = make_host(tmp_path / "host", None, decision_llm=FakeDecisionLLM())
    try:
        # Yesterday's lockout expired while _quota_out is still True -> today's timestamped denial advances it to Day 3.
        host.task_agents._note_quota(False, now=day1_night)
        assert host.task_agents._quota_out is True
        assert host.task_agents._quota_asked_again_at == pytest.approx(day2_reset, rel=0, abs=1.0)

        host.task_agents._note_quota(False, now=day2_morning)
        assert host.task_agents._quota_out is True
        assert host.task_agents._quota_asked_again_at == pytest.approx(day3_reset, rel=0, abs=1.0)

        # Late Day-1 refusal (even with asked_again=True) must not pull lockout back to Day-2.
        host.task_agents._note_quota(False, asked_again=True, now=day1_night)
        assert host.task_agents._quota_out is True
        assert host.task_agents._quota_asked_again_at == pytest.approx(day3_reset, rel=0, abs=1.0)

        # Allowed resets lockout and clears _quota_asked_again_at to 0.0.
        host.task_agents._note_quota(True)
        assert host.task_agents._quota_out is False
        assert host.task_agents._quota_asked_again_at == 0.0
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_cb_budget_rechecks_shared_free_quota_when_standing_over_returns_none(tmp_path):
    """If shared free quota runs out while standing_over() awaits the ledger and returns None,
    _cb_budget must recheck and stop a free primary or set deny_fallback=True for BYOK+free fallback."""
    from types import SimpleNamespace
    from nekopower.host.task_agents.types import _Session
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    quota_ok = {"value": True}

    async def quota_check(_cid: str) -> bool:
        return quota_ok["value"]

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_quota_check=quota_check,
    )
    stopped: list[str] = []

    async def spy_fail(cid: str, *_a: Any, **_kw: Any) -> None:
        stopped.append(f"fail:{cid}")

    async def spy_end_children(cid: str) -> None:
        stopped.append(f"end:{cid}")

    async def spy_close(sess: Any) -> None:
        stopped.append(f"close:{sess.session_id}")

    async def fake_usage_limit() -> int:
        return 100

    async def fake_get(cid: str) -> Any:
        return SimpleNamespace(id=cid, status="working", parent_id=None, usage_refused=0, wind_up_left=None)

    async def fake_standing_exhausts_quota(cid: str) -> Any:
        # Another task exhausts the shared daily free quota while this commission awaits the ledger.
        quota_ok["value"] = False
        return SimpleNamespace(root=cid, used=10, allowed=100, refused=False, wind_up_left=None)

    host.task_agents._fail = spy_fail
    host.task_agents._end_what_it_started = spy_end_children
    host.task_agents._close_session = spy_close
    host.task_agents._usage_limit = fake_usage_limit
    host.ledger.get = fake_get
    host.ledger.usage_standing = fake_standing_exhausts_quota
    try:
        # 1) Free primary stops immediately on post-standing_over recheck.
        sess_free = _Session(commission_id="comm-st-free", session_id="sess-st-free", free=True)
        host.task_agents._sessions["comm-st-free"] = sess_free
        host.task_agents._held_by["sess-st-free"] = "comm-st-free"

        verdict_free = await host.task_agents._cb_budget("sess-st-free", {})
        assert verdict_free == {"stop": True}
        assert stopped == ["fail:comm-st-free", "end:comm-st-free", "close:sess-st-free"]

        # 2) BYOK primary + free fallback returns deny_fallback=True on post-standing_over recheck.
        quota_ok["value"] = True
        host.task_agents._quota_out = False
        host.task_agents._quota_asked_again_at = 0.0
        stopped.clear()

        sess_byok = _Session(
            commission_id="comm-st-byok",
            session_id="sess-st-byok",
            free=False,
            fallback_free=True,
        )
        host.task_agents._sessions["comm-st-byok"] = sess_byok
        host.task_agents._held_by["sess-st-byok"] = "comm-st-byok"

        verdict_byok = await host.task_agents._cb_budget("sess-st-byok", {})
        assert verdict_byok == {"deny_fallback": True}
        assert stopped == []
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_in_turn_summary_exhausting_free_quota_rechecks_quota_only_before_main_request(tmp_path):
    """When an in-turn summary emits usage, _model_request must issue a quota_only budget recheck before the
    main request; host quota_only checks enforce shared free quota without mutating wind-up or asking the user."""
    from types import SimpleNamespace
    from nekopower.host.task_agents.types import _Session
    from nekopower.runtime.model import LLMClientProvider
    from nekopower.runtime.protocol import ModelConfig
    from nekopower.runtime.session import TaskAgentSession
    from nekopower.runtime.loop.messages import Usage
    from tests.unit.nekopower.fakes import Recorder, ScriptedLLM, finish as stop, make_spec, say, usage
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    # Part A: Host _cb_budget(..., {"quota_only": True}) never mutates wind-up / graceful_wind_up or asks user.
    quota_ok = {"value": False}

    async def quota_check(_cid: str) -> bool:
        return quota_ok["value"]

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_quota_check=quota_check,
    )
    stopped: list[str] = []
    ask_calls: list[str] = []

    async def spy_fail(cid: str, *_a: Any, **_kw: Any) -> None:
        stopped.append(f"fail:{cid}")

    async def spy_end_children(cid: str) -> None:
        stopped.append(f"end:{cid}")

    async def spy_close(sess: Any) -> None:
        stopped.append(f"close:{sess.session_id}")

    async def spy_ask(cid: str, *_a: Any, **_kw: Any) -> Any:
        ask_calls.append(cid)
        return SimpleNamespace(allow=False)

    host.task_agents._fail = spy_fail
    host.task_agents._end_what_it_started = spy_end_children
    host.task_agents._close_session = spy_close
    host.task_agents._permissions.ask_each_time = spy_ask
    try:
        # 1) Free primary with active wind_up_left and graceful_wind_up -> stops immediately, counters untouched.
        sess_free = _Session(commission_id="comm-qo-free", session_id="sess-qo-free", free=True)
        sess_free.wind_up_left = 2
        host.task_agents._sessions["comm-qo-free"] = sess_free
        host.task_agents._held_by["sess-qo-free"] = "comm-qo-free"
        host.task_agents._graceful_wind_up["comm-qo-free"] = (2, 0)

        verdict_free = await host.task_agents._cb_budget("sess-qo-free", {"quota_only": True})
        assert verdict_free == {"stop": True}
        assert stopped == ["fail:comm-qo-free", "end:comm-qo-free", "close:sess-qo-free"]
        assert sess_free.wind_up_left == 2
        assert host.task_agents._graceful_wind_up["comm-qo-free"] == (2, 0)
        assert ask_calls == []

        # 2) BYOK primary + free fallback -> sets deny_fallback=True, wind-up counters and user prompt untouched.
        host.task_agents._quota_out = False
        host.task_agents._quota_asked_again_at = 0.0
        stopped.clear()

        sess_byok = _Session(
            commission_id="comm-qo-byok",
            session_id="sess-qo-byok",
            free=False,
            fallback_free=True,
        )
        sess_byok.wind_up_left = 2
        host.task_agents._sessions["comm-qo-byok"] = sess_byok
        host.task_agents._held_by["sess-qo-byok"] = "comm-qo-byok"
        host.task_agents._graceful_wind_up["comm-qo-byok"] = (2, 0)

        verdict_byok = await host.task_agents._cb_budget("sess-qo-byok", {"quota_only": True})
        assert verdict_byok == {"deny_fallback": True}
        assert stopped == []
        assert sess_byok.wind_up_left == 2
        assert host.task_agents._graceful_wind_up["comm-qo-byok"] == (2, 0)
        assert ask_calls == []
    finally:
        await host.shutdown()

    # Part B: TaskAgentSession._model_request issues quota_only recheck ONLY when summary usage was emitted.
    class _BudgetHost:
        capabilities = frozenset({"budget"})

        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []
            self.quota_only_verdict: dict[str, Any] | None = None

        async def call(self, _session_id: str, op: str, payload: dict[str, Any]) -> Any:
            assert op == "budget"
            self.calls.append(dict(payload))
            if payload.get("quota_only"):
                return self.quota_only_verdict
            return None

    model_cfg = ModelConfig(
        model="primary-model",
        base_url="http://primary.test/v1",
        api_key="sk-primary",
        context_window=64_000,
        max_output_tokens=4_096,
        fallback_model=ModelConfig(
            model="fallback-model",
            base_url="http://fallback.test/v1",
            api_key="free-access",
            context_window=64_000,
            max_output_tokens=4_096,
        ),
    )
    rt_dir = tmp_path / "rt_qo"
    rt_dir.mkdir(parents=True, exist_ok=True)
    spec = make_spec(rt_dir, model=model_cfg)
    primary_llm = ScriptedLLM(
        [
            [say("Turn 1 ok."), usage(prompt=100, completion=10), stop()],
            [say("Turn 3 ok on primary."), usage(prompt=120, completion=15), stop()],
        ]
    )

    async def p_factory() -> ScriptedLLM:
        return primary_llm

    provider = LLMClientProvider(spec.model, client_factory=p_factory)
    budget_host = _BudgetHost()
    recorder = Recorder()
    session = await TaskAgentSession.open(spec, budget_host, recorder, model=provider)
    try:
        # 1) Normal turn without compaction/summary -> exactly one full budget call, zero quota_only calls.
        session.prompt("Normal turn")
        ended = await recorder.wait_ended()
        assert ended["reason"] == "completed"
        assert budget_host.calls == [{}]

        # 2) Free-primary turn where in-turn _fit emits summary usage and quota_only returns stop=True:
        #    must abort BEFORE sending the main stream_response (primary_llm.requests stays at 1).
        budget_host.calls.clear()
        budget_host.quota_only_verdict = {"stop": True}
        orig_fit = session._fit

        async def fit_emits_summary(*_a: Any, **_kw: Any) -> bool:
            # Arm _pending_budget_resumed right before the quota_only recheck to prove
            # quota_only=True never emits or clears notice:usage_resumed.
            session._pending_budget_resumed = True
            session._tell_summary_usage(Usage(input=2_000_000, output=500, total_tokens=2_000_500))
            return False

        session._fit = fit_emits_summary  # type: ignore[method-assign]
        try:
            mark = len(recorder.events)
            session.prompt("Turn 2 triggers summary exhaustion")
            ended2 = await recorder.wait_ended(start=mark)
            assert ended2["reason"] == "aborted"
            assert budget_host.calls == [{}, {"quota_only": True}]
            # Main model was NOT called for turn 2; only turn 1 consumed from primary_llm.
            assert len(primary_llm.requests) == 1
            assert session._pending_budget_resumed is True
            assert not any(
                getattr(m, "custom_type", None) == "notice:usage_resumed"
                for m in session.harness.message_list
            )

            # 3) BYOK+free fallback turn where in-turn summary exhausts free quota:
            #    quota_only returns deny_fallback=True, updating _fallback_quota_blocked BEFORE main call,
            #    and still does not consume or emit notice:usage_resumed on quota_only=True.
            session._pending_budget_resumed = False
            budget_host.calls.clear()
            budget_host.quota_only_verdict = {"deny_fallback": True}
            mark = len(recorder.events)
            session.prompt("Turn 3 BYOK primary proceeds with fallback blocked")
            ended3 = await recorder.wait_ended(start=mark)
            assert ended3["reason"] == "completed"
            assert budget_host.calls == [{}, {"quota_only": True}]
            assert session._fallback_quota_blocked is True
            assert session._pending_budget_resumed is True
            assert not any(
                getattr(m, "custom_type", None) == "notice:usage_resumed"
                for m in session.harness.message_list
            )
            assert len(primary_llm.requests) == 2
        finally:
            session._fit = orig_fit  # type: ignore[method-assign]
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_run_ephemeral_refreshes_free_quota_before_each_side_question(tmp_path):
    """_run_ephemeral must refresh quota_only before each side-question so BYOK+free fallback blocks
    subsequent free fallback after exhaustion while BYOK primary still succeeds, and a free primary
    aborts only the side-question without damaging main-turn state or wind-up counters."""
    from nekopower.host.task_agents.types import _Session
    from nekopower.runtime.model import LLMClientProvider
    from nekopower.runtime.protocol import ModelConfig
    from nekopower.runtime.session import TaskAgentSession
    from tests.unit.nekopower.fakes import Recorder, ScriptedLLM, finish as stop, make_spec, say, usage
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    class _HttpError(RuntimeError):
        def __init__(self, status_code: int, message: str) -> None:
            super().__init__(message)
            self.status_code = status_code

    # Part A: Consecutive ephemeral side-questions on BYOK primary + free fallback.
    quota_exhausted = {"value": False}
    budget_calls: list[dict[str, Any]] = []

    class _QuotaBridge:
        capabilities = frozenset({"budget"})

        async def call(self, _session_id: str, op: str, payload: dict[str, Any]) -> Any:
            assert op == "budget"
            budget_calls.append(dict(payload))
            if payload.get("quota_only") and quota_exhausted["value"]:
                return {"deny_fallback": True}
            return None

    model_cfg = ModelConfig(
        model="primary-model",
        base_url="http://primary.test/v1",
        api_key="sk-primary",
        context_window=64_000,
        max_output_tokens=4_096,
        fallback_model=ModelConfig(
            model="fallback-model",
            base_url="http://fallback.test/v1",
            api_key="free-access",
            context_window=64_000,
            max_output_tokens=4_096,
        ),
    )
    rt_dir = tmp_path / "rt_ephem_byok"
    rt_dir.mkdir(parents=True, exist_ok=True)
    spec = make_spec(rt_dir, model=model_cfg)
    primary_llm = ScriptedLLM(
        [
            # 1) Main turn succeeds on primary.
            [say("Main ready."), usage(prompt=50, completion=10), stop()],
            # 2) Ephemeral #1: primary fails 503 -> falls back to free fallback (exhausts free quota).
            [_HttpError(503, "Service Unavailable")],
            # 3) Ephemeral #2: primary fails 503 -> free fallback must now be BLOCKED.
            [_HttpError(503, "Service Unavailable")],
            # 4) Ephemeral #3: BYOK primary succeeds directly despite blocked free fallback.
            [say("BYOK primary answer."), usage(prompt=80, completion=20), stop()],
        ]
    )
    fallback_llm = ScriptedLLM(
        [
            [say("Fallback side answer #1."), usage(prompt=2_000_000, completion=50), stop()],
            [say("Should never be reached."), usage(prompt=100, completion=10), stop()],
        ]
    )

    async def p_factory() -> ScriptedLLM:
        return primary_llm

    async def f_factory() -> ScriptedLLM:
        return fallback_llm

    provider = LLMClientProvider(
        spec.model,
        client_factory=p_factory,
        fallback_client_factory=f_factory,
    )
    recorder = Recorder()
    session = await TaskAgentSession.open(spec, _QuotaBridge(), recorder, model=provider)
    try:
        session.prompt("Start")
        ended = await recorder.wait_ended()
        assert ended["reason"] == "completed"

        # Ephemeral #1 uses free fallback and exhausts daily free quota.
        mark = len(recorder.events)
        session.ask_ephemeral("ephem-1", "Side question 1?")
        ans1 = await recorder.wait_for(
            lambda e: e.get("type") == "ephemeral_answer" and e.get("ask_id") == "ephem-1",
            start=mark,
        )
        assert ans1["answer"] == "Fallback side answer #1."
        assert ans1.get("error") is None
        assert len(fallback_llm.requests) == 1
        # Simulate host processing Ephemeral #1's UsageEvent and exhausting daily free token quota.
        quota_exhausted["value"] = True

        # Ephemeral #2: pre-call quota_only refreshes _fallback_quota_blocked=True -> free fallback blocked.
        mark = len(recorder.events)
        session.ask_ephemeral("ephem-2", "Side question 2?")
        ans2 = await recorder.wait_for(
            lambda e: e.get("type") == "ephemeral_answer" and e.get("ask_id") == "ephem-2",
            start=mark,
        )
        assert ans2.get("error") is not None
        assert session._fallback_quota_blocked is True
        assert len(fallback_llm.requests) == 1

        # Ephemeral #3: BYOK primary still succeeds cleanly while free fallback remains blocked.
        mark = len(recorder.events)
        session.ask_ephemeral("ephem-3", "Side question 3?")
        ans3 = await recorder.wait_for(
            lambda e: e.get("type") == "ephemeral_answer" and e.get("ask_id") == "ephem-3",
            start=mark,
        )
        assert ans3["answer"] == "BYOK primary answer."
        assert ans3.get("error") is None
        assert len(fallback_llm.requests) == 1
        ephem_budget_calls = [c for c in budget_calls if c.get("ephemeral")]
        assert [c.get("ask_id") for c in ephem_budget_calls] == ["ephem-1", "ephem-2", "ephem-3"]
    finally:
        await session.close()

    # Part B: Free primary ephemeral stop aborts ONLY the side-question without killing the session or wind-up.
    class _StopBridge:
        capabilities = frozenset({"budget"})

        async def call(self, _session_id: str, op: str, payload: dict[str, Any]) -> Any:
            assert op == "budget"
            if payload.get("quota_only") and payload.get("ephemeral"):
                return {"stop": True}
            return None

    free_cfg = ModelConfig(
        model="free-agent-model",
        base_url="http://free.test/v1",
        api_key="free-access",
        context_window=64_000,
        max_output_tokens=4_096,
    )
    rt_free_dir = tmp_path / "rt_ephem_free"
    rt_free_dir.mkdir(parents=True, exist_ok=True)
    free_spec = make_spec(rt_free_dir, model=free_cfg)
    free_llm = ScriptedLLM([[say("Should not be called."), usage(prompt=10, completion=5), stop()]])

    async def free_factory() -> ScriptedLLM:
        return free_llm

    free_provider = LLMClientProvider(free_spec.model, client_factory=free_factory)
    free_recorder = Recorder()
    free_session = await TaskAgentSession.open(free_spec, _StopBridge(), free_recorder, model=free_provider)
    try:
        mark = len(free_recorder.events)
        free_session.ask_ephemeral("ephem-free-stop", "Should abort?")
        ans_free = await free_recorder.wait_for(
            lambda e: e.get("type") == "ephemeral_answer" and e.get("ask_id") == "ephem-free-stop",
            start=mark,
        )
        assert ans_free.get("error") == "stopped: free agent daily quota exceeded"
        assert len(free_llm.requests) == 0
    finally:
        await free_session.close()

    # Verify host _cb_budget(..., {"quota_only": True, "ephemeral": True}) returns {"stop": True}
    # WITHOUT failing/closing the free-primary session or decrementing wind_up_left.
    async def deny_quota(_cid: str) -> bool:
        return False

    host = make_host(
        tmp_path / "host_ephem",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_quota_check=deny_quota,
    )
    stopped_actions: list[str] = []

    async def spy_fail(cid: str, *_a: Any, **_kw: Any) -> None:
        stopped_actions.append(f"fail:{cid}")

    async def spy_close(sess: Any) -> None:
        stopped_actions.append(f"close:{sess.session_id}")

    host.task_agents._fail = spy_fail
    host.task_agents._close_session = spy_close
    try:
        sess_free = _Session(commission_id="comm-ephem-host", session_id="sess-ephem-host", free=True)
        sess_free.wind_up_left = 2
        host.task_agents._sessions["comm-ephem-host"] = sess_free
        host.task_agents._held_by["sess-ephem-host"] = "comm-ephem-host"

        verdict = await host.task_agents._cb_budget(
            "sess-ephem-host", {"quota_only": True, "ephemeral": True, "ask_id": "ask-unpaid"}
        )
        assert verdict == {"stop": True}
        assert stopped_actions == []
        assert sess_free.wind_up_left == 2
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_prepare_model_fallback_and_summarize_recheck_quota_before_every_summary_call(tmp_path):
    """_summarize must recheck quota_only before each summary call so fallback pre-compaction stops
    immediately after a summary exhausts free quota (without sending a second summary), while non-free
    BYOK sessions skip quota_only inside _summarize."""
    from nekopower.runtime.loop.messages import UserMessage
    from nekopower.runtime.model import LLMClientProvider
    from nekopower.runtime.protocol import ModelConfig
    from nekopower.runtime.session import TaskAgentSession
    from tests.unit.nekopower.fakes import Recorder, ScriptedLLM, finish as stop, make_spec, say, usage

    # Part A: BYOK primary + free fallback with smaller window enters _prepare_model_fallback.
    # Summary #1 exhausts free quota; a second _summarize attempt in the same preparation must be blocked.
    quota_exhausted = {"value": False}
    budget_calls: list[dict[str, Any]] = []

    class _FallbackQuotaBridge:
        capabilities = frozenset({"budget"})

        async def call(self, _session_id: str, op: str, payload: dict[str, Any]) -> Any:
            assert op == "budget"
            budget_calls.append(dict(payload))
            if payload.get("quota_only") and quota_exhausted["value"]:
                return {"deny_fallback": True}
            return None

    model_cfg = ModelConfig(
        model="primary-large",
        base_url="http://primary.test/v1",
        api_key="sk-primary",
        context_window=64_000,
        max_output_tokens=4_096,
        fallback_model=ModelConfig(
            model="fallback-small",
            base_url="http://fallback.test/v1",
            api_key="free-access",
            context_window=8_000,
            max_output_tokens=1_024,
        ),
    )
    rt_dir = tmp_path / "rt_fb_sum"
    rt_dir.mkdir(parents=True, exist_ok=True)
    spec = make_spec(rt_dir, model=model_cfg)
    primary_llm = ScriptedLLM([])
    fallback_llm = ScriptedLLM(
        [
            # Summary #1 succeeds on free fallback and exhausts free quota.
            [say("<summary>Partial checkpoint.</summary>"), usage(prompt=2_000_000, completion=100), stop()],
            # Summary #2 must NEVER be sent.
            [say("<summary>Should never run.</summary>"), usage(prompt=500, completion=50), stop()],
        ]
    )

    async def p_factory() -> ScriptedLLM:
        return primary_llm

    async def f_factory() -> ScriptedLLM:
        return fallback_llm

    provider = LLMClientProvider(
        spec.model,
        client_factory=p_factory,
        fallback_client_factory=f_factory,
    )
    recorder = Recorder()
    session = await TaskAgentSession.open(spec, _FallbackQuotaBridge(), recorder, model=provider)
    try:
        # Force _prepare_model_fallback to invoke two _fit() calls where each calls _summarize().
        fit_calls = 0

        async def two_pass_fit(*_a: Any, **_kw: Any) -> None:
            nonlocal fit_calls
            fit_calls += 1
            await session._summarize([UserMessage(content=f"chunk {fit_calls}")], max_tokens=256)
            # Simulate host settling Summary #1's usage and exhausting daily free quota immediately.
            quota_exhausted["value"] = True

        async def always_oversized() -> int:
            return 7_500

        session._fit = two_pass_fit  # type: ignore[method-assign]
        session._size = always_oversized  # type: ignore[method-assign]

        prep = await session._prepare_model_fallback(
            spec.model.fallback_model,
            reason="503",
            status_code=503,
        )
        assert prep.abort_reason is not None
        assert "free agent daily quota exceeded" in prep.abort_reason
        # Second _fit() entered _summarize(), which stopped BEFORE calling fallback_llm a second time.
        assert fit_calls == 2
        assert len(fallback_llm.requests) == 1
        assert len(budget_calls) == 2
        assert all(c == {"quota_only": True, "summary": True} for c in budget_calls)
    finally:
        await session.close()

    # Part B: Non-free BYOK-only session must NOT invoke quota_only budget calls inside _summarize().
    byok_budget_calls: list[dict[str, Any]] = []

    class _RecordingBridge:
        capabilities = frozenset({"budget"})

        async def call(self, _session_id: str, op: str, payload: dict[str, Any]) -> Any:
            byok_budget_calls.append(dict(payload))
            return None

    byok_cfg = ModelConfig(
        model="byok-only",
        base_url="http://byok.test/v1",
        api_key="sk-byok",
        context_window=64_000,
        max_output_tokens=4_096,
    )
    rt_byok_dir = tmp_path / "rt_byok_sum"
    rt_byok_dir.mkdir(parents=True, exist_ok=True)
    byok_spec = make_spec(rt_byok_dir, model=byok_cfg)
    byok_llm = ScriptedLLM([[say("<summary>BYOK summary.</summary>"), usage(prompt=100, completion=20), stop()]])

    async def byok_factory() -> ScriptedLLM:
        return byok_llm

    byok_provider = LLMClientProvider(byok_spec.model, client_factory=byok_factory)
    byok_session = await TaskAgentSession.open(byok_spec, _RecordingBridge(), Recorder(), model=byok_provider)
    try:
        summary_text, _u = await byok_session._summarize([UserMessage(content="hello")], max_tokens=256)
        assert summary_text == "<summary>BYOK summary.</summary>"
        assert byok_budget_calls == []
    finally:
        await byok_session.close()


@pytest.mark.asyncio
async def test_model_request_captures_summary_usage_emitted_during_initial_budget_wait(tmp_path):
    """If background precompute emits summary usage while _model_request awaits the initial full
    _budget_spent(signal), _model_request must keep the pre-budget baseline and run quota_only=True
    before calling the main model."""
    from nekopower.runtime.loop.messages import Usage
    from nekopower.runtime.model import LLMClientProvider
    from nekopower.runtime.protocol import ModelConfig
    from nekopower.runtime.session import TaskAgentSession
    from tests.unit.nekopower.fakes import Recorder, ScriptedLLM, finish as stop, make_spec, say, usage

    session_ref: dict[str, TaskAgentSession] = {}
    budget_calls: list[dict[str, Any]] = []

    class _RaceBudgetHost:
        capabilities = frozenset({"budget"})

        async def call(self, _session_id: str, op: str, payload: dict[str, Any]) -> Any:
            assert op == "budget"
            budget_calls.append(dict(payload))
            if not payload.get("quota_only"):
                # Background precompute emits summary usage while waiting on the initial budget check.
                session_ref["s"]._tell_summary_usage(Usage(input=2_000_000, output=100, total_tokens=2_000_100))
                return None
            return {"stop": True}

    free_cfg = ModelConfig(
        model="free-agent-model",
        base_url="http://free.test/v1",
        api_key="free-access",
        context_window=64_000,
        max_output_tokens=4_096,
    )
    rt_dir = tmp_path / "rt_race_budget"
    rt_dir.mkdir(parents=True, exist_ok=True)
    spec = make_spec(rt_dir, model=free_cfg)
    llm = ScriptedLLM([[say("Should not run."), usage(prompt=50, completion=10), stop()]])

    async def factory() -> ScriptedLLM:
        return llm

    provider = LLMClientProvider(spec.model, client_factory=factory)
    recorder = Recorder()
    session = await TaskAgentSession.open(spec, _RaceBudgetHost(), recorder, model=provider)
    session_ref["s"] = session
    try:
        session.prompt("Trigger race")
        ended = await recorder.wait_ended()
        assert ended["reason"] == "aborted"
        assert budget_calls == [{}, {"quota_only": True}]
        assert len(llm.requests) == 0
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_summary_quota_only_does_not_borrow_main_prepaid_requests(tmp_path):
    """Summary quota_only checks must enforce shared free quota even when prepaid_requests == 1:
    when prepaid_requests > 0, return deny_summary without closing the session; when prepaid_requests == 0,
    stop the session; main-turn checks continue honoring prepaid_requests == 1."""
    from nekopower.host.task_agents.types import _Session
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    async def deny_quota(_cid: str) -> bool:
        return False

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_quota_check=deny_quota,
    )
    stopped: list[str] = []

    async def spy_fail(cid: str, *_a: Any, **_kw: Any) -> None:
        stopped.append(f"fail:{cid}")

    async def spy_end_children(cid: str) -> None:
        stopped.append(f"end:{cid}")

    async def spy_close(sess: Any) -> None:
        stopped.append(f"close:{sess.session_id}")

    host.task_agents._fail = spy_fail
    host.task_agents._end_what_it_started = spy_end_children
    host.task_agents._close_session = spy_close
    try:
        sess = _Session(
            commission_id="comm-prepaid-sum",
            session_id="sess-prepaid-sum",
            free=True,
            prepaid_requests=1,
        )
        host.task_agents._sessions["comm-prepaid-sum"] = sess
        host.task_agents._held_by["sess-prepaid-sum"] = "comm-prepaid-sum"

        # 1) Main-turn quota_only still respects prepaid_requests == 1.
        verdict_main = await host.task_agents._cb_budget("sess-prepaid-sum", {"quota_only": True})
        assert verdict_main is None
        assert stopped == []

        # 2) Optional summary quota_only must NOT borrow prepaid_requests == 1, yet preserves the prepaid main session.
        verdict_sum_prepaid = await host.task_agents._cb_budget(
            "sess-prepaid-sum", {"quota_only": True, "summary": True}
        )
        assert verdict_sum_prepaid == {"deny_summary": True}
        assert stopped == []
        assert sess.prepaid_requests == 1

        # 3) Mandatory summary (summary_required=True) stops/fails with quota_run even when prepaid_requests == 1.
        verdict_sum_required = await host.task_agents._cb_budget(
            "sess-prepaid-sum", {"quota_only": True, "summary": True, "summary_required": True}
        )
        assert verdict_sum_required == {"stop": True}
        assert stopped == ["fail:comm-prepaid-sum", "end:comm-prepaid-sum", "close:sess-prepaid-sum"]
        assert sess.prepaid_requests == 1

        # 4) Unpaid session (prepaid_requests == 0): optional summary quota_only also stops and closes the session.
        stopped.clear()
        sess.prepaid_requests = 0
        verdict_sum_unpaid = await host.task_agents._cb_budget(
            "sess-prepaid-sum", {"quota_only": True, "summary": True}
        )
        assert verdict_sum_unpaid == {"stop": True}
        assert stopped == ["fail:comm-prepaid-sum", "end:comm-prepaid-sum", "close:sess-prepaid-sum"]
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_prepaid_main_request_skips_optional_summary_when_quota_denied_but_aborts_hard_overflow(tmp_path):
    """When host returns deny_summary (prepaid 500th main request), runtime skips optional soft summary
    and background precompute so the prepaid main request proceeds, but aborts on hard window overflow
    or full session stop."""
    from unittest.mock import patch
    from nekopower.runtime.loop.messages import UserMessage
    from nekopower.runtime.model import LLMClientProvider
    from nekopower.runtime.protocol import ModelConfig
    from nekopower.runtime.session import TaskAgentSession
    from tests.unit.nekopower.fakes import Recorder, ScriptedLLM, finish as stop, make_spec, say, usage

    summary_verdict: dict[str, Any] = {"deny_summary": True}
    required_summary_verdict: dict[str, Any] | None = {"stop": True}
    budget_calls: list[dict[str, Any]] = []

    class _PrepaidBridge:
        capabilities = frozenset({"budget"})

        async def call(self, _session_id: str, op: str, payload: dict[str, Any]) -> Any:
            assert op == "budget"
            budget_calls.append(dict(payload))
            if payload.get("summary_required"):
                return None if required_summary_verdict is None else dict(required_summary_verdict)
            if payload.get("summary"):
                return dict(summary_verdict)
            return None

    free_cfg = ModelConfig(
        model="free-agent-model",
        base_url="http://free.test/v1",
        api_key="free-access",
        context_window=64_000,
        max_output_tokens=4_096,
    )
    rt_dir = tmp_path / "rt_prepaid_skip"
    rt_dir.mkdir(parents=True, exist_ok=True)
    spec = make_spec(rt_dir, model=free_cfg)
    llm = ScriptedLLM(
        [
            # 1) Prepaid main turn after optional summary skip.
            [say("Prepaid main turn succeeded."), usage(prompt=56_000, completion=30), stop()],
            # 2) Mandatory summary after midnight quota recovery (sub-case 5).
            [say("## Goal\nCompacted after recovery."), usage(prompt=20_000, completion=80), stop()],
            # 3) Main turn succeeding after recovered mandatory summary (sub-case 5).
            [say("Main turn succeeded after recovered summary."), usage(prompt=18_000, completion=25), stop()],
        ]
    )

    async def factory() -> ScriptedLLM:
        return llm

    provider = LLMClientProvider(spec.model, client_factory=factory)
    recorder = Recorder()
    session = await TaskAgentSession.open(spec, _PrepaidBridge(), recorder, model=provider)
    try:
        current_size = {"tokens": 56_000}

        async def fake_size() -> int:
            return current_size["tokens"]

        async def fake_fit(*, force: bool = False) -> None:
            del force
            await session._summarize(
                [UserMessage(content="soft compaction chunk")],
                max_tokens=256,
            )
            current_size["tokens"] = 18_000

        session._size = fake_size  # type: ignore[method-assign]
        session._fit = fake_fit  # type: ignore[method-assign]

        # 1) Soft compaction (56_000 <= 64_000 - 4_096 = 59_904): summary skipped, prepaid main request proceeds.
        session.prompt("Prepaid 500th turn")
        ended1 = await recorder.wait_ended()
        assert ended1["reason"] == "completed"
        assert len(llm.requests) == 1
        assert budget_calls == [{}, {"quota_only": True, "summary": True}]

        # 2) Background precompute sidecar also skips cleanly on deny_summary without raising.
        budget_calls.clear()

        async def fake_precompute(_self: Any, *_a: Any, **_kw: Any) -> Any:
            await session._summarize([UserMessage(content="precompute chunk")], max_tokens=256)
            return None

        with patch.object(type(session.context), "precompute", fake_precompute):
            await session._run_precompute_sidecar()
        assert budget_calls == [{"quota_only": True, "summary": True}]
        assert len(llm.requests) == 1

        # 3) Hard window overflow (62_000 > 59_904) while still exhausted: retries _fit with
        #    summary_required=True so host fails commission with quota_run and returns stop.
        budget_calls.clear()
        current_size["tokens"] = 62_000
        mark = len(recorder.events)
        session.prompt("Hard overflow turn")
        ended2 = await recorder.wait_ended(start=mark)
        assert ended2["reason"] == "aborted"
        assert len(llm.requests) == 1
        assert budget_calls == [
            {},
            {"quota_only": True, "summary": True},
            {"quota_only": True, "summary": True, "summary_required": True},
        ]

        # 4) Unpaid full stop ({"stop": True}): aborts immediately even when size fits hard window (no second RPC).
        budget_calls.clear()
        current_size["tokens"] = 10_000
        summary_verdict.clear()
        summary_verdict["stop"] = True
        mark = len(recorder.events)
        session.prompt("Unpaid stop turn")
        ended3 = await recorder.wait_ended(start=mark)
        assert ended3["reason"] == "aborted"
        assert len(llm.requests) == 1
        assert budget_calls == [{}, {"quota_only": True, "summary": True}]

        # 5) Hard window overflow where optional summary gets deny_summary, then quota recovers before
        #    the escalated summary_required=True retry (host returns None): mandatory summary runs,
        #    compacts, and the prepaid main turn succeeds instead of discarding the verdict and aborting.
        budget_calls.clear()
        current_size["tokens"] = 62_000
        summary_verdict.clear()
        summary_verdict["deny_summary"] = True
        required_summary_verdict = None
        mark = len(recorder.events)
        session.prompt("Hard overflow with midnight recovery")
        ended4 = await recorder.wait_ended(start=mark)
        assert ended4["reason"] == "completed"
        assert len(llm.requests) == 3
        assert budget_calls == [
            {},
            {"quota_only": True, "summary": True},
            {"quota_only": True, "summary": True, "summary_required": True},
            {"quota_only": True},
        ]
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_ask_ephemeral_guards_caught_up_close_midnight_recovery_and_meter_oserror(tmp_path):
    """ask_ephemeral must recheck host shutdown/session ownership after _caught_up() before metering,
    honor _quota_asked_again_at recovery across midnight, never synthesize quota-clear or prepaid markers
    when _meter raises OSError, and never let unpaid ephemeral borrow main prepaid_requests."""
    from datetime import datetime
    from nekopower.host.service import HostShuttingDown
    from nekopower.host.runtimes import RUNTIME_BUILTIN
    from nekopower.host.task_agents.types import _Session, _until_tomorrow
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    day1_night = datetime(2026, 11, 30, 23, 59, 59).timestamp()
    day2_reset = day1_night + _until_tomorrow(day1_night)
    day2_morning = day2_reset + 60.0

    clock_state = {"now": day1_night}
    quota_ok = {"value": True}
    meter_calls: list[str] = []
    quota_check_calls: list[str] = []
    meter_mode = {"mode": "allow"}

    async def scripted_meter(cid: str) -> bool:
        meter_calls.append(cid)
        if meter_mode["mode"] == "oserror":
            raise OSError("disk locked")
        return meter_mode["mode"] == "allow"

    async def scripted_quota_check(cid: str) -> bool:
        quota_check_calls.append(cid)
        return quota_ok["value"]

    class _FakeRuntime:
        def __init__(self, manager: Any) -> None:
            self._manager = manager
            self.dispatched: list[tuple[str, str, str]] = []
            self.prepaid_snapshot: list[bool] = []
            self.model_calls: list[str] = []

        async def ask_ephemeral(self, sid: str, ask_id: str, question: str) -> None:
            self.dispatched.append((sid, ask_id, question))
            self.prepaid_snapshot.append(ask_id in self._manager._prepaid_ephemeral_asks)
            verdict = await self._manager._cb_budget(
                sid, {"quota_only": True, "ephemeral": True, "ask_id": ask_id}
            )
            fut = self._manager._ephemeral_waiters.get(ask_id)
            if fut is not None and not fut.done():
                if isinstance(verdict, dict) and verdict.get("stop"):
                    fut.set_result(
                        {
                            "answer": "",
                            "needs_disk": False,
                            "cancelled": False,
                            "error": "stopped: free agent daily quota exceeded",
                        }
                    )
                else:
                    self.model_calls.append(ask_id)
                    fut.set_result({"answer": "ok", "needs_disk": False, "cancelled": False, "error": None})

        async def cancel_ephemeral(self, _sid: str, _ask_id: str) -> None:
            return None

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_meter=scripted_meter,
        task_agent_quota_check=scripted_quota_check,
    )
    host.ledger._clock = lambda: clock_state["now"]
    fake_rt = _FakeRuntime(host.task_agents)
    host.task_agents._runtime_of = lambda _s: fake_rt  # type: ignore[method-assign]
    stopped_actions: list[str] = []

    async def spy_fail(cid: str, *_a: Any, **_kw: Any) -> None:
        stopped_actions.append(f"fail:{cid}")

    async def spy_close(sess: Any) -> None:
        stopped_actions.append(f"close:{sess.session_id}")

    async def fake_usage_limit() -> int:
        return 0

    host.task_agents._fail = spy_fail
    host.task_agents._close_session = spy_close
    host.task_agents._usage_limit = fake_usage_limit
    orig_caught_up = host.task_agents._caught_up
    try:
        # 1) PRRT_kwDOPD8VW869w71d: session closes during _caught_up() -> LookupError BEFORE _meter is called.
        sess_close = _Session(
            commission_id="comm-cu-close",
            session_id="sess-cu-close",
            free=True,
            runtime_name=RUNTIME_BUILTIN,
        )
        host.task_agents._sessions["comm-cu-close"] = sess_close
        host.task_agents._held_by["sess-cu-close"] = "comm-cu-close"

        async def caught_up_closes_session() -> None:
            sess_close.closing = True

        host.task_agents._caught_up = caught_up_closes_session  # type: ignore[method-assign]
        with pytest.raises(LookupError, match="no active session"):
            await host.task_agents.ask_ephemeral("comm-cu-close", "status?")
        assert meter_calls == []

        # Also verify host shutdown during _caught_up() raises HostShuttingDown BEFORE _meter is called.
        sess_shut = _Session(
            commission_id="comm-cu-shut",
            session_id="sess-cu-shut",
            free=True,
            runtime_name=RUNTIME_BUILTIN,
        )
        host.task_agents._sessions["comm-cu-shut"] = sess_shut
        host.task_agents._held_by["sess-cu-shut"] = "comm-cu-shut"

        async def caught_up_shuts_down() -> None:
            host.task_agents._closed = True

        host.task_agents._caught_up = caught_up_shuts_down  # type: ignore[method-assign]
        with pytest.raises(HostShuttingDown):
            await host.task_agents.ask_ephemeral("comm-cu-shut", "status?")
        assert meter_calls == []
        host.task_agents._closed = False
        host.task_agents._caught_up = orig_caught_up  # type: ignore[method-assign]

        # 2) PRRT_kwDOPD8VW869w71l: _quota_out respects _quota_asked_again_at across midnight.
        sess_mid = _Session(
            commission_id="comm-eph-mid",
            session_id="sess-eph-mid",
            free=True,
            runtime_name=RUNTIME_BUILTIN,
        )
        host.task_agents._sessions["comm-eph-mid"] = sess_mid
        host.task_agents._held_by["sess-eph-mid"] = "comm-eph-mid"
        host.task_agents._note_quota(False, now=day1_night)
        assert host.task_agents._quota_out is True

        # Still before Day-2 reset -> rejected immediately without calling _quota_check or _meter.
        with pytest.raises(RuntimeError, match="quota"):
            await host.task_agents.ask_ephemeral("comm-eph-mid", "still locked?")
        assert quota_check_calls == []
        assert meter_calls == []

        # Past Day-2 reset -> re-probes _quota_check, recovers, calls _meter, marks prepaid,
        # _cb_budget consumes prepaid marker before calling model, and succeeds.
        clock_state["now"] = day2_morning
        quota_ok["value"] = True
        meter_mode["mode"] = "allow"
        res = await host.task_agents.ask_ephemeral("comm-eph-mid", "recovered?")
        assert res["answer"] == "ok"
        assert quota_check_calls == ["comm-eph-mid"]
        assert meter_calls == ["comm-eph-mid"]
        assert host.task_agents._quota_out is False
        assert fake_rt.prepaid_snapshot == [True]
        assert len(fake_rt.model_calls) == 1
        assert host.task_agents._prepaid_ephemeral_asks == set()

        # 3a) PRRT_kwDOPD8VW869w71q: _meter OSError with no _quota_check fails open WITHOUT prepaid marker
        #     or synthetic _note_quota(True) clearing _quota_out.
        meter_calls.clear()
        quota_check_calls.clear()
        fake_rt.dispatched.clear()
        fake_rt.prepaid_snapshot.clear()
        fake_rt.model_calls.clear()
        meter_mode["mode"] = "oserror"
        saved_qc = host.task_agents._quota_check
        host.task_agents._quota_check = None
        host.task_agents._quota_out = True
        host.task_agents._quota_asked_again_at = day2_reset
        res_err = await host.task_agents.ask_ephemeral("comm-eph-mid", "meter os error?")
        assert res_err["answer"] == "ok"
        assert meter_calls == ["comm-eph-mid"]
        assert fake_rt.prepaid_snapshot == [False]
        assert len(fake_rt.model_calls) == 1
        assert host.task_agents._quota_out is True

        # 3b) PRRT_kwDOPD8VW869xbSX + PRRT_kwDOPD8VW869xbSn: main session STILL has prepaid_requests == 1
        #     and ephemeral _meter raises OSError while _quota_check is exhausted -> _cb_budget runs BEFORE
        #     the model call, does NOT borrow main prepaid_requests, blocks ONLY the side-question (model not
        #     called), and leaves the main session alive with prepaid_requests == 1.
        host.task_agents._quota_check = saved_qc
        quota_ok["value"] = False
        host.task_agents._quota_out = False
        host.task_agents._quota_asked_again_at = 0.0
        sess_mid.prepaid_requests = 1
        meter_calls.clear()
        quota_check_calls.clear()
        fake_rt.dispatched.clear()
        fake_rt.prepaid_snapshot.clear()
        fake_rt.model_calls.clear()
        stopped_actions.clear()

        res_blocked = await host.task_agents.ask_ephemeral("comm-eph-mid", "unpaid with main prepaid?")
        assert res_blocked["error"] == "stopped: free agent daily quota exceeded"
        assert meter_calls == ["comm-eph-mid"]
        assert fake_rt.prepaid_snapshot == [False]
        assert fake_rt.model_calls == []
        assert quota_check_calls == ["comm-eph-mid"]
        assert stopped_actions == []
        assert sess_mid.closing is False
        assert sess_mid.prepaid_requests == 1
    finally:
        host.task_agents._closed = False
        host.task_agents._caught_up = orig_caught_up  # type: ignore[method-assign]
        await host.shutdown()


@pytest.mark.asyncio
async def test_service_session_enforces_shared_free_quota_in_cb_budget_and_event_pump(tmp_path):
    """Service sessions (idle compaction / model-switch pre-compaction) must record usage directly on
    the event pump (so _caught_up sees settled tokens) and enforce shared free quota in _cb_budget:
    honoring 1 prepaid summary from _charge(), stopping subsequent free retries when exhausted,
    denying free fallback on BYOK service sessions, stopping if torn down mid-_caught_up, and
    cleaning up _service_free/_service_prepaid on _end_service."""
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    quota_state = {"input": 0, "output": 0, "limit_input": 2_000_000, "limit_output": 1_000_000}
    token_meter_calls: list[tuple[str, int, int]] = []
    quota_check_calls: list[str] = []

    async def fake_token_meter(usage_key: str, input_tokens: int, output_tokens: int) -> bool:
        token_meter_calls.append((usage_key, input_tokens, output_tokens))
        quota_state["input"] += input_tokens
        quota_state["output"] += output_tokens
        return (
            quota_state["input"] < quota_state["limit_input"]
            and quota_state["output"] < quota_state["limit_output"]
        )

    async def fake_quota_check(usage_key: str) -> bool:
        quota_check_calls.append(usage_key)
        return (
            quota_state["input"] < quota_state["limit_input"]
            and quota_state["output"] < quota_state["limit_output"]
        )

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_token_meter=fake_token_meter,
        task_agent_quota_check=fake_quota_check,
    )
    mgr = host.task_agents
    if mgr._pump is None:
        mgr._pump = asyncio.ensure_future(mgr._pump_events())
    try:
        # 1) Free-primary service session with 1 prepaid summary from _charge().
        sid_free = "svc-free-1"
        events_free: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        mgr._service[sid_free] = events_free
        mgr._service_free[sid_free] = (True, False, "comm-svc-free")
        mgr._service_prepaid[sid_free] = 1

        # 1st summary consumes prepaid allowance even if request/token quota is tight.
        verdict1 = await mgr._cb_budget(sid_free, {"quota_only": True, "summary": True})
        assert verdict1 is None
        assert mgr._service_prepaid[sid_free] == 0
        assert quota_check_calls == []

        # Pump receives 1st summary's usage event that exhausts daily input tokens.
        await mgr._events.put(
            {
                "type": "usage",
                "session_id": sid_free,
                "summary": True,
                "input": 2_000_000,
                "output": 500,
                "cache_read": 0,
                "cache_write": 0,
            }
        )
        # 2nd summary calls _cb_budget -> awaits _caught_up() so pump records usage first,
        # then blocks with {"stop": True}.
        verdict2 = await mgr._cb_budget(sid_free, {"quota_only": True, "summary": True})
        assert verdict2 == {"stop": True}
        assert token_meter_calls == [("comm-svc-free", 2_000_000, 500)]
        assert events_free.empty()
        assert mgr._quota_out is True

        # 2) BYOK-primary + free-fallback service session: allows primary, denies free fallback,
        #    meters ONLY fallback usage (fallback=True) and ignores primary BYOK usage (fallback=False).
        sid_fb = "svc-byok-fb"
        events_fb: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        mgr._service[sid_fb] = events_fb
        mgr._service_free[sid_fb] = (False, True, "comm-svc-fb")
        verdict_fb = await mgr._cb_budget(sid_fb, {"quota_only": True, "summary": True})
        assert verdict_fb == {"deny_fallback": True}

        await mgr._events.put(
            {
                "type": "usage",
                "session_id": sid_fb,
                "summary": True,
                "fallback": False,
                "input": 10_000,
                "output": 200,
                "cache_read": 0,
                "cache_write": 0,
            }
        )
        await mgr._events.put(
            {
                "type": "usage",
                "session_id": sid_fb,
                "summary": True,
                "fallback": True,
                "input": 1_200,
                "output": 80,
                "cache_read": 0,
                "cache_write": 0,
            }
        )
        await mgr._caught_up()
        assert token_meter_calls == [
            ("comm-svc-free", 2_000_000, 500),
            ("comm-svc-fb", 1_200, 80),
        ]
        assert events_fb.empty()

        # 3) Service session torn down while awaiting _caught_up() stops immediately.
        sid_closing = "svc-closing"
        mgr._service[sid_closing] = asyncio.Queue()
        mgr._service_free[sid_closing] = (True, False, "comm-svc-closing")
        orig_cu = mgr._caught_up

        async def close_during_cu() -> None:
            mgr._service_free.pop(sid_closing, None)

        mgr._caught_up = close_during_cu  # type: ignore[method-assign]
        try:
            assert await mgr._cb_budget(sid_closing, {"quota_only": True, "summary": True}) == {"stop": True}
        finally:
            mgr._caught_up = orig_cu  # type: ignore[method-assign]
            mgr._service.pop(sid_closing, None)

        # 4) _end_service cleans up _service, _service_free, and _service_prepaid.
        class _ClosingRuntime:
            async def close(self, sid: str) -> None:
                events_free.put_nowait({"type": "ended", "session_id": sid, "reason": "closed"})

        await mgr._end_service(sid_free, _ClosingRuntime(), events_free, True, free=True, usage_key="comm-svc-free")
        assert sid_free not in mgr._service
        assert sid_free not in mgr._service_free
        assert sid_free not in mgr._service_prepaid
        mgr._service.pop(sid_fb, None)
        mgr._service_free.pop(sid_fb, None)
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_pending_monitor_notices_deferred_when_optional_summary_denied_and_would_overflow_hard_window(tmp_path):
    """When optional summary is denied (prepaid main request) and pending admitted monitor notices
    would push the conversation past the hard context window, runtime defers those monitor notices
    so the prepaid main request succeeds; when they fit inside the hard window, it delivers them."""
    from nekopower.runtime.loop.messages import CustomMessage, UserMessage
    from nekopower.runtime.model import LLMClientProvider
    from nekopower.runtime.protocol import ModelConfig
    from nekopower.runtime.session import TaskAgentSession
    from nekopower.runtime.tools.monitor import PendingMonitorNotice
    from tests.unit.nekopower.fakes import Recorder, ScriptedLLM, finish as stop, make_spec, say, usage

    class _MonitorDeferBridge:
        capabilities = frozenset({"budget", "execution_action"})

        async def call(self, _session_id: str, op: str, payload: dict[str, Any]) -> Any:
            if op == "budget":
                if payload.get("summary_required"):
                    return {"stop": True}
                if payload.get("summary"):
                    return {"deny_summary": True}
                return None
            if op == "execution_action":
                return {"allow": True}
            return None

    free_cfg = ModelConfig(
        model="free-agent-model",
        base_url="http://free.test/v1",
        api_key="free-access",
        context_window=64_000,
        max_output_tokens=4_096,
    )
    rt_dir = tmp_path / "rt_monitor_defer"
    rt_dir.mkdir(parents=True, exist_ok=True)
    spec = make_spec(rt_dir, model=free_cfg)
    llm = ScriptedLLM(
        [
            [say("Turn 1 succeeded with monitor deferred."), usage(prompt=56_000, completion=20), stop()],
            [say("Turn 2 succeeded with small monitor delivered."), usage(prompt=56_100, completion=20), stop()],
        ]
    )

    async def factory() -> ScriptedLLM:
        return llm

    provider = LLMClientProvider(spec.model, client_factory=factory)
    recorder = Recorder()
    session = await TaskAgentSession.open(spec, _MonitorDeferBridge(), recorder, model=provider)
    try:
        # Base conversation (56_000) fits hard window (64_000 - 4_096 = 59_904).
        async def fake_size() -> int:
            return 56_000

        async def fake_fit(*, force: bool = False, reserve_tokens: int = 0) -> None:
            del force, reserve_tokens
            await session._summarize(
                [UserMessage(content="monitor overflow compaction chunk")],
                max_tokens=256,
            )

        session._size = fake_size  # type: ignore[method-assign]
        session._fit = fake_fit  # type: ignore[method-assign]

        # A) Large pending monitor notice (> 4_000 tokens: 56_000 + monitor_tokens > 59_904) -> deferred!
        large_notice = PendingMonitorNotice(
            handle=CustomMessage(custom_type="notice:pending_monitor", content="Monitor mon-big update.", display=False),
            monitor_id="mon-big",
            origin="receipt-mon-big",
            text="monitor output " + (" ".join(f"line_{i}_payload_entry" for i in range(1_200))),
            admitted=True,
        )
        session.monitors.pending_notices.append(large_notice)
        assert session._pending_monitor_notice_tokens() > 4_000

        session.prompt("Prepaid turn with large monitor notice")
        ended1 = await recorder.wait_ended()
        assert ended1["reason"] == "completed"
        assert len(llm.requests) == 1
        assert large_notice in session.monitors.pending_notices
        delivered_monitors_1 = [
            m for m in session.harness.message_list if isinstance(m, CustomMessage) and m.custom_type == "notice:monitor"
        ]
        assert delivered_monitors_1 == []

        # B) Small pending monitor notice (~30 tokens: 56_000 + ~30 <= 59_904) -> delivered normally!
        session.monitors.pending_notices.clear()
        small_notice = PendingMonitorNotice(
            handle=CustomMessage(custom_type="notice:pending_monitor", content="Monitor mon-small update.", display=False),
            monitor_id="mon-small",
            origin="receipt-mon-small",
            text="monitor mon-small output: build passed",
            admitted=True,
        )
        session.monitors.pending_notices.append(small_notice)
        assert 0 < session._pending_monitor_notice_tokens() < 500

        mark = len(recorder.events)
        session.prompt("Prepaid turn with small monitor notice")
        ended2 = await recorder.wait_ended(start=mark)
        assert ended2["reason"] == "completed"
        assert len(llm.requests) == 2
        assert small_notice not in session.monitors.pending_notices
        delivered_monitors_2 = [
            m for m in session.harness.message_list if isinstance(m, CustomMessage) and m.custom_type == "notice:monitor"
        ]
        assert len(delivered_monitors_2) == 1
        assert "build passed" in str(delivered_monitors_2[0].content)
    finally:
        await session.close()


@pytest.mark.asyncio
async def test_model_switch_precompact_service_dispatch_prioritizes_service_free_over_held_commission_session(tmp_path):
    """During model-switch pre-compaction, _held_by and _sessions already point at the commission's
    NEW model while _service/_service_free/_service_prepaid describe the PREVIOUS model's active
    service session. Both _cb_budget and _handle_event must dispatch via _service/_service_free first:
    (1) old free -> new BYOK: first summary's usage is metered as free on the pump and exhausts quota,
        blocking the second summary with {"stop": True} without failing/closing the BYOK commission;
    (2) old free -> new free with _service_prepaid=1 and session.prepaid_requests=0: the prepaid 500th
        first summary succeeds instead of being falsely rejected, and the second summary returns {"stop": True};
    (3) old BYOK -> new free with exhausted quota: the BYOK pre-compaction summary is not blocked."""
    from nekopower.host.task_agents.types import _Session
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    quota_state = {"input": 0, "output": 0, "limit_input": 2_000_000, "limit_output": 1_000_000, "exhausted": False}
    token_meter_calls: list[tuple[str, int, int]] = []
    quota_check_calls: list[str] = []

    async def fake_token_meter(usage_key: str, input_tokens: int, output_tokens: int) -> bool:
        token_meter_calls.append((usage_key, input_tokens, output_tokens))
        quota_state["input"] += input_tokens
        quota_state["output"] += output_tokens
        if (
            quota_state["input"] >= quota_state["limit_input"]
            or quota_state["output"] >= quota_state["limit_output"]
        ):
            quota_state["exhausted"] = True
        return not quota_state["exhausted"]

    async def fake_quota_check(usage_key: str) -> bool:
        quota_check_calls.append(usage_key)
        return not quota_state["exhausted"]

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_token_meter=fake_token_meter,
        task_agent_quota_check=fake_quota_check,
    )
    mgr = host.task_agents
    if mgr._pump is None:
        mgr._pump = asyncio.ensure_future(mgr._pump_events())
    stopped_actions: list[str] = []

    async def spy_fail(cid: str, *_a: Any, **_kw: Any) -> None:
        stopped_actions.append(f"fail:{cid}")

    async def spy_close(sess: Any) -> None:
        stopped_actions.append(f"close:{sess.session_id}")

    mgr._fail = spy_fail
    mgr._close_session = spy_close
    try:
        # Scenario 1: Old model FREE -> New model BYOK (commission already in _held_by & _sessions).
        sid1 = "sess-switch-free-to-byok"
        cid1 = "comm-switch-free-to-byok"
        new_byok_sess = _Session(commission_id=cid1, session_id=sid1, free=False, prepaid_requests=0)
        mgr._sessions[cid1] = new_byok_sess
        mgr._held_by[sid1] = cid1
        events1: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        mgr._service[sid1] = events1
        mgr._service_free[sid1] = (True, False, cid1)
        mgr._service_prepaid[sid1] = 1

        # 1st pre-compact summary consumes _service_prepaid and proceeds.
        v1 = await mgr._cb_budget(sid1, {"quota_only": True, "summary": True})
        assert v1 is None
        assert mgr._service_prepaid[sid1] == 0

        # Usage event arrives on pump: must use _service_free (True), NOT new_byok_sess.free (False).
        await mgr._events.put(
            {
                "type": "usage",
                "session_id": sid1,
                "summary": True,
                "input": 2_000_000,
                "output": 400,
                "cache_read": 0,
                "cache_write": 0,
            }
        )
        # 2nd pre-compact summary sees settled usage on pump and stops pre-compaction, leaving BYOK session intact.
        v2 = await mgr._cb_budget(sid1, {"quota_only": True, "summary": True})
        assert v2 == {"stop": True}
        assert token_meter_calls == [(cid1, 2_000_000, 400)]
        assert events1.empty()
        assert stopped_actions == []
        assert new_byok_sess.closing is False
        mgr._service.pop(sid1, None)
        mgr._service_free.pop(sid1, None)
        mgr._service_prepaid.pop(sid1, None)

        # Scenario 2: Old model FREE -> New model FREE, quota just hit 500th request in _charge():
        # _service_prepaid == 1 while commission _Session.prepaid_requests == 0 and quota is now exhausted.
        quota_state["exhausted"] = True
        quota_check_calls.clear()
        sid2 = "sess-switch-free-to-free"
        cid2 = "comm-switch-free-to-free"
        new_free_sess = _Session(commission_id=cid2, session_id=sid2, free=True, prepaid_requests=0)
        mgr._sessions[cid2] = new_free_sess
        mgr._held_by[sid2] = cid2
        events2: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        mgr._service[sid2] = events2
        mgr._service_free[sid2] = (True, False, cid2)
        mgr._service_prepaid[sid2] = 1

        # 1st prepaid summary MUST be allowed (consuming _service_prepaid, NOT rejected by session.prepaid_requests==0).
        v3 = await mgr._cb_budget(sid2, {"quota_only": True, "summary": True})
        assert v3 is None
        assert mgr._service_prepaid[sid2] == 0
        assert quota_check_calls == []
        assert stopped_actions == []

        # 2nd summary now hits shared quota and stops with {"stop": True} (still not failing the outer session).
        v4 = await mgr._cb_budget(sid2, {"quota_only": True, "summary": True})
        assert v4 == {"stop": True}
        assert stopped_actions == []
        assert new_free_sess.closing is False
        mgr._service.pop(sid2, None)
        mgr._service_free.pop(sid2, None)
        mgr._service_prepaid.pop(sid2, None)

        # Scenario 3: Old model BYOK -> New model FREE with exhausted quota: BYOK pre-compaction is NOT blocked.
        sid3 = "sess-switch-byok-to-free"
        cid3 = "comm-switch-byok-to-free"
        new_free_sess3 = _Session(commission_id=cid3, session_id=sid3, free=True, prepaid_requests=0)
        mgr._sessions[cid3] = new_free_sess3
        mgr._held_by[sid3] = cid3
        mgr._service[sid3] = asyncio.Queue()
        mgr._service_free[sid3] = (False, False, cid3)
        v5 = await mgr._cb_budget(sid3, {"quota_only": True, "summary": True})
        assert v5 is None
        assert stopped_actions == []
        mgr._service.pop(sid3, None)
        mgr._service_free.pop(sid3, None)
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_fit_required_contextvar_isolates_concurrent_background_precompute_summarize(tmp_path):
    """Foreground _fit_required() must propagate summary_required via ContextVar so a concurrently
    interleaved background _run_precompute_sidecar() task still sends optional summary_required=False
    (skipping on deny_summary) while foreground _fit_required() sends summary_required=True."""
    from unittest.mock import patch
    from nekopower.runtime.loop.messages import UserMessage
    from nekopower.runtime.model import LLMClientProvider
    from nekopower.runtime.protocol import ModelConfig
    from nekopower.runtime.session import _SUMMARY_REQUIRED, TaskAgentSession, _SummaryQuotaStopped
    from tests.unit.nekopower.fakes import Recorder, ScriptedLLM, make_spec

    budget_calls: list[dict[str, Any]] = []

    class _IsolationBridge:
        capabilities = frozenset({"budget"})

        async def call(self, _session_id: str, op: str, payload: dict[str, Any]) -> Any:
            assert op == "budget"
            budget_calls.append(dict(payload))
            if payload.get("summary_required"):
                return {"stop": True}
            if payload.get("summary"):
                return {"deny_summary": True}
            return None

    free_cfg = ModelConfig(
        model="free-agent-model",
        base_url="http://free.test/v1",
        api_key="free-access",
        context_window=64_000,
        max_output_tokens=4_096,
    )
    rt_dir = tmp_path / "rt_ctxvar_isolation"
    rt_dir.mkdir(parents=True, exist_ok=True)
    spec = make_spec(rt_dir, model=free_cfg)
    llm = ScriptedLLM([])

    async def factory() -> ScriptedLLM:
        return llm

    provider = LLMClientProvider(spec.model, client_factory=factory)
    recorder = Recorder()
    session = await TaskAgentSession.open(spec, _IsolationBridge(), recorder, model=provider)
    created_tasks: list[asyncio.Task[Any]] = []
    release_fg = asyncio.Event()
    try:
        # Ensure transcript has at least one row so _run_precompute_sidecar enters context.precompute.
        seed_msg = UserMessage(content="seed row for precompute")
        session.harness.message_list.append(seed_msg)
        session._record(seed_msg)
        assert session.transcript.rows()
        fg_entered = asyncio.Event()

        async def fg_fit(*, force: bool = False) -> None:
            del force
            fg_entered.set()
            await release_fg.wait()
            await session._summarize([UserMessage(content="foreground required chunk")], max_tokens=256)

        async def bg_precompute(_self: Any, *_a: Any, **_kw: Any) -> Any:
            await session._summarize([UserMessage(content="background optional chunk")], max_tokens=256)
            return None

        session._fit = fg_fit  # type: ignore[method-assign]
        fg_task = asyncio.create_task(session._fit_required(force=True))
        created_tasks.append(fg_task)
        await fg_entered.wait()

        # Run background precompute while foreground is actively suspended inside _fit_required().
        with patch.object(type(session.context), "precompute", bg_precompute):
            bg_task = asyncio.create_task(session._run_precompute_sidecar())
            created_tasks.append(bg_task)
            await bg_task

        assert budget_calls == [{"quota_only": True, "summary": True}]

        # Now let foreground _fit_required() invoke _summarize(): must send summary_required=True and stop.
        release_fg.set()
        with pytest.raises(_SummaryQuotaStopped):
            await fg_task

        assert budget_calls == [
            {"quota_only": True, "summary": True},
            {"quota_only": True, "summary": True, "summary_required": True},
        ]
        assert _SUMMARY_REQUIRED.get() is False
        assert len(llm.requests) == 0
    finally:
        release_fg.set()
        for task in created_tasks:
            if not task.done():
                task.cancel()
        if created_tasks:
            await asyncio.gather(*created_tasks, return_exceptions=True)
        await session.close()
