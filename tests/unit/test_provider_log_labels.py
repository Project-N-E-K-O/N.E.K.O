# -*- coding: utf-8 -*-
"""Log / debug labels name the provider from the explicit fields, never from the address or model name."""

from __future__ import annotations

import pytest

from main_routers.config_router.connectivity import _identify_provider_label
from main_routers.game_router._shared import _infer_service_source

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(("url", "model", "api_type", "dialect", "provider"), [
    # The chosen provider (request dialect) names it.
    ("https://api.deepseek.com/v1", "deepseek-v4-flash", "", "deepseek", "deepseek"),
    ("https://www.lanlan.app/text/v1", "free-model", "", "free", "free"),
    ("https://openrouter.ai/api/v1", "google/gemini-3.5-flash", "", "openrouter", "openrouter"),
    # A custom slot's protocol.
    ("https://relay.example/v1", "claude-sonnet-5", "", "anthropic", "anthropic"),
    # Realtime type when there is no dialect.
    ("wss://www.lanlan.tech/core", "free-model", "free", "", "free"),
    ("http://127.0.0.1:8000/v1", "m", "local", "", "local"),
    # Nothing explicit: custom, whatever the address or model name suggests.
    ("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3.8-flash", "", "", "custom"),
    ("https://relay.example/v1", "gemini-3.5-flash", "", "", "custom"),
    ("https://www.lanlan.app/text/v1", "free-model", "", "", "custom"),
    ("", "", "", "", "custom"),
])
def test_game_service_source_label(url, model, api_type, dialect, provider):
    source = _infer_service_source(url, model, api_type, dialect)
    assert source["provider"] == provider
    assert source["label"] == " / ".join(p for p in (provider, model) if p)
    assert source["base_url"] == url and source["model"] == model and source["api_protocol"] == dialect


def test_connectivity_label_uses_the_flag_and_dialect():
    assert _identify_provider_label("https://www.lanlan.tech/text/v1", True) == "免费版"
    assert _identify_provider_label("https://api.deepseek.com/v1", False, "deepseek") == "deepseek(https://api.deepseek.com/v1)"
    # The address of a well-known provider no longer names it.
    assert _identify_provider_label("https://api.deepseek.com/v1", False).startswith("自定义(")
    assert _identify_provider_label("https://www.lanlan.tech/text/v1", False).startswith("自定义(")


def test_connectivity_label_redacts_the_url():
    label = _identify_provider_label("https://relay.example/v1?key=secret-value", False, "anthropic")
    assert "secret-value" not in label and label.startswith("anthropic(")


@pytest.mark.parametrize("url", [
    "https://api.openai.com/v1?api-key=secret-value",
    "https://relay.example/v1?x-goog-api-key=secret-value#frag",
    "https://user:secret-value@relay.example:8443/v1",
])
def test_connectivity_label_keeps_no_query_userinfo_or_fragment(url):
    # A credential may sit under any query name: the label keeps none of the query.
    label = _identify_provider_label(url, False, "openai")
    assert "secret-value" not in label and label.startswith("openai(https://")
    assert "?" not in label and "#" not in label and "@" not in label


def test_connectivity_label_survives_a_malformed_url():
    assert _identify_provider_label("http://[::1:8080/v1?key=secret-value", False) == "自定义(<invalid url>)"
