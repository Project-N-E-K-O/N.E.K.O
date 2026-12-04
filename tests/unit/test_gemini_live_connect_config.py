"""Gemini Live connect config: temperature placement and the free-tier google_search fallback.

Free-tier Gemini keys are refused at connect time with a quota error whenever the
google_search tool is in the session config, while the same session without it
connects. ``_connect_gemini`` retries once without google_search on that error and
remembers the key for later connects.
"""
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import main_logic.omni_realtime_client._gemini_support as _gemini_support
from main_logic.omni_realtime_client import OmniRealtimeClient

pytest.importorskip("google.genai")

QUOTA_ERROR = (
    "1011 None. You exceeded your current quota, please check your plan and billing details."
)


@pytest.fixture(autouse=True)
def _reset_search_fallback_memory():
    _gemini_support._gemini_keys_without_search.clear()
    yield
    _gemini_support._gemini_keys_without_search.clear()


def _make_gemini_client(api_key: str = "AIza-test-key") -> OmniRealtimeClient:
    return OmniRealtimeClient(
        base_url="https://generativelanguage.googleapis.com",
        api_key=api_key,
        model="gemini-4-live",
        api_type="gemini",
    )


def _fake_genai(outcomes: list):
    """Fake genai module whose live.connect() pops one outcome per call.

    An outcome that is an Exception is raised from ``__aenter__``; anything else is
    returned as the session. Every config passed to connect() is recorded.
    """
    calls: list[dict] = []

    def fake_live_connect(*, model, config):
        calls.append({"model": model, "config": dict(config)})
        outcome = outcomes.pop(0)
        ctx = AsyncMock()
        if isinstance(outcome, Exception):
            ctx.__aenter__ = AsyncMock(side_effect=outcome)
        else:
            ctx.__aenter__ = AsyncMock(return_value=outcome)
        ctx.__aexit__ = AsyncMock(return_value=False)
        return ctx

    fake_client = MagicMock()
    fake_client.aio.live.connect = MagicMock(side_effect=fake_live_connect)
    module = MagicMock()
    module.Client = MagicMock(return_value=fake_client)
    return module, calls


def _has_search(config: dict) -> bool:
    return any(getattr(tool, "google_search", None) is not None for tool in config.get("tools") or [])


def _function_names(config: dict) -> list[str]:
    names: list[str] = []
    for tool in config.get("tools") or []:
        for decl in getattr(tool, "function_declarations", None) or []:
            names.append(decl.name)
    return names


def _function_tool():
    from google.genai import types

    return types.Tool(function_declarations=[types.FunctionDeclaration(name="recall_memory", description="x")])


@pytest.mark.unit
async def test_temperature_is_set_on_config_not_generation_config():
    client = _make_gemini_client()
    module, calls = _fake_genai([AsyncMock()])
    with patch.object(_gemini_support, "genai", module):
        await client.connect(instructions="hi", native_audio=True)

    config = calls[0]["config"]
    assert config["temperature"] == 1.1
    assert "generation_config" not in config
    assert _has_search(config)


@pytest.mark.unit
async def test_quota_error_retries_once_without_search_and_keeps_function_tools():
    client = _make_gemini_client()
    session = AsyncMock()
    module, calls = _fake_genai([Exception(QUOTA_ERROR), session])
    with patch.object(_gemini_support, "genai", module), patch.object(
        OmniRealtimeClient, "has_tools", return_value=True
    ), patch.object(OmniRealtimeClient, "_tools_for_gemini_live", return_value=[_function_tool()]):
        await client.connect(instructions="hi", native_audio=True)

    assert len(calls) == 2
    assert _has_search(calls[0]["config"])
    assert not _has_search(calls[1]["config"])
    assert _function_names(calls[1]["config"]) == ["recall_memory"]
    assert client._gemini_session is session
    assert not client._fatal_error_occurred


@pytest.mark.unit
async def test_fallback_without_other_tools_drops_tools_key():
    client = _make_gemini_client()
    module, calls = _fake_genai([Exception(QUOTA_ERROR), AsyncMock()])
    with patch.object(_gemini_support, "genai", module):
        await client.connect(instructions="hi", native_audio=True)

    assert len(calls) == 2
    assert "tools" not in calls[1]["config"]


@pytest.mark.unit
async def test_key_that_needed_fallback_skips_search_on_next_connect():
    first = _make_gemini_client()
    module, calls = _fake_genai([Exception(QUOTA_ERROR), AsyncMock()])
    with patch.object(_gemini_support, "genai", module):
        await first.connect(instructions="hi", native_audio=True)

    again = _make_gemini_client()
    module, calls = _fake_genai([AsyncMock()])
    with patch.object(_gemini_support, "genai", module):
        await again.connect(instructions="hi", native_audio=True)
    assert len(calls) == 1
    assert not _has_search(calls[0]["config"])

    other_key = _make_gemini_client(api_key="AIza-paid-key")
    module, calls = _fake_genai([AsyncMock()])
    with patch.object(_gemini_support, "genai", module):
        await other_key.connect(instructions="hi", native_audio=True)
    assert _has_search(calls[0]["config"])


@pytest.mark.unit
async def test_non_quota_error_is_not_retried():
    client = _make_gemini_client()
    module, calls = _fake_genai([Exception("1007 None. Request contains an invalid argument.")])
    with patch.object(_gemini_support, "genai", module), pytest.raises(Exception, match="invalid argument"):
        await client.connect(instructions="hi", native_audio=True)

    assert len(calls) == 1
    assert client._fatal_error_occurred
    assert not _gemini_support._gemini_keys_without_search


@pytest.mark.unit
async def test_failed_retry_raises_and_does_not_remember_key():
    client = _make_gemini_client()
    module, calls = _fake_genai([Exception(QUOTA_ERROR), Exception(QUOTA_ERROR)])
    with patch.object(_gemini_support, "genai", module), pytest.raises(Exception, match="exceeded your current quota"):
        await client.connect(instructions="hi", native_audio=True)

    assert len(calls) == 2
    assert client._fatal_error_occurred
    assert not _gemini_support._gemini_keys_without_search
