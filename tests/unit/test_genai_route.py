# -*- coding: utf-8 -*-
"""Truth table of the native google-genai route test.

The offline client (``_should_use_genai_sdk``) and the background warmup both
decide with ``is_native_genai_route``; this pins what counts as native.
"""
from __future__ import annotations

import pytest

from utils.genai_route import is_native_genai_route

pytestmark = pytest.mark.unit


# Native when the slot speaks Google's own dialect (the named Gemini provider or the
# custom gemini protocol), never by the address.
@pytest.mark.parametrize(("model_name", "url", "dialect", "native"), [
    ("anything", "https://generativelanguage.googleapis.com/v1beta", "gemini", True),
    ("anything", "https://us-central1-aiplatform.googleapis.com/v1", "gemini", True),
    ("x", "HTTPS://GENERATIVELANGUAGE.GOOGLEAPIS.COM", " Gemini ", True),
    ("anything", "https://generativelanguage.googleapis.com/v1beta", "", False),
    ("gemini-2.5-flash", "https://generativelanguage.googleapis.com/v1beta", "openrouter", False),
    # No URL and a Gemini model name used to count as native; the name no longer decides.
    ("gemini-2.5-pro", "", None, False),
    ("gemini-2.5-pro", "", "gemini", True),
    ("Gemini-2.5-Flash", None, "", False),
    ("google/gemini-2.5-flash", "https://openrouter.ai/api/v1", "openrouter", False),
    ("gemini-2.5-flash", "https://lanlan.app/v1", "free", False),
    ("gpt-4.1-mini", "", None, False),
    ("gpt-4.1-mini", "https://api.openai.com/v1", "openai", False),
    (None, None, None, False),
])
def test_native_genai_route_truth_table(model_name, url, dialect, native):
    assert is_native_genai_route(model_name, url, dialect=dialect) is native


def test_built_in_providers_keep_the_old_native_genai_decision():
    """Every built-in provider has an address, so the old model-name half never fired for them:
    dropping it changes nothing for a provider the user picked."""
    from config.api_profiles import DEFAULT_ASSIST_API_PROFILES
    from utils.config_manager.legacy_endpoint_dialect import (
        legacy_is_native_genai_model_route,
        legacy_is_native_genai_url,
    )

    checked = 0
    for key, profile in DEFAULT_ASSIST_API_PROFILES.items():
        url = profile.get("OPENROUTER_URL")
        models = {v for k, v in profile.items() if k.endswith("_MODEL") and isinstance(v, str)} | {"gemini-3.5-flash"}
        for model in models:
            old = legacy_is_native_genai_url(url) or legacy_is_native_genai_model_route(model, url)
            assert is_native_genai_route(model, url, dialect=key) is old, (key, model)
            checked += 1
    assert checked > 20
