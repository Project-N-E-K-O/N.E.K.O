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
    ("gemini-2.5-pro", "", None, True),
    ("Gemini-2.5-Flash", None, "", True),
    ("google/gemini-2.5-flash", "https://openrouter.ai/api/v1", "openrouter", False),
    ("gemini-2.5-flash", "https://lanlan.app/v1", "free", False),
    ("gpt-4.1-mini", "", None, False),
    ("gpt-4.1-mini", "https://api.openai.com/v1", "openai", False),
    (None, None, None, False),
])
def test_native_genai_route_truth_table(model_name, url, dialect, native):
    assert is_native_genai_route(model_name, url, dialect=dialect) is native
