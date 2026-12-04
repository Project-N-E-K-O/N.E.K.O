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
"""Local llama.cpp thinking dialect.

llama-server (``--jinja``) honours ``enable_thinking`` only under
``chat_template_kwargs``; the DashScope / vLLM top-level forms are silently
ignored, so a hybrid Qwen spends its whole output budget on reasoning and
returns an empty ``content``. These tests pin the loopback-only translation.
"""

import pytest

from config.providers import (
    EXTRA_BODY_OPENAI,
    get_extra_body,
    get_agent_extra_body,
    is_local_endpoint,
    is_local_qwen_model,
    rewrite_local_thinking,
)

LOCAL = "http://127.0.0.1:8081/v1"
REMOTE = "https://dashscope.aliyuncs.com/compatible-mode/v1"


# ── endpoint / model detection ──────────────────────────────────────────

@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8081/v1",
    "http://127.0.0.2:8081/v1",
    "http://127.0.0.3:8081/v1",
    "http://0.0.0.0:8081/v1",
    "http://localhost:8080/v1",
    "http://LOCALHOST:1234/v1",
    "http://[::1]:8081/v1",
])
def test_is_local_endpoint_accepts_loopback_hosts(url):
    assert is_local_endpoint(url) is True


@pytest.mark.parametrize("url", [
    "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "https://www.lanlan.tech/text/v1",
    "http://10.0.0.2:8081/v1",
    "http://127.0.0.1.evil.example/v1",
    "",
    None,
])
def test_is_local_endpoint_rejects_non_loopback(url):
    assert is_local_endpoint(url) is False


@pytest.mark.parametrize("model,expected", [
    ("qwen3.5-4b", True),
    ("Qwen3-8B", True),
    ("qwen3.5-4b-q4_k_m", True),
    ("models/qwen3.5-4b", True),
    ("qwq-32b", True),
    # registered cloud ids are recognised too; get_extra_body consults the registry first
    ("qwen-flash", True),
    # vision / omni variants keep their own reasoning channel and are left alone
    ("qwen3-vl-plus", False),
    ("qwen3.8-omni-flash", False),
    # embedding / rerank endpoints are not chat reasoning models
    ("qwen3-embedding-8b", False),
    ("qwen3-reranker-v2-multilingual", False),
    # non-Qwen local models are untouched
    ("llama-3.1-8b", False),
    ("deepseek-r1-distill-qwen-7b", False),
    ("", False),
])
def test_is_local_qwen_model(model, expected):
    assert is_local_qwen_model(model) is expected


# ── default thinking-off body for unregistered local Qwen ids ────────────

def test_local_unregistered_qwen_gets_thinking_off_body():
    """``qwen3.5-4b`` (a GGUF name) is not in MODELS_EXTRA_BODY_MAP, yet it thinks
    by default; on a loopback endpoint it must still receive enable_thinking=False."""
    body = get_extra_body("qwen3.5-4b", LOCAL)
    assert body == {"enable_thinking": False}
    # fresh dict each call — mutating the result cannot poison the shared constant
    body["enable_thinking"] = True
    assert get_extra_body("qwen3.5-4b", LOCAL) == {"enable_thinking": False}
    assert EXTRA_BODY_OPENAI == {"enable_thinking": False}


def test_remote_unregistered_qwen_stays_unregistered():
    """The same id on a remote host keeps the pre-PR behaviour (no extra_body)."""
    assert get_extra_body("qwen3.5-4b", REMOTE) == {}
    assert get_extra_body("qwen3.5-4b", None) == {}


def test_local_non_qwen_unregistered_model_stays_unregistered():
    assert get_extra_body("llama-3.1-8b", LOCAL) == {}
    # qwen3-vl-* IS registered (EXTRA_BODY_OPENAI) and resolves through the registry
    assert get_extra_body("qwen3-vl-plus", LOCAL) == {"enable_thinking": False}
    assert get_extra_body("qwen3.8-omni-flash", LOCAL) == {"enable_thinking": False}


def test_local_registered_qwen_keeps_registry_body():
    """A registered id resolves through the registry unchanged; only the wire form
    is translated later (see rewrite_local_thinking)."""
    assert get_extra_body("qwen-flash", LOCAL) == {"enable_thinking": False}


def test_agent_extra_body_follows_get_extra_body_on_loopback():
    assert get_agent_extra_body("qwen3.5-4b", LOCAL) == {"enable_thinking": False}
    assert get_agent_extra_body("qwen3.5-4b", REMOTE) == {}


def test_focus_extra_body_unregistered_local_qwen_is_none():
    """Focus (thinking-on) turns for an unregistered id send no extra_body, i.e.
    native thinking — the local default body must NOT leak into the Focus map."""
    from config.providers import focus_extra_body
    assert focus_extra_body("qwen3.5-4b", LOCAL) is None


# ── wire-form translation ───────────────────────────────────────────────

def test_rewrite_keeps_top_level_and_adds_chat_template_kwargs():
    body = {"enable_thinking": False, "top_k": 40}
    out = rewrite_local_thinking(LOCAL, body)
    assert out == {
        "enable_thinking": False,
        "top_k": 40,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    # input never mutated
    assert body == {"enable_thinking": False, "top_k": 40}


def test_rewrite_preserves_thinking_on_value_for_focus():
    assert rewrite_local_thinking(LOCAL, {"enable_thinking": True}) == {
        "enable_thinking": True,
        "chat_template_kwargs": {"enable_thinking": True},
    }


def test_rewrite_preserves_explicit_enable_thinking_in_kwargs():
    """An explicit enable_thinking inside the caller's kwargs wins over the registry knob."""
    explicit = {
        "enable_thinking": False,
        "chat_template_kwargs": {"enable_thinking": True, "repeat_penalty": 1.0},
    }
    out = rewrite_local_thinking(LOCAL, explicit)
    assert out == {
        "enable_thinking": False,
        "chat_template_kwargs": {"enable_thinking": True, "repeat_penalty": 1.0},
    }
    # input dict and its kwargs dict are never mutated
    assert explicit["chat_template_kwargs"] == {"enable_thinking": True, "repeat_penalty": 1.0}


def test_rewrite_merges_registry_knob_into_existing_kwargs():
    """Other caller kwargs survive; the registry knob fills in only when absent."""
    body = {"enable_thinking": False, "chat_template_kwargs": {"repeat_penalty": 1.0}}
    out = rewrite_local_thinking(LOCAL, body)
    assert out == {
        "enable_thinking": False,
        "chat_template_kwargs": {"repeat_penalty": 1.0, "enable_thinking": False},
    }
    assert body["chat_template_kwargs"] == {"repeat_penalty": 1.0}


@pytest.mark.parametrize("body", [
    None,
    {},
    {"thinking": {"type": "disabled"}},
    {"reasoning_effort": "low"},
    {"chat_template_kwargs": {"enable_thinking": False}},
])
def test_rewrite_is_noop_without_enable_thinking_knob(body):
    assert rewrite_local_thinking(LOCAL, body) is body


def test_rewrite_is_noop_on_remote_hosts():
    body = {"enable_thinking": False}
    assert rewrite_local_thinking(REMOTE, body) is body
    assert rewrite_local_thinking(None, body) is body


# ── integration: ChatOpenAI._params ─────────────────────────────────────

def _params_for(base_url, model, extra_body):
    """Build a real ChatOpenAI (constructor only instantiates SDK clients; no network)."""
    from utils.llm_client import ChatOpenAI
    client = ChatOpenAI(model=model, base_url=base_url, api_key="test", extra_body=extra_body)
    return client._params([{"role": "user", "content": "hi"}])


def test_params_local_qwen_sends_chat_template_kwargs():
    params = _params_for(LOCAL, "qwen3.5-4b", get_extra_body("qwen3.5-4b", LOCAL))
    assert params["extra_body"] == {
        "enable_thinking": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }


def test_params_remote_qwen_keeps_top_level_enable_thinking():
    params = _params_for(REMOTE, "qwen-flash", get_extra_body("qwen-flash", REMOTE))
    assert params["extra_body"] == {"enable_thinking": False}
    assert "chat_template_kwargs" not in params["extra_body"]


def test_params_local_qwen_via_env_base_url_sends_chat_template_kwargs(monkeypatch):
    """Endpoint configured only through OPENAI_BASE_URL: ``base_url`` arg stays None while the SDK
    talks to the env host, so the rewrite must key off the resolved endpoint, not the raw argument."""
    monkeypatch.setenv("OPENAI_BASE_URL", LOCAL)
    params = _params_for(None, "qwen3.5-4b", get_extra_body("qwen3.5-4b", LOCAL))
    assert params["extra_body"] == {
        "enable_thinking": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }


def test_params_remote_qwen_via_env_base_url_keeps_top_level_enable_thinking(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", REMOTE)
    params = _params_for(None, "qwen-flash", get_extra_body("qwen-flash", REMOTE))
    assert params["extra_body"] == {"enable_thinking": False}
    assert "chat_template_kwargs" not in params["extra_body"]


def test_params_explicit_remote_endpoint_wins_over_local_env(monkeypatch):
    """An explicit remote base_url outranks a loopback OPENAI_BASE_URL: original wire format kept."""
    monkeypatch.setenv("OPENAI_BASE_URL", LOCAL)
    params = _params_for(REMOTE, "qwen-flash", get_extra_body("qwen-flash", REMOTE))
    assert params["extra_body"] == {"enable_thinking": False}
    assert "chat_template_kwargs" not in params["extra_body"]
