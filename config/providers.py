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

"""Unified provider registry.

Centralizes, for every LLM provider:
  - extra_body config (disabling thinking, etc.)
  - Context Cache behavior (header, token field, thresholds)

Other modules obtain provider-specific parameters from this file instead of
hard-coding their own.
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass, field
from typing import Any


# ────────────────────────────────────────────────────────────────
# Extra-body constants & mappings (formerly config/__init__.py).
# ────────────────────────────────────────────────────────────────

# Each provider's thinking settings come in pairs: above is default (thinking off, used by MODELS_EXTRA_BODY_MAP),
# below enables focused cognition (_THINKING suffix, consumed by focus_extra_body). Pair by each API's own
# semantics rather than mechanically flipping booleans; see _THINKING_ENABLE_FORM and focus_extra_body.
EXTRA_BODY_OPENAI = {"enable_thinking": False}
EXTRA_BODY_OPENAI_THINKING = {"enable_thinking": True}

# Warning: OPENAI above means OpenAI-compatible shape: enable_thinking is DashScope /
# Silicon-compatible gateway dialect, unrecognized by OpenAI itself. The next two groups are native api.openai.com forms.
# Observed (2026-08-07, Chat Completions):
#   - Nested {"reasoning": {"effort": ...}} belongs to OpenRouter / Responses API; Chat
#     Completions returns 400 Unknown parameter: 'reasoning'; native accepts top-level reasoning_effort only.
#   - Effort levels vary by model; there is no universal minimum:
#       gpt-5.6-luna / gpt-5.6-terra / gpt-6-luna → none / low / medium / high / xhigh (no minimal).
#       gpt-5-nano                   → minimal / low / medium / high (no none).
#     Thus thinking-off requires two constant groups; focused cognition uses low for both, supported by both families.
#   - With tools, Chat Completions accepts none only: gpt-5.6-luna / gpt-5.6-terra / gpt-6-luna /
#     gpt-6.1-terra return 400 "Function tools with reasoning_effort are not supported" at low
#     (observed 2026-12-11). See chat_tools_extra_body; the Responses API has no such limit.
EXTRA_BODY_OPENAI_NATIVE = {"reasoning_effort": "none"}
EXTRA_BODY_OPENAI_NATIVE_THINKING = {"reasoning_effort": "low"}

EXTRA_BODY_OPENAI_NATIVE_MINIMAL = {"reasoning_effort": "minimal"}
EXTRA_BODY_OPENAI_NATIVE_MINIMAL_THINKING = {"reasoning_effort": "low"}

# Top-level reasoning_effort none (regular) / low (Focus) for endpoints that, unlike OpenAI Chat
# Completions, accept tools together with a Focus effort. Kept a distinct object from
# EXTRA_BODY_OPENAI_NATIVE on purpose: chat_tools_extra_body matches that constant by identity and
# would pull these models back to none on every request that carries tools, and
# _THINKING_ENABLE_FORM pairs by id().
EXTRA_BODY_REASONING_EFFORT_NONE = {"reasoning_effort": "none"}

EXTRA_BODY_CLAUDE = {"thinking": {"type": "disabled"}}
EXTRA_BODY_CLAUDE_THINKING = {"thinking": {"type": "enabled"}}

# Native Anthropic claude (thinking passed through OpenAI compatibility) differs from GLM/Kimi/Doubao's
# thinking.type dialect: Opus 4.7+ removed {type:enabled,budget_tokens}, returning
# 400; enabling requires {type:adaptive}. Opus 4.6/Sonnet 4.6 also use adaptive; Haiku 4.5
# still needs individual OpenAI-compat verification. This PR uses only disabled (ordinary thinking off) and
# intentionally has no enable pair: focused cognition keeps claude thinking off (safe degradation without 400),
# leaving correct per-model adaptive integration for follow-up.
# Haiku 5.5 still accepts disabled (effort ≤ high only; default medium; project sends no effort).
EXTRA_BODY_ANTHROPIC = {"thinking": {"type": "disabled"}}
# Since Sonnet 5.5, {type:disabled} returns 400; thinking off requires {type:between_tools} (also
# effort ≤ high only, default high; no display / budget_tokens or other fields).
# Opus 5.5 / Fable 5.1 rejects any explicit thinking except adaptive with 400; thinking cannot be disabled,
# so do not register them (get_extra_body → {} → omit thinking, using native adaptive).
EXTRA_BODY_ANTHROPIC_BETWEEN_TOOLS = {"thinking": {"type": "between_tools"}}

EXTRA_BODY_GEMINI = {"extra_body": {"google": {"thinking_config": {"thinking_budget": 0}}}}
# Gemini 2.5: budget 0 disables; focused cognition gets fixed low 800-token budget (thinking without deep reasoning).
EXTRA_BODY_GEMINI_THINKING = {"extra_body": {"google": {"thinking_config": {"thinking_budget": 800}}}}

EXTRA_BODY_GEMINI_3 = {"extra_body": {"google": {"thinking_config": {"thinking_level": "low", "include_thoughts": False}}}}
# Gemini 3: keep lowest thinking level (low), exposing thoughts separately without mixing into content.
EXTRA_BODY_GEMINI_3_THINKING = {"extra_body": {"google": {"thinking_config": {"thinking_level": "low", "include_thoughts": True}}}}
# Flash-Lite models sit on minimal: gemini-3.5-flash-lite already defaults to it (Google's 3.6 guide)
# and 3.1-flash-lite accepts it, so low would only add billed thinking tokens.
# Focused cognition pairs with the same low form as the rest of Gemini 3.
EXTRA_BODY_GEMINI_3_MINIMAL = {"extra_body": {"google": {"thinking_config": {"thinking_level": "minimal", "include_thoughts": False}}}}

EXTRA_BODY_OPENROUTER = {"reasoning": {"effort": "none"}}
# OpenRouter: effort none→low (enable thinking at minimum effort).
EXTRA_BODY_OPENROUTER_THINKING = {"reasoning": {"effort": "low"}}

# OpenRouter Gemini 3.5+ cannot disable thinking; effort=none returns 400.
# "Reasoning is mandatory for this endpoint and cannot be disabled."。
# Observed minimal uses 0 thinking tokens, replacing none; focused cognition still switches to low.
# Observed (2026-10-07): google/gemini-3.5-flash / 3.6-flash / 3.8-flash reject none;
# 3.1-flash-lite / 3-flash-preview still accept none.
EXTRA_BODY_OPENROUTER_MINIMAL = {"reasoning": {"effort": "minimal"}}
# Router-bound efforts follow the upstream floor in UPSTREAM_REASONING_FLOOR (owner-confirmed
# 2026-11-05: the floor is the vendor's rule, so every router must respect it even when one
# accepts a lower value): Gemini 3.x and gemini-2.5-flash bottom out at minimal, except
# gemini-3.8-flash at low (it rejects minimal). At low the focused-cognition form equals the
# regular form, so it has no enable pair.
EXTRA_BODY_OPENROUTER_LOW = {"reasoning": {"effort": "low"}}

# MiniMax reasoning_split controls only thinking output format, not enablement; M2.x always
# reasons internally and cannot disable it. True puts thoughts in reasoning_details; False/omitted embeds <think>
# tags in content. Focused cognition retains True (omitted from _THINKING_ENABLE_FORM means no change):
# thinking already stays on; True keeps CoT separate from content so TTS does not read it as dialogue
# (protecting against the same issue as leaks_thinking_in_content).
# M3 supports thinking on/off (thinking.type=disabled/adaptive), so mappings below use
# EXTRA_BODY_CLAUDE for M3, switching to enabled for focused cognition rather than this constant.
# Documentation: https://platform.minimax.io/docs/guides/text-m3-function-call
#      https://platform.minimax.io/docs/api-reference/text-openai-api
EXTRA_BODY_MINIMAX = {"reasoning_split": True}
# M3.1-Flash cannot turn thinking off either (see its MODELS_EXTRA_BODY_MAP entry): run it
# at the lowest effort and keep reasoning_split so the chain of thought stays out of
# content, as for M2.x. Both fields pass parameter validation (observed 2026-12-04,
# api.minimax.io; reasoning_split is type-checked as a bool). Live calls on the CN
# endpoint api.minimaxi.com the same day returned the reasoning in reasoning_content
# with a clean content, with or without reasoning_split. Kept out of
# _THINKING_ENABLE_FORM: focused cognition sends the same body.
EXTRA_BODY_MINIMAX_LOW = {"reasoning_effort": "low", "reasoning_split": True}

# Step reasoning_effort does not support none: three-level models accept low / medium / high,
# while step-3.5-flash-2603 accepts low / high only. Flash family and step-5-preview cannot disable
# thinking; use minimum low both normally and for focused cognition, replacing none. Omit from
# _THINKING_ENABLE_FORM (no focused-cognition switch).
# Documentation: https://platform.stepfun.ai/docs/en/api-reference/chat/chat-completion-create
EXTRA_BODY_STEP_LOW = {"reasoning_effort": "low"}

# Kimi K3 always thinks; docs ask for top-level reasoning_effort (low / high / max, default
# max) and no thinking field, yet the live API still honours thinking.disabled (observed
# 2026-11-22: 0 reasoning tokens, 12-14 completion tokens vs 34-36 at reasoning_effort=low).
# Owner chose the cheaper, undocumented off form; recheck if Kimi starts rejecting it.
# Focused cognition must not send thinking.enabled alone (that runs at max), so it pairs
# with the documented low effort like the other providers. Distinct object from
# EXTRA_BODY_CLAUDE because _THINKING_ENABLE_FORM pairs by id().
# Documentation: https://platform.kimi.com/docs/guide/use-reasoning-effort
EXTRA_BODY_KIMI_K3 = {"thinking": {"type": "disabled"}}
EXTRA_BODY_KIMI_K3_THINKING = {"reasoning_effort": "low"}

# Unified agent-call switch: whether to load extra_body.
# Enabled by default; with MODELS_EXTRA_BODY_MAP, disables thinking by default.
AGENT_USE_EXTRA_BODY = True

# Model-to-extra_body mapping.
MODELS_EXTRA_BODY_MAP: dict[str, dict] = {
    # Native OpenAI family uses top-level reasoning_effort; do not use EXTRA_BODY_OPENAI /
    # EXTRA_BODY_OPENROUTER: both shapes return 400 (see observations beside constants).
    "gpt-5.6-luna": EXTRA_BODY_OPENAI_NATIVE,
    "gpt-5.6-terra": EXTRA_BODY_OPENAI_NATIVE,
    "gpt-5.6-sol": EXTRA_BODY_OPENAI_NATIVE,
    "gpt-5-nano": EXTRA_BODY_OPENAI_NATIVE_MINIMAL,
    "gpt-6-luna": EXTRA_BODY_OPENAI_NATIVE,
    "gpt-6.1-terra": EXTRA_BODY_OPENAI_NATIVE,
    # Qwen family.
    "qwen-flash": EXTRA_BODY_OPENAI,
    "qwen3.6-flash": EXTRA_BODY_OPENAI,
    "qwen3.6-flash-2026-04-16": EXTRA_BODY_OPENAI,
    "qwen3-vl-plus-2025-09-23": EXTRA_BODY_OPENAI,
    "qwen3-vl-plus": EXTRA_BODY_OPENAI,
    "qwen3-vl-flash": EXTRA_BODY_OPENAI,
    "qwen3.5-plus": EXTRA_BODY_OPENAI,
    "qwen3.6-plus": EXTRA_BODY_OPENAI,
    "qwen3.6-plus-2026-04-02": EXTRA_BODY_OPENAI,
    "qwen-plus": EXTRA_BODY_OPENAI,
    "qwen3.7-plus-2026-05-26": EXTRA_BODY_OPENAI,
    "qwen3.7-plus": EXTRA_BODY_OPENAI,
    "qwen3.7-max": EXTRA_BODY_OPENAI,
    "qwen3.7-flash": EXTRA_BODY_OPENAI,
    "qwen3.7-flash-2026-07-15": EXTRA_BODY_OPENAI,
    "qwen3.8-flash": EXTRA_BODY_OPENAI,
    # Subscriptions & plans (Bailian Token Plan): same DashScope dialect as the family;
    # not yet tested with a real plan key.
    "qwen3.8-max": EXTRA_BODY_OPENAI,
    "qwen4-max": EXTRA_BODY_OPENAI,
    # Non-realtime omni models (realtime has -realtime suffix and WebSocket, bypassing this table):
    # same protocol as ordinary text models with additional audio/video input and text-only output; thinking defaults on,
    # and enable_thinking=False works (observed 2026-10-07).
    "qwen3.8-omni-flash": EXTRA_BODY_OPENAI,
    # GLM family.
    "glm-4.5-air": EXTRA_BODY_CLAUDE,
    "glm-4.6v-flash": EXTRA_BODY_CLAUDE,
    "glm-4.7-flash": EXTRA_BODY_CLAUDE,
    "glm-4.6v": EXTRA_BODY_CLAUDE,
    "glm-5v-turbo": EXTRA_BODY_CLAUDE,
    "glm-5.1": EXTRA_BODY_CLAUDE,
    "glm-5.2": EXTRA_BODY_CLAUDE,
    # GLM-5.3 / 5.4 / 5.3-Flash always think: thinking.type accepts only enabled, and
    # reasoning_effort takes low / high / max, default max (Z.ai chat completion reference,
    # read 2026-12-26). reasoning_effort=low is the floor, for ordinary and focused turns alike.
    # thinking.type=disabled returns 400: native glm-5.3-flash with code 1210
    # ("始终思考，不支持关闭思考；请使用 low、high 或 max", observed 2026-11-22), glm-5.3
    # through Hopscotch (observed 2026-12-26). Native glm-5.3 / glm-5.4 and the GLM Coding
    # Plan endpoint, which defaults to both, follow the docs; not tested with a real key.
    "glm-5.3": EXTRA_BODY_STEP_LOW,
    "glm-5.4": EXTRA_BODY_STEP_LOW,
    "glm-5.3-flash": EXTRA_BODY_STEP_LOW,
    # Kimi family.
    "kimi-k2-0905-preview": EXTRA_BODY_CLAUDE,
    "kimi-k2.5": EXTRA_BODY_CLAUDE,
    "kimi-k2.6": EXTRA_BODY_CLAUDE,
    "kimi-k3": EXTRA_BODY_KIMI_K3,
    # K3.1 Pro cannot turn thinking off (Kimi docs); low effort is the floor. Listed for
    # the plan gateways that offer it (OpenCode Go, Ollama Cloud); not yet tested there.
    "kimi-k3.1-pro": EXTRA_BODY_KIMI_K3_THINKING,
    # MiniMax family.
    "MiniMax-M2.5": EXTRA_BODY_MINIMAX,
    "MiniMax-M2.7": EXTRA_BODY_MINIMAX,
    "MiniMax-M3": EXTRA_BODY_CLAUDE,
    # MiniMax M Plan default. Thinking cannot be turned off: thinking.type=disabled (and
    # reasoning_effort=none) returns 400 code 2013 "requires adaptive thinking"; accepted
    # efforts are low / medium / high / xhigh / max (observed 2026-12-04, api.minimax.io).
    # low is the floor, for ordinary and focused turns alike. Image input is accepted (a
    # valid PNG passes validation; a corrupt one returns 400 "invalid image content";
    # a live call on api.minimaxi.com named the colour of a test image). Low effort
    # adapts to the task: 0-19 reasoning tokens for one-line JSON verdicts, 40-115 for
    # a one-sentence line, 300+ for arithmetic (api.minimaxi.com, 2026-12-04), and the
    # output cap covers reasoning + answer, so small caps need room for it.
    "MiniMax-M3.1-Flash": EXTRA_BODY_MINIMAX_LOW,
    # MiMo V2.6 (V2.5 was retired 2026-10-21). MiMo documents a `thinking` request
    # field; the thinking.type form is assumed, not yet tested with a real key.
    "mimo-v2.6-pro": EXTRA_BODY_CLAUDE,
    "mimo-v2.6-flash": EXTRA_BODY_CLAUDE,
    "mimo-v2.6-pro-ultraspeed": EXTRA_BODY_CLAUDE,
    "MiniMax-Text-01": EXTRA_BODY_MINIMAX,
    # Silicon
    "zai-org/GLM-4.6V": EXTRA_BODY_OPENAI,
    "deepseek-ai/DeepSeek-V3.2": EXTRA_BODY_OPENAI,
    "deepseek-ai/DeepSeek-V4-Flash": EXTRA_BODY_OPENAI,
    # V4.1 Flash reads images; enable_thinking=False reaches 0 reasoning tokens (2026-11-22).
    "deepseek-ai/DeepSeek-V4.1-Flash": EXTRA_BODY_OPENAI,
    "Qwen/Qwen3.5-397B-A17B": EXTRA_BODY_OPENAI,
    "Qwen/Qwen3.5-122B-A10B": EXTRA_BODY_OPENAI,
    # Former silicon recognition preset; hybrid thinking defaults on, so the regular
    # form must send enable_thinking=False. Kept for configs that still name it.
    "Qwen/Qwen3.5-35B-A3B": EXTRA_BODY_OPENAI,
    # The silicon recognition preset since 2026-11-23, Qwen/Qwen3-VL-30B-A3B-Instruct, is
    # deliberately NOT listed: it never thinks (0 reasoning tokens) and SiliconFlow rejects
    # enable_thinking for it with 400 code 20015 "does not support parameter".
    # Official DeepSeek (api.deepseek.com): V4 defaults thinking on, using thinking.type dialect,
    # matching GLM/Kimi/Doubao, so reuse EXTRA_BODY_CLAUDE. Reseller gateways use different
    # model keys (SiliconFlow deepseek-ai/…, OpenRouter deepseek/…) and their own dialects,
    # unaffected here. vision-exp is the same-generation visual model on the same endpoint, with identical dialect.
    # From V4.1, official call name is deepseek-flash (vision included); v4-flash / vision-exp
    # remain accepted and route server-side to V4.1 Flash. Pro has no 4.1 version and remains deepseek-v4-pro.
    # Documentation: https://api-docs.deepseek.com/quick_start/pricing
    "deepseek-flash": EXTRA_BODY_CLAUDE,
    "deepseek-v4-flash": EXTRA_BODY_CLAUDE,
    "deepseek-v4-flash-vision-exp": EXTRA_BODY_CLAUDE,
    "deepseek-v4-pro": EXTRA_BODY_CLAUDE,
    # The V4.1 Flash id that plan gateways (Bailian Token Plan, Ark and Qianfan plans,
    # Ollama Cloud) list; same dialect as the official endpoint, not yet tested there.
    "deepseek-v4.1-flash": EXTRA_BODY_CLAUDE,
    # Step
    "step-2-mini": {"tools": [{"type": "web_search", "function": {"description": "这个web_search用来搜索互联网的信息"}}]},
    # reasoning_effort lacks none; thinking cannot disable, so ordinary and focused modes both use low.
    "step-5": EXTRA_BODY_STEP_LOW,
    "step-5-preview": EXTRA_BODY_STEP_LOW,
    "step-3.7-flash": EXTRA_BODY_STEP_LOW,
    "step-3.5-flash": EXTRA_BODY_STEP_LOW,
    "step-3.5-flash-2603": EXTRA_BODY_STEP_LOW,
    # Free service (lanlan.tech / lanlan.app, fixed free-model name) uses thinking.type style,
    # normally sending disabled; focus_extra_body flips it to enabled for focused cognition.
    "free-model": EXTRA_BODY_CLAUDE,
    "free-memory-model": EXTRA_BODY_CLAUDE,
    # Claude family (native Anthropic: enabling requires adaptive; no switch in this PR, see EXTRA_BODY_ANTHROPIC).
    "claude-sonnet-5-5": EXTRA_BODY_ANTHROPIC_BETWEEN_TOOLS,
    "claude-haiku-5-5": EXTRA_BODY_ANTHROPIC,
    "claude-sonnet-5": EXTRA_BODY_ANTHROPIC,
    "claude-sonnet-4-6": EXTRA_BODY_ANTHROPIC,
    "claude-haiku-4-5-20251001": EXTRA_BODY_ANTHROPIC,
    "claude-opus-4-7": EXTRA_BODY_ANTHROPIC,
    "claude-opus-4-6": EXTRA_BODY_ANTHROPIC,
    # Doubao Seed 2.0 family.
    "doubao-seed-2-0-lite-260215": EXTRA_BODY_CLAUDE,
    "doubao-seed-2-0-mini-260215": EXTRA_BODY_CLAUDE,
    "doubao-seed-2-0-pro-260215": EXTRA_BODY_CLAUDE,
    "doubao-seed-2-0-lite-260428": EXTRA_BODY_CLAUDE,
    "doubao-seed-2-0-mini-260428": EXTRA_BODY_CLAUDE,
    "doubao-seed-2-1-lite-260915": EXTRA_BODY_CLAUDE,
    # Ark Coding Plan ids; Ark's thinking.type dialect, not yet tested with a real plan key.
    "doubao-seed-2.1-pro": EXTRA_BODY_CLAUDE,
    "doubao-seed-2.1-lite": EXTRA_BODY_CLAUDE,
    "doubao-seed-2.0-mini": EXTRA_BODY_CLAUDE,
    # Gemini family.
    "gemini-2.5-flash": EXTRA_BODY_GEMINI,
    "gemini-2.5-flash-lite": EXTRA_BODY_GEMINI,
    "gemini-3-flash-preview": EXTRA_BODY_GEMINI_3,
    "gemini-3.1-flash-lite": EXTRA_BODY_GEMINI_3_MINIMAL,
    "gemini-3.5-flash": EXTRA_BODY_GEMINI_3,
    "gemini-3.5-flash-lite": EXTRA_BODY_GEMINI_3_MINIMAL,
    "gemini-3.6-flash": EXTRA_BODY_GEMINI_3,
    "gemini-3.7-flash": EXTRA_BODY_GEMINI_3,
    "gemini-3.8-flash": EXTRA_BODY_GEMINI_3,
    # Gemini 4 takes low and up (minimal / none are rejected), so the Gemini 3 low form fits.
    "gemini-4-hydrogen": EXTRA_BODY_GEMINI_3,
    # OpenRouter format (provider/model): unified reasoning parameter.
    "google/gemini-2.5-flash": EXTRA_BODY_OPENROUTER_MINIMAL,
    "google/gemini-2.5-flash-lite": EXTRA_BODY_OPENROUTER,
    "google/gemini-3-flash-preview": EXTRA_BODY_OPENROUTER_MINIMAL,
    "google/gemini-3.1-flash-lite": EXTRA_BODY_OPENROUTER_MINIMAL,
    # Atlas Cloud's DeepSeek id (lowercase; SiliconFlow spells it deepseek-ai/DeepSeek-V4-Flash).
    # Atlas turns DeepSeek thinking off only through reasoning:{effort:none}; see ROUTER_REASONING.
    "deepseek-ai/deepseek-v4-flash": EXTRA_BODY_OPENROUTER,
    "google/gemini-3.5-flash": EXTRA_BODY_OPENROUTER_MINIMAL,
    "google/gemini-3.5-flash-lite": EXTRA_BODY_OPENROUTER_MINIMAL,
    "google/gemini-3.6-flash": EXTRA_BODY_OPENROUTER_MINIMAL,
    "google/gemini-3.7-flash": EXTRA_BODY_OPENROUTER_LOW,
    "google/gemini-3.8-flash": EXTRA_BODY_OPENROUTER_LOW,
    "google/gemini-4-hydrogen": EXTRA_BODY_OPENROUTER_LOW,
    "qwen/qwen3.5-9b": EXTRA_BODY_OPENROUTER,
    # Standard Compute's routed id (only exists on api.stdcmpt.com). The gateway takes the
    # OpenRouter reasoning dialect; measured 2026-11-11 (PR #3664): effort none gave 0
    # reasoning tokens, while thinking:{type:disabled} was ignored.
    "StandardCompute": EXTRA_BODY_OPENROUTER,
    # Nodecode Cyber v1 (api.nodecode.ai/v1). Observed (2026-12-10 and 2026-12-12):
    #   - thinks by default (18-90 reasoning tokens on short arithmetic/logic prompts);
    #     top-level reasoning_effort none or minimal gives 0 reasoning tokens, while
    #     thinking:{type:disabled}, reasoning:{effort:none} and enable_thinking:false are
    #     ignored (200, still thinks);
    #   - reasoning_effort=low turns Focus thinking on; streamed thoughts arrive in
    #     delta.reasoning and content carries no think tags;
    #   - tools work together with reasoning_effort=low (two round trips, the assistant
    #     turn sent back without its reasoning), so it must not share OpenAI's constant:
    #     chat_tools_extra_body would drop Focus to none on every request with tools;
    #   - image_url vision input and response_format json_object work;
    #   - max_completion_tokens and max_tokens both cap reasoning + answer together;
    #   - a one-token cap without reasoning_effort (the settings page probe) answers 200 with
    #     finish_reason=length, an invalid key answers 401.
    "nodecode-cyber-v1": EXTRA_BODY_REASONING_EFFORT_NONE,
}


# Custom slots on the anthropic protocol: model -> (regular, focus) body where the registered
# one does not work. The Messages API client has no reasoning_effort field and drops it, so
# GLM-5.3 / 5.4 would run at their default max. Zhipu's Anthropic-compatible endpoint takes the
# thinking block instead and runs disabled as low (GLM Coding Plan docs for GLM-5.4, read
# 2026-12-26; not tested with a real key):
# https://docs.bigmodel.cn/cn/coding-plan/latest-model.md
ANTHROPIC_PROTOCOL_EXTRA_BODY: dict[str, tuple[dict, dict]] = {
    "glm-5.3": (EXTRA_BODY_CLAUDE, EXTRA_BODY_CLAUDE_THINKING),
    "glm-5.4": (EXTRA_BODY_CLAUDE, EXTRA_BODY_CLAUDE_THINKING),
}


def _anthropic_protocol_forms(model: str, dialect: str | None) -> tuple[dict, dict] | None:
    if normalize_api_dialect(dialect) != API_PROTOCOL_ANTHROPIC:
        return None
    return ANTHROPIC_PROTOCOL_EXTRA_BODY.get(model)


def get_extra_body(model: str, dialect: str | None = None) -> dict | None:
    """Return the extra_body config for the given model name.

    ``dialect`` (the slot's request dialect, see ``normalize_api_dialect``)
    lets a router provider map its own model id onto the registered upstream
    id (see ``ROUTER_REASONING``); without it the lookup is by model name only.

    Returns:
        The matching extra_body dict; an empty dict when the model needs no
        special config; None when model is empty.
    """
    if not model:
        return None
    forms = _anthropic_protocol_forms(model, dialect)
    if forms:
        return forms[0]
    return MODELS_EXTRA_BODY_MAP.get(resolve_router_model(model, dialect), {})


def get_agent_extra_body(model: str, dialect: str | None = None) -> dict | None:
    """Return extra_body for Agent calls based on a single global switch."""
    if not AGENT_USE_EXTRA_BODY:
        return None
    return get_extra_body(model, dialect)


# Focused cognition (thinking on) converts each provider's thinking-off extra_body to its thinking-on form.
# Key = off-constant id; value = matching on-constant, paired by API semantics rather than boolean flipping.
# Unlisted off constants (e.g. MiniMax reasoning_split, Step reasoning_effort=low)
# retain their values under focused cognition; non-thinking extras (e.g. step-2-mini's
# web_search tools) naturally remain outside this table and fall back to original values in MODELS_FOCUS_EXTRA_BODY_MAP,
# preserved unchanged.
_THINKING_ENABLE_FORM: dict[int, dict] = {
    id(EXTRA_BODY_OPENAI): EXTRA_BODY_OPENAI_THINKING,
    id(EXTRA_BODY_OPENAI_NATIVE): EXTRA_BODY_OPENAI_NATIVE_THINKING,
    id(EXTRA_BODY_OPENAI_NATIVE_MINIMAL): EXTRA_BODY_OPENAI_NATIVE_MINIMAL_THINKING,
    id(EXTRA_BODY_REASONING_EFFORT_NONE): EXTRA_BODY_OPENAI_NATIVE_THINKING,
    id(EXTRA_BODY_CLAUDE): EXTRA_BODY_CLAUDE_THINKING,
    id(EXTRA_BODY_GEMINI): EXTRA_BODY_GEMINI_THINKING,
    id(EXTRA_BODY_GEMINI_3): EXTRA_BODY_GEMINI_3_THINKING,
    id(EXTRA_BODY_GEMINI_3_MINIMAL): EXTRA_BODY_GEMINI_3_THINKING,
    id(EXTRA_BODY_OPENROUTER): EXTRA_BODY_OPENROUTER_THINKING,
    id(EXTRA_BODY_OPENROUTER_MINIMAL): EXTRA_BODY_OPENROUTER_THINKING,
    id(EXTRA_BODY_KIMI_K3): EXTRA_BODY_KIMI_K3_THINKING,
}

# model → focused-cognition extra_body, derived from MODELS_EXTRA_BODY_MAP with one shared model list
# to prevent drift: use paired on form if present, else original value (preserving web_search / MiniMax
# and Step low).
# Relies on MODELS_EXTRA_BODY_MAP values referencing module-level constants, allowing id pairing keys.
MODELS_FOCUS_EXTRA_BODY_MAP: dict[str, dict] = {
    model: _THINKING_ENABLE_FORM.get(id(body), body)
    for model, body in MODELS_EXTRA_BODY_MAP.items()
}


def focus_extra_body(model: str, dialect: str | None = None) -> dict | None:
    """extra_body for a Focus (thinking-on) turn.

    Regular turns send the provider's thinking-DISABLED extra_body (see
    ``MODELS_EXTRA_BODY_MAP``). A Focus turn flips each provider's thinking knob
    to its semantic ENABLED form — NOT by blindly dropping keys, but per the
    provider's own dialect (see ``_THINKING_ENABLE_FORM`` and the paired
    ``EXTRA_BODY_*_THINKING`` constants):
      - enable_thinking: False -> True                  (Qwen / Silicon / free OpenAI-shape)
      - thinking.type: disabled -> enabled              (GLM / Kimi K2 / Doubao / Claude / free)
      - thinking.disabled -> reasoning_effort: low      (Kimi K3; enabled alone runs at max)
      - thinking_budget: 0 -> 800 (low fixed budget)    (Gemini 2.5)
      - thinking_level low (kept minimal), include_thoughts->True (Gemini 3)
      - reasoning.effort: none|minimal -> low           (OpenRouter; minimal
        for Gemini 3.5+ there, which rejects none)
      - reasoning_effort: none|minimal -> low           (OpenAI native; the
        floor differs per model, low is the one both generations accept. Chat
        Completions requests with tools go back to none: ``chat_tools_extra_body``)
      - reasoning_effort: low kept (cannot disable)     (Step flash / step-5-preview /
        GLM-5.3 and 5.4; a router row with a higher focus effort sends that one)

    Provider extras that are NOT thinking knobs (e.g. ``step-2-mini``'s built-in
    ``web_search`` tools, MiniMax's reasoning_split, or Step's always-low
    reasoning_effort) are preserved unchanged.
    Returns ``None`` when the model has no registered extra_body."""
    if not model:
        return None
    forms = _anthropic_protocol_forms(model, dialect)
    if forms:
        return copy.deepcopy(forms[1])
    upstream = resolve_router_model(model, dialect)
    enabled = MODELS_FOCUS_EXTRA_BODY_MAP.get(upstream)
    if enabled and enabled == MODELS_EXTRA_BODY_MAP[upstream]:
        # One body for both modes: rewrite_router_reasoning could not tell a Focus turn
        # from a regular one, so the router row's own focus effort is applied here.
        config = router_reasoning_config(dialect)
        efforts = config.efforts.get(model) if config else None
        if efforts and efforts[0] != efforts[1]:
            return {"reasoning_effort": efforts[1]}
    # deepcopy: enabled is a shared module-level constant, possibly nested
    # (Gemini's thinking_config); a caller mutating the result must not poison
    # the registry. Cheap — focus_extra_body runs once per focus turn.
    return copy.deepcopy(enabled) if enabled else None


def chat_tools_extra_body(model: str, dialect: str | None, extra_body: dict | None) -> dict | None:
    """``extra_body`` of a Chat Completions request that carries tools.

    OpenAI's models take tools there only with ``reasoning_effort`` none, and
    answer 400 at any higher one (a Focus turn's low). Through the Responses
    API (ChatGPT plans) they take both, so this is not for those requests.
    The input is never mutated."""
    if (
        extra_body
        and extra_body.get("reasoning_effort") not in (None, "none")
        and MODELS_EXTRA_BODY_MAP.get(resolve_router_model(model, dialect)) is EXTRA_BODY_OPENAI_NATIVE
    ):
        return {**extra_body, "reasoning_effort": "none"}
    return extra_body


# Lowest reasoning effort each upstream vendor allows (owner-confirmed 2026-11-05). It is the
# vendor's rule, so every router-bound effort respects it even where a router accepts lower:
# Claude has no none / minimal; Gemini 3.x cannot turn thinking off (no none) and bottoms out
# at minimal, except the 3.x Pro models and gemini-3.7-flash / 3.8-flash at low; gemini-2.5-flash
# and gpt-5-nano at minimal. The Pro models are not registered; Opper returns the same 400 for
# them and 3.7-flash as for 3.8 (gemini/gemini-3-pro-preview is served by 3.1-pro-preview there).
# Gemini 3.x evidence (2026-11-06): Google's Gemini 3.5 Flash guide lists MINIMAL / LOW / MEDIUM /
# HIGH and the legacy thinking page marks minimal as an error on 3.8 Flash; Opper returns 400
# "does not support reasoning_effort minimal; use thinking_level (low, medium, high)" for 3.8 and
# reaches 0 reasoning tokens with minimal on 3-flash-preview / 3.1-flash-lite / 3.5 / 3.6 /
# 3.5-flash-lite. Matched on the upstream id with any router prefix ("google/", "gemini/",
# "anthropic/") stripped; exact ids win over prefixes; unlisted models have no floor.
REASONING_EFFORT_ORDER: tuple[str, ...] = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
UPSTREAM_REASONING_FLOOR: dict[str, str] = {
    "gemini-2.5-flash": "minimal",
    "gemini-3-pro-preview": "low",
    "gemini-3.1-pro-preview": "low",
    "gemini-3.7-flash": "low",
    "gemini-3.8-flash": "low",
    "gpt-5-nano": "minimal",
    "minimax-m3.1-flash": "low",
    # MiniMax M4 requires adaptive thinking and shares the Flash effort range.
    # https://platform.minimax.cn/docs/api-reference/text-openai-api
    "minimax-m4": "low",
}
UPSTREAM_REASONING_FLOOR_PREFIXES: tuple[tuple[str, str], ...] = (
    ("claude-", "low"),
    ("gemini-3", "minimal"),
    ("gemini-4", "low"),
)


def reasoning_effort_floor(model: str) -> str | None:
    """Lowest effort the model's upstream vendor accepts, or ``None`` if unrestricted."""
    # Router prefix and variant suffix ("google/…", "…:flex", "…:free") do not change the upstream model.
    # Case does not either: floor keys are lowercase, vendor ids may not be ("MiniMax-M3.1-Flash").
    upstream = (model or "").rsplit("/", 1)[-1].split(":", 1)[0].lower()
    floor = UPSTREAM_REASONING_FLOOR.get(upstream)
    if floor is not None:
        return floor
    for prefix, prefix_floor in UPSTREAM_REASONING_FLOOR_PREFIXES:
        if upstream.startswith(prefix):
            return prefix_floor
    return None


def clamp_reasoning_effort(model: str, effort: str) -> str:
    """Raise ``effort`` to the model's upstream floor; unknown levels pass through."""
    floor = reasoning_effort_floor(model)
    if floor is None or effort not in REASONING_EFFORT_ORDER:
        return effort
    if REASONING_EFFORT_ORDER.index(effort) < REASONING_EFFORT_ORDER.index(floor):
        return floor
    return effort


@dataclass(frozen=True)
class RouterReasoningConfig:
    """How one router host expects thinking to be expressed.

    The registry (``MODELS_EXTRA_BODY_MAP``) stays keyed by upstream / OpenRouter
    ids; a router row maps its own ids onto those entries and translates the
    registered body into the router's wire form."""

    # Router id prefixes stripped to find the registered upstream id.
    strip_prefixes: tuple[str, ...] = ()
    # Map dotted versions (claude-sonnet-5.5) onto the registered hyphen form.
    dotted_versions: bool = False
    # Router-to-registry renames applied after prefix stripping.
    model_aliases: dict[str, str] = field(default_factory=dict)
    # Translate OpenRouter's reasoning:{effort} into a top-level reasoning_effort.
    reasoning_to_top_level: bool = False
    # Router id -> (regular, focus) top-level reasoning_effort replacing the registered body.
    efforts: dict[str, tuple[str, str]] = field(default_factory=dict)


# Opper (api.opper.ai/v3/compat) honours only top-level reasoning_effort: thinking.type,
# extra_body.google.thinking_config, reasoning.effort and enable_thinking all return 200 but are
# ignored. Router id -> (regular, focus) effort, replacing the registered Google-dialect forms;
# gemini/-prefixed ids (the Opper catalogue form) resolve to the same registry entries.
# Observed (2026-11-05), then raised to UPSTREAM_REASONING_FLOOR:
#   - gemini-2.5-flash (bare id) ignores none / minimal (~2200 reasoning tokens on a hard prompt);
#     low is the lowest that works (~800). gemini/gemini-2.5-flash honours minimal (~0 tokens).
#   - 2.5-flash-lite reaches 0 with none. 3-flash-preview / 3.1-flash-lite / 3.5 / 3.6 reach 0
#     with none or minimal and sit on the minimal floor; 3.8-flash returns 400 on minimal and
#     barely reduces with none (~500, same as low), so it sits on low.
#   - Claude is not listed: 4.x does not think by default, 5.x keeps thinking under every effort
#     and thinking.type, and low turns thinking on for 4.x, so nothing is sent.
OPPER_REASONING_EFFORT: dict[str, tuple[str, str]] = {
    "gemini-2.5-flash": ("low", "low"),
    "gemini/gemini-2.5-flash": ("minimal", "low"),
    "gemini-2.5-flash-lite": ("none", "low"),
    "gemini/gemini-2.5-flash-lite": ("none", "low"),
    "gemini-3-flash-preview": ("minimal", "low"),
    "gemini/gemini-3-flash-preview": ("minimal", "low"),
    "gemini-3.1-flash-lite": ("minimal", "low"),
    "gemini/gemini-3.1-flash-lite": ("minimal", "low"),
    "gemini-3.5-flash": ("minimal", "low"),
    "gemini/gemini-3.5-flash": ("minimal", "low"),
    "gemini-3.5-flash-lite": ("minimal", "low"),
    "gemini/gemini-3.5-flash-lite": ("minimal", "low"),
    "gemini-3.6-flash": ("minimal", "low"),
    "gemini/gemini-3.6-flash": ("minimal", "low"),
    "gemini-3.7-flash": ("low", "low"),
    "gemini/gemini-3.7-flash": ("low", "low"),
    "gemini-3.8-flash": ("low", "low"),
    "gemini/gemini-3.8-flash": ("low", "low"),
    "gemini-4-hydrogen": ("low", "low"),
    "gemini/gemini-4-hydrogen": ("low", "low"),
}

# Hostname -> router row. OpenRouter needs none: its dialect is the registry's own form.
#   - Requesty documents a top-level reasoning_effort (https://docs.requesty.ai/features/reasoning).
#   - OrcaRouter passes each vendor's native knob through unchanged (official integration note,
#     2026-11-05): top-level reasoning_effort for OpenAI, a thinking block for Anthropic; OpenRouter's
#     reasoning:{...} and enable_thinking are ignored. Its Claude ids use OpenRouter naming
#     (anthropic/claude-sonnet-5.5), so they resolve to the native entries and send the native
#     thinking body. Not live-tested on Claude (paid models returned 402); verified only on the
#     free deepseek/deepseek-v4-flash-free, where thinking:{type:disabled} reached 0 reasoning tokens.
#     Its DeepSeek ids (deepseek/deepseek-v4-flash) resolve to the native DeepSeek entries the same
#     way; the free variant thinks by default and maps onto deepseek-v4-flash.
_REQUESTY_REASONING = RouterReasoningConfig(reasoning_to_top_level=True)
_OPPER_REASONING = RouterReasoningConfig(strip_prefixes=("gemini/",), efforts=OPPER_REASONING_EFFORT)
_ORCAROUTER_REASONING = RouterReasoningConfig(
    strip_prefixes=("anthropic/", "deepseek/"),
    dotted_versions=True,
    model_aliases={
        "claude-haiku-4-5": "claude-haiku-4-5-20251001",
        "deepseek-v4-flash-free": "deepseek-v4-flash",
    },
)
# Atlas Cloud (api.atlascloud.ai/v1) honours a different knob per upstream, so it has no host-wide
# conversion. Observed (2026-11-11, reasoning tokens on a short logic prompt):
#   - Gemini: top-level reasoning_effort works on every model; reasoning:{effort} is ignored on
#     2.5-flash / 2.5-flash-lite. 2.5-flash-lite does not think with none but does with minimal
#     (~400); 2.5-flash bottoms out at minimal (~350, ~1300 unset); 3.1-flash-lite / 3.5-flash
#     reach 0 with minimal; 3-flash-preview keeps thinking (~500-1000) under every knob;
#     3.8-flash returns 400 on none / minimal.
#   - DeepSeek (deepseek-ai/deepseek-v4-flash): only reasoning:{effort:none} reaches 0 (6/6);
#     top-level reasoning_effort, thinking.type and enable_thinking are ignored (6/6 still think),
#     so the registered OpenRouter body is sent unchanged.
#   - Claude: ids are dotted, some with a route suffix (-ccmax / -aws); the native thinking block
#     passes through on 5.x (haiku-5.5 and sonnet-5 honour {type:disabled}; sonnet-5.5 returns 400
#     on disabled and accepts between_tools), while reasoning_effort low / medium / high return 400
#     on 5.5. 4.x ignores the thinking block and does not think by default.
#   - max_completion_tokens and max_tokens both cap reasoning + answer; sending both returns 400.
ATLASCLOUD_REASONING_EFFORT: dict[str, tuple[str, str]] = {
    "google/gemini-2.5-flash": ("minimal", "low"),
    "google/gemini-2.5-flash-lite": ("none", "low"),
    "google/gemini-3-flash-preview": ("minimal", "low"),
    "google/gemini-3.1-flash-lite": ("minimal", "low"),
    "google/gemini-3.5-flash": ("minimal", "low"),
    # Atlas Cloud recognition default; not measured on Atlas, placed with 3.1-flash-lite /
    # 3.5-flash (0 reasoning tokens at minimal there) and on the Gemini 3.x minimal floor.
    "google/gemini-3.5-flash-lite": ("minimal", "low"),
    "google/gemini-3.8-flash": ("low", "low"),
    # Agent default; not measured on Atlas, placed on the Gemini 4 low floor.
    "google/gemini-4-hydrogen": ("low", "low"),
}
_ATLASCLOUD_REASONING = RouterReasoningConfig(
    strip_prefixes=("anthropic/",),
    dotted_versions=True,
    model_aliases={
        "claude-haiku-5-5-ccmax": "claude-haiku-5-5",
        "claude-sonnet-5-5-ccmax": "claude-sonnet-5-5",
        "claude-sonnet-5-aws": "claude-sonnet-5",
    },
    efforts=ATLASCLOUD_REASONING_EFFORT,
)
# MartLLM (api.martllm.com/v1). Observed (2026-12-05, reasoning tokens on a short logic prompt):
#   - DeepSeek (deepseek/deepseek-v4-flash) thinks by default (~90-160). Top-level
#     reasoning_effort and reasoning:{effort} work both ways (none -> 0, low -> ~80-100).
#     thinking:{type} and enable_thinking turn thinking off whatever their value, so the
#     registered native forms would leave Focus turns without thinking; the effort table
#     replaces them.
#   - Gemini honours the registered OpenRouter form: reasoning:{effort:minimal} keeps
#     3.1-flash-lite / 3.5-flash-lite at 0; 3-flash-preview still thinks (~450).
MARTLLM_REASONING_EFFORT: dict[str, tuple[str, str]] = {
    "deepseek/deepseek-v4-flash": ("none", "low"),
    # The memory / decision default; carried over from v4-flash, not measured yet.
    "deepseek/deepseek-v4.1-flash": ("none", "low"),
}
_MARTLLM_REASONING = RouterReasoningConfig(
    strip_prefixes=("deepseek/",),
    efforts=MARTLLM_REASONING_EFFORT,
)
# WorldRouter (inference-api.worldrouter.ai/v1). Observed (2026-12-06; Sonnet 5.5 on 2026-12-11):
#   - claude-sonnet-5-5:value-lite (the conversation / vision / agent default) takes between_tools,
#     with tools over two round trips and 0 reasoning tokens; aliasing it onto claude-sonnet-5-5
#     sends that. Focus sends the same.
#   - claude-sonnet-4-6:value-lite (the default before) does not think by default (0 reasoning tokens), accepts
#     thinking:{type:disabled} (200, 0 reasoning tokens), and turns thinking on with
#     thinking:{type:adaptive} (116-185 reasoning tokens on logic prompts) or top-level
#     reasoning_effort=low (22-125; reasoning_effort=none returns 400). Aliasing it onto
#     claude-sonnet-4-6 keeps regular turns explicitly disabled and matches native Claude /
#     OrcaRouter / Atlas Cloud on Focus (kept off until Claude gets an adaptive enable form
#     repo-wide, which this row then inherits). max_completion_tokens and max_tokens both
#     cap its output.
#   - deepseek-v4-flash already resolves to the native DeepSeek entry (thinking:{type:disabled}),
#     but WorldRouter ignores every thinking-off knob tried on it (18-40 reasoning tokens on a
#     short arithmetic prompt; 728-2250 on a ~2.6KB memory-extraction prompt) and silently
#     ignores max_completion_tokens, while max_tokens caps reasoning + content together and
#     can leave content empty under a tight cap. It stays the memory / recognition / decision
#     default for now; deepseek-v4-1-flash returned 403 and the v4.1 uncensored variant still
#     thinks (200-250 reasoning tokens).
_WORLDROUTER_REASONING = RouterReasoningConfig(
    strip_prefixes=("",),
    model_aliases={
        "claude-sonnet-5-5:value-lite": "claude-sonnet-5-5",
        "claude-sonnet-4-6:value-lite": "claude-sonnet-4-6",
    },
)
# Hopscotch (api.hopscotchlabs.ai/v1). Ids name the serving provider (z-ai/glm-5.3); a bare id
# returns 400. Observed (reasoning tokens, re-measured 2026-12-26):
#   - z-ai/glm-5.3 and z-ai/glm-5.3-flash think by default (120-170 on arithmetic, 350-870 and
#     9-18 s on a plain chat question). thinking:{type:disabled} and reasoning_effort=none return
#     400; reasoning:{effort:none} is ignored. Top-level reasoning_effort=low is the floor: 1-8
#     on chat and JSON extraction, 20-180 on logic / arithmetic; high gives 50-65 on arithmetic.
#   - Both are registered with reasoning_effort=low, which passes through as is; the effort
#     table raises Focus turns of glm-5.3 to high.
#   - Tools work with reasoning_effort low and high (finish_reason tool_calls).
#   - z-ai/glm-5.1 and z-ai/glm-5.2 accept the registered GLM forms: thinking:{type:disabled}
#     gives 0, thinking:{type:enabled} 120-400.
# Only these measured ids are aliased onto registry entries; any other z-ai/ id stays
# unregistered and sends no thinking body.
HOPSCOTCH_REASONING_EFFORT: dict[str, tuple[str, str]] = {
    "z-ai/glm-5.3": ("low", "high"),
}
_HOPSCOTCH_REASONING = RouterReasoningConfig(
    strip_prefixes=("",),
    model_aliases={
        "z-ai/glm-5.1": "glm-5.1",
        "z-ai/glm-5.2": "glm-5.2",
        "z-ai/glm-5.3": "glm-5.3",
        "z-ai/glm-5.3-flash": "glm-5.3-flash",
    },
    efforts=HOPSCOTCH_REASONING_EFFORT,
)
# QuickSilver Pro (api.quicksilverpro.io/v1). Ids are bare. Observed (2026-12-31, reasoning tokens
# on a short arithmetic prompt):
#   - deepseek-v4.1-flash-1214 thinks by default (37-54). thinking:{type:disabled} and
#     enable_thinking:false are ignored (38-71); top-level reasoning_effort=none gives 0 and low
#     keeps thinking on (43-51), so the effort table replaces the native DeepSeek form.
#   - deepseek-v4.1-flash-1017, deepseek-v4.1-flash and deepseek-v4-flash behave the same: none
#     gives 0, thinking:{type:disabled} is ignored (20-88), low keeps thinking on (19-132).
#   - deepseek-v4-pro does not think by default and takes thinking:{type:disabled}, so it keeps
#     its registered form.
#   - Gemini ids reject Google's extra_body.google form with 400 "Unsupported request field(s)"
#     and take a top-level reasoning_effort, placed on the upstream floor.
#   - GLM-5.3 / 5.4, Kimi K3.1 Pro, Qwen4-Max and GPT-6 Luna accept their registered forms.
QUICKSILVERPRO_REASONING_EFFORT: dict[str, tuple[str, str]] = {
    "deepseek-v4.1-flash-1214": ("none", "low"),
    "deepseek-v4.1-flash-1017": ("none", "low"),
    "deepseek-v4.1-flash": ("none", "low"),
    "deepseek-v4-flash": ("none", "low"),
    "gemini-3.5-flash-lite": ("minimal", "low"),
    "gemini-4-hydrogen": ("low", "low"),
}
_QUICKSILVERPRO_REASONING = RouterReasoningConfig(
    strip_prefixes=("",),
    model_aliases={
        "deepseek-v4.1-flash-1214": "deepseek-v4.1-flash",
        "deepseek-v4.1-flash-1017": "deepseek-v4.1-flash",
    },
    efforts=QUICKSILVERPRO_REASONING_EFFORT,
)
# Subscription plan gateways that list upstream models under their own ids. They pass
# the vendor's thinking knob through (assumed; not yet tested with real plan keys), so
# only the ids are mapped onto registry entries; the body is sent unchanged.
_TENCENT_TOKEN_PLAN_REASONING = RouterReasoningConfig(
    strip_prefixes=("",),
    model_aliases={
        "deepseek-v4.1-flash-1017": "deepseek-v4.1-flash",
        "deepseek-v4-pro-0813": "deepseek-v4-pro",
        "minimax-m3": "MiniMax-M3",
        "minimax-m3.1-flash": "MiniMax-M3.1-Flash",
    },
)
_LOWERCASE_MINIMAX_REASONING = RouterReasoningConfig(
    strip_prefixes=("",),
    model_aliases={
        "minimax-m3": "MiniMax-M3",
        "minimax-m3.1-flash": "MiniMax-M3.1-Flash",
    },
)

# Request dialect -> router row. The dialect is the provider the user chose for
# the slot (``normalize_api_dialect``); a custom slot's protocol never selects a
# router row. OpenRouter needs none: its dialect is the registry's own form.
ROUTER_REASONING: dict[str, RouterReasoningConfig] = {
    "requesty": _REQUESTY_REASONING,
    "opper": _OPPER_REASONING,
    "orcarouter": _ORCAROUTER_REASONING,
    "atlascloud": _ATLASCLOUD_REASONING,
    "martllm": _MARTLLM_REASONING,
    "worldrouter": _WORLDROUTER_REASONING,
    "hopscotch": _HOPSCOTCH_REASONING,
    "quicksilverpro": _QUICKSILVERPRO_REASONING,
    "tencent_token_plan": _TENCENT_TOKEN_PLAN_REASONING,
    "ollama_cloud": _LOWERCASE_MINIMAX_REASONING,
    "opencode_go": _LOWERCASE_MINIMAX_REASONING,
}


def router_reasoning_config(dialect: str | None) -> RouterReasoningConfig | None:
    """Router row for a request dialect, or ``None`` when it is not a router."""
    return ROUTER_REASONING.get(normalize_api_dialect(dialect))


def resolve_router_model(model: str, dialect: str | None) -> str:
    """Registry id for ``model`` as named by the ``dialect``'s router.

    Returns ``model`` unchanged when it is registered as is, when the dialect
    is not a router in ``ROUTER_REASONING``, or when no registered id matches."""
    config = router_reasoning_config(dialect)
    if config is None or not model or model in MODELS_EXTRA_BODY_MAP:
        return model
    for prefix in config.strip_prefixes:
        if model.startswith(prefix):
            upstream = model[len(prefix):]
            if config.dotted_versions:
                upstream = upstream.replace(".", "-")
            upstream = config.model_aliases.get(upstream, upstream)
            if upstream in MODELS_EXTRA_BODY_MAP:
                return upstream
    return model


def rewrite_router_reasoning(
    dialect: str | None, model: str, extra_body: dict | None,
) -> tuple[dict | None, str | None]:
    """Translate a registered thinking body into a router's top-level ``reasoning_effort``.

    Applies the dialect's ``ROUTER_REASONING`` row: OpenRouter's
    ``reasoning:{effort}`` becomes a top-level effort, or, for models in the
    row's ``efforts`` table, the model's registered regular (thinking-off) or
    focus (thinking-on) knob is replaced by the effort for that mode. The
    returned effort is raised to the upstream floor. Other keys are preserved,
    an explicit ``reasoning_effort`` already in ``extra_body`` wins, and the
    input dict is never mutated. Returns ``(extra_body, None)`` when nothing
    applies."""
    config = router_reasoning_config(dialect)
    if config is None or not extra_body:
        return extra_body, None
    effort = None
    if config.reasoning_to_top_level:
        reasoning = extra_body.get("reasoning")
        if isinstance(reasoning, dict) and set(reasoning) == {"effort"}:
            extra_body = dict(extra_body)
            extra_body.pop("reasoning")
            effort = extra_body.pop("reasoning_effort", reasoning["effort"])
    efforts = config.efforts.get(model)
    if efforts:
        upstream = resolve_router_model(model, dialect)
        forms = (
            (MODELS_EXTRA_BODY_MAP.get(upstream), efforts[0]),
            (MODELS_FOCUS_EXTRA_BODY_MAP.get(upstream), efforts[1]),
        )
        for form, form_effort in forms:
            if form and all(k in extra_body and extra_body[k] == v for k, v in form.items()):
                extra_body = {k: v for k, v in extra_body.items() if k not in form}
                if "reasoning_effort" not in extra_body:
                    effort = form_effort
                break
    if effort is None:
        return extra_body, None
    return extra_body, clamp_reasoning_effort(model, effort)


# Interface protocol a user picks for a hand-entered ("custom") API slot.
# The empty value is the plain OpenAI-compatible default and rewrites nothing.
# ``anthropic`` / ``gemini`` / ``dashscope`` speak like Anthropic's Messages API,
# Google's Gemini API and Alibaba DashScope (Bailian) do at their official
# addresses. ``chat_template`` is the local inference engines (llama.cpp
# ``--jinja``, vLLM, SGLang) that read the thinking switch only from the chat
# template's kwargs, ``{"chat_template_kwargs": {"enable_thinking": ...}}``; the
# top-level knobs of hosted providers are ignored there. The protocol comes only
# from the user's explicit choice, never from the address or the model name.
API_PROTOCOL_DEFAULT = ""
API_PROTOCOL_ANTHROPIC = "anthropic"
API_PROTOCOL_GEMINI = "gemini"
API_PROTOCOL_DASHSCOPE = "dashscope"
API_PROTOCOL_CHAT_TEMPLATE = "chat_template"
API_PROTOCOLS: tuple[str, ...] = (
    API_PROTOCOL_DEFAULT,
    API_PROTOCOL_ANTHROPIC,
    API_PROTOCOL_GEMINI,
    API_PROTOCOL_DASHSCOPE,
    API_PROTOCOL_CHAT_TEMPLATE,
)
# Text-model slots (core_config.json field prefixes) that carry
# ``{prefix}ModelApiProtocol``; the realtime, TTS, image and ASR slots speak
# other wire protocols and have no such field.
API_PROTOCOL_SLOT_PREFIXES: tuple[str, ...] = (
    "conversation", "memory", "recognition", "decision", "agent", "agentAdvanced",
    "agentSmall", "gameMain", "gameSummary", "gameRecognition",
)
# Slots whose stored protocol the runtime reads. The vision slot has no
# settings card any more, but an old custom vision slot still sends requests:
# migration gives it a protocol the page neither shows nor posts.
API_PROTOCOL_RUNTIME_SLOT_PREFIXES: tuple[str, ...] = API_PROTOCOL_SLOT_PREFIXES + ("vision",)


def normalize_api_protocol(value: Any) -> str:
    """Return a known protocol value; anything unknown is the default (no rewriting).

    This is the stored per-slot setting (``{prefix}ModelApiProtocol``) and only
    ever holds one of ``API_PROTOCOLS``. The runtime request dialect, which may
    also be a provider key, goes through ``normalize_api_dialect``."""
    protocol = str(value or "").strip().lower()
    return protocol if protocol in API_PROTOCOLS else API_PROTOCOL_DEFAULT


# Request dialect: what ``get_model_api_config`` puts under ``api_protocol``
# and the request-shaping helpers below take. A custom slot's dialect is its
# protocol (``API_PROTOCOLS``); every other text slot's is the key of the
# provider the user chose (``deepseek``, ``qwen_intl``, ``claude``, a
# subscription plan id such as ``bailian_token_plan``, ...). Provider-specific
# behaviour is looked up by that key in the tables below, never by the address.
# Empty means unknown / plain OpenAI-compatible.
def normalize_api_dialect(value: Any) -> str:
    """Return the request dialect as a lookup key ('' when unset)."""
    return str(value or "").strip().lower()


# Dialects that speak the Anthropic Messages API: the named Claude provider, the
# custom ``anthropic`` protocol, and Kimi Code (assist provider and plan).
ANTHROPIC_OFFICIAL_DIALECTS: frozenset[str] = frozenset({"claude", API_PROTOCOL_ANTHROPIC})
KIMI_CODE_DIALECT = "kimi_code"
# Kimi Code answers only its coding client; see the AstrBot / LingChat implementations.
KIMI_CODE_USER_AGENT = "claude-code/0.1.0"
ANTHROPIC_MESSAGES_DIALECTS: frozenset[str] = ANTHROPIC_OFFICIAL_DIALECTS | {KIMI_CODE_DIALECT}


def is_anthropic_official_dialect(dialect: Any) -> bool:
    """Requests in Anthropic's own dialect (``api.anthropic.com`` behaviour)."""
    return normalize_api_dialect(dialect) in ANTHROPIC_OFFICIAL_DIALECTS


def is_kimi_code_dialect(dialect: Any) -> bool:
    """Requests to Kimi Code's Anthropic-protocol coding endpoint."""
    return normalize_api_dialect(dialect) == KIMI_CODE_DIALECT


def is_kimi_code_coding_url(base_url: Any) -> bool:
    """Kimi Code's coding endpoint (api.kimi.com / api.kimi.ai, path ``/coding``).

    The one address check left for request shaping: a hand-entered slot (the
    custom ``anthropic`` protocol, a manual plugin ``anthropic_messages``
    slot) has no Kimi Code protocol to pick, and Kimi Code answers only the
    coding client's User-Agent. The named Kimi Code provider and plan do not
    need it (their dialect says so); its regions and models are not all
    offered there, so these slots cannot always switch to it.
    """
    from urllib.parse import urlparse

    raw = str(base_url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw if "://" in raw else f"//{raw}")
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    return host in ("api.kimi.com", "api.kimi.ai") and parsed.path.rstrip("/") == "/coding"


def custom_slot_dialect(protocol: Any, base_url: Any) -> str:
    """Request dialect of a hand-entered (custom) slot: its protocol, except that
    the ``anthropic`` protocol on Kimi Code's coding endpoint is Kimi Code.

    Shared by the runtime slot resolution and the settings page probes
    (connectivity test, model list), so they send the same requests. Only the
    custom protocols count (anything else is the default, as when stored): a
    built-in provider key is never a custom slot's protocol."""
    dialect = normalize_api_protocol(protocol)
    if dialect == API_PROTOCOL_ANTHROPIC and is_kimi_code_coding_url(base_url):
        return KIMI_CODE_DIALECT
    return dialect


def is_anthropic_messages_dialect(dialect: Any) -> bool:
    """Requests that use the Anthropic Messages API wire format."""
    return normalize_api_dialect(dialect) in ANTHROPIC_MESSAGES_DIALECTS


def is_gemini_native_dialect(dialect: Any) -> bool:
    """Requests in Google's own Gemini dialect (the named provider or the protocol)."""
    return normalize_api_dialect(dialect) == API_PROTOCOL_GEMINI


def apply_api_protocol_thinking(
    api_protocol: Any, body: dict | None, *, thinking_on: bool = False,
) -> dict | None:
    """Write the thinking switch the way the slot's protocol expects it.

    Only ``chat_template`` changes anything: ``chat_template_kwargs.enable_thinking``
    is set to ``thinking_on`` (False on regular turns, True on Focus turns). An
    ``enable_thinking`` the caller already put inside ``chat_template_kwargs``
    wins, then an explicit top-level ``enable_thinking`` (a registered model's
    own knob), then ``thinking_on``. Other kwargs entries are kept, the top-level
    ``enable_thinking`` stays where it is, and the input is never mutated. For
    every other protocol the input object is returned as is.

    A ``thinking_on=True`` caller must also pass the Focus form of the body
    (``focus_extra_body``): a registered model's top-level ``enable_thinking``
    outranks ``thinking_on``, so the regular (thinking-off) body would keep
    thinking off."""
    if normalize_api_protocol(api_protocol) != API_PROTOCOL_CHAT_TEMPLATE:
        return body
    existing = (body or {}).get("chat_template_kwargs")
    if existing is not None and not isinstance(existing, dict):
        # A caller-supplied value of another shape is theirs to keep.
        return body
    kwargs = dict(existing or {})
    if "enable_thinking" not in kwargs:
        kwargs["enable_thinking"] = (
            body["enable_thinking"] if body and "enable_thinking" in body else bool(thinking_on)
        )
    rewritten = dict(body or {})
    rewritten["chat_template_kwargs"] = kwargs
    return rewritten


# Background memory calls intentionally enabling thinking (review, signal detection, refine, reflection synthesis, etc.) normally omit
# extra_body to use native reasoning, which often runs unbounded until output limits or timeout; therefore
# explicitly reduce effort per endpoint (CacheProviderConfig.memory_thinking_extra_body).
# Thinking controls use **endpoint** dialect rather than model dialect: the same deepseek-v4-flash accepts
# reasoning_effort officially, while Bailian recognizes only thinking_budget (reasoning_effort is ignored, increasing thinking
# to 6.4k–7.6k). Endpoint registration also naturally matches snapshots such as deepseek-v4-flash-0731.
# Observed (2026-10-07/08, same reasoning problem / signal-detection prompt):
#   - Official DeepSeek: default thinking 5.4k–6.5k; reasoning_effort=low reduces to 2.0k–2.4k
#     (minimal instead gives unstable 3.4k–4.2k, unused). Thinking defaults on; no need to send thinking again.
#   - Bailian (DashScope): thinking_budget works precisely for qwen3.7/3.8, omni, max, and hosted
#     DeepSeek; it has no effect or error on non-thinking models (qwen-plus), nor does it
#     enable thinking. Without parameters, qwen3.7-flash reaches 8192 thinking tokens and DeepSeek snapshots 12k.
#   - SiliconFlow: max_tokens caps content only; absent controls, thinking runs until request timeout. Require
#     enable_thinking + thinking_budget for a cap (thinking_budget alone disables DeepSeek
#     thinking). Non-thinking models (Ling-mini-2.0 / Qwen2.5-7B-Instruct /
#     GLM-4-9B-0414 / DeepSeek-V3) ignore enable_thinking without errors or reasoning;
#     tested hybrid models (Qwen3-8B, DeepSeek-V3.2 / V4-Flash, Qwen3.5) natively default thinking on,
#     so endpoint-level parameters do not enable previously disabled thinking (2026-10-08).
# Use the shared output-guard budget, reserving at least half of 8192 tokens for JSON content.
# Unregistered endpoints remain unchanged (None = omit extra_body = native thinking).
EXTRA_BODY_DEEPSEEK_MEMORY_THINKING = {"reasoning_effort": "low"}
EXTRA_BODY_DASHSCOPE_MEMORY_THINKING = {"thinking_budget": 4096}
EXTRA_BODY_SILICON_MEMORY_THINKING = {"enable_thinking": True, "thinking_budget": 4096}
# Kimi (api.moonshot.cn): K3 always thinks and defaults to reasoning_effort=max, so native
# thinking on memory calls runs at max. The documented low effort bounds it; kimi-k2.6
# accepts the field without error (observed 2026-11-22).
# Documentation: https://platform.kimi.com/docs/guide/use-reasoning-effort
EXTRA_BODY_KIMI_MEMORY_THINKING = {"reasoning_effort": "low"}
# GLM Coding Plan: its models (GLM-5.4 / 5.3 / 5.3-Flash) always think, at max unless told
# otherwise; plan requests take low as low (docs read 2026-12-27, not tested with a real key).
# https://docs.bigmodel.cn/cn/guide/capabilities/thinking.md
EXTRA_BODY_GLM_PLAN_MEMORY_THINKING = {"reasoning_effort": "low"}
# QuickSilver Pro (observed 2026-12-31, history review of 6-150 turns, cap 8192): gpt-6-luna, the
# memory default, uses 226-662 reasoning tokens at low against 2129 unset, and all 9 replies were
# whole JSON. deepseek-v4.1-flash-1214 and qwen4-35b-a3b think 1.9k-8k there at any effort above
# none and sometimes run into the cap, so neither is the memory default. Every chat model in the
# public catalog answered 200 to reasoning_effort=low the same day, Claude, Gemini, Grok, GLM, Kimi,
# MiniMax, MiMo, Mistral, Qwen and GPT included.
EXTRA_BODY_QUICKSILVERPRO_MEMORY_THINKING = {"reasoning_effort": "low"}


def memory_thinking_extra_body(dialect: str | None, output_cap: int) -> dict | None:
    """extra_body for a memory call that deliberately keeps thinking on.

    Resolved per request dialect (see ``DIALECT_MEMORY_THINKING_EXTRA_BODY``, then
    ``CacheProviderConfig.memory_thinking_extra_body``).
    ``None`` means "send no extra_body" (the model's native thinking), which is
    what those call sites did before. A ``thinking_budget`` is clamped to half
    of ``output_cap`` so the answer keeps room when the request falls back to
    a smaller cap on endpoints where the cap bounds thinking + answer."""
    body = DIALECT_MEMORY_THINKING_EXTRA_BODY.get(normalize_api_dialect(dialect))
    if body is None:
        provider = resolve_cache_provider(dialect)
        body = provider.memory_thinking_extra_body if provider is not None else None
    if not body:
        return None
    body = copy.deepcopy(body)
    if "thinking_budget" in body:
        body["thinking_budget"] = min(body["thinking_budget"], max(1, output_cap // 2))
    return body


def leaks_thinking_in_content(model: str) -> bool:
    """True for models that stream chain-of-thought into ``content`` (not the
    separate ``reasoning_content`` field), which a Focus (thinking-on) turn
    would otherwise speak aloud.

    Only the Qwen3.5/3.6/3.7 *hybrid* models do this — they emit the whole CoT
    into ``content`` terminated by a lone ``</think>`` (see the leak note in
    ``utils.llm_client``). The ``qwen3-vl-*`` vision models route reasoning to
    ``reasoning_content`` and stay clean, so they are excluded. Used to gate
    ``utils.llm_client.ThinkingStreamStripper`` onto the streaming path so clean
    providers keep streaming untouched."""
    m = (model or "").lower()
    if "vl" in m:
        return False
    # qwen3.8 is deliberately absent: on DashScope it streams reasoning via
    # ``reasoning_content`` with a clean ``content`` (checked 2026-09-27), and
    # the stripper would hold a clean Focus answer until the end of the stream.
    # qwen3.8-omni-flash behaves the same with thinking on + streaming (checked
    # 2026-10-08: reasoning only in ``reasoning_content``, no think tags in content).
    return any(tag in m for tag in ("qwen3.5", "qwen3.6", "qwen3.7"))


# ────────────────────────────────────────────────────────────────
# Cache Provider configuration (verified by tests/unit/test_explicit_prompt_cache.py).
# ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class CacheProviderConfig:
    """Context Cache behavior description for a single provider."""

    provider_id: str
    name: str
    base_url: str                   # Typical complete URL (tests/documentation).
    # Address pattern the pre-dialect lookup matched on; read only by
    # utils.config_manager.legacy_endpoint_dialect (config migration, tests).
    base_url_pattern: str
    cache_mode: str                 # "session" | "auto" | "upstream"
    requires_header: bool
    # Whether request body needs body-level cache markers (Anthropic-style
    # cache_control: {"type": "ephemeral"}). Independent of requires_header:
    # providers may need neither, either one, or both. get_cache_kwargs reports
    # this provider/model capability as enable_cache_control, while
    # create_chat_llm activates it on ChatOpenAI only when callers opt in via
    # explicit_cache=True or cache_conversation=True.
    #
    # Warning: never enable this for Anthropic's own OpenAI-compatible endpoint (api.anthropic.com via OpenAI
    # SDK; see utils.llm_client.create_chat_llm's anthropic branch): that compatibility
    # layer lacks prompt caching and silently ignores injected cache_control, reporting caching enabled
    # with zero hits. For body-level caching use native Messages API, or a gateway explicitly supporting
    # this OpenAI-wire cache_control shape (Anthropic-compat / OpenRouter, etc.) before enabling.
    requires_body_flag: bool = False
    header_name: str | None = None
    header_value: str | None = None
    min_cache_tokens: int = 1024
    cached_token_field: str = "prompt_tokens_details.cached_tokens"
    auto_cache: bool = True
    cache_price: float = 0.10
    creation_price: float = 0.10
    # Output-limit field for OpenAI-compatible requests; provider semantics differ between the two fields
    # (observed 2026-10-07, thinking enabled):
    #   - max_completion_tokens: new OpenAI specification caps thinking + content together.
    #     Official DeepSeek / GLM / SiliconFlow **silently ignore** it, rendering the cap ineffective.
    #   - max_tokens: legacy field. DeepSeek / GLM cap total output; DashScope, Doubao,
    #     SiliconFlow cap content only, leaving thinking unlimited; newer OpenAI models return 400.
    # Therefore default to max_completion_tokens, using max_tokens only for providers that reject/ignore it.
    # Never send both: Doubao / Gemini / OpenAI return 400.
    # Observed for both Qwen and DeepSeek on Bailian (DashScope): max_completion_tokens caps total output
    # (2026-10-08), so default is correct without registration.
    token_limit_field: str = "max_completion_tokens"
    # Memory-system thinking-enabled calls use this extra_body to reduce thinking (endpoint dialect; see
    # observations above memory_thinking_extra_body); None = native thinking.
    memory_thinking_extra_body: dict | None = None
    body_flag_model_prefixes: tuple[str, ...] = ()
    body_flag_model_excludes: tuple[str, ...] = ()

    def supports_body_cache_for_model(self, model: str | None) -> bool:
        """Return whether body-level cache_control is safe/supported for ``model``."""
        if not self.requires_body_flag:
            return False
        if not self.body_flag_model_prefixes and not self.body_flag_model_excludes:
            return True
        if not model:
            return False
        normalized = model.strip().lower()
        if not normalized:
            return False
        if self.body_flag_model_prefixes and not any(
            normalized.startswith(prefix) for prefix in self.body_flag_model_prefixes
        ):
            return False
        if self.body_flag_model_excludes and any(
            token in normalized for token in self.body_flag_model_excludes
        ):
            return False
        return True

    # Support dictionary-style config["xxx"] access in tests.
    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


_DASHSCOPE_EXPLICIT_CACHE_PREFIXES: tuple[str, ...] = ("qwen",)
_DASHSCOPE_EXPLICIT_CACHE_EXCLUDES: tuple[str, ...] = (
    "long",
    "ocr",
    "audio",
    "tts",
    "asr",
    "-mt",
)


CACHE_PROVIDERS: dict[str, CacheProviderConfig] = {
    # Requests pick a row by dialect (DIALECT_CACHE_PROVIDER below). The order
    # matters only to the pre-dialect address lookup kept for config migration
    # (utils.config_manager.legacy_endpoint_dialect): qwen_intl / qwen_us /
    # qwen_coding_intl must precede qwen so regional and coding hostnames match
    # their own entries before dashscope.aliyuncs.com; qwen_token_plan* use
    # maas.aliyuncs.com and sit alongside them for grouping.
    #
    # DashScope implicit cache hit rate is very low in practice, so DashScope
    # OpenAI-compatible entries advertise requires_body_flag=True for explicit
    # cache_control: {"type": "ephemeral"} breakpoints, further gated by
    # body_flag_model_prefixes/excludes. create_chat_llm activates
    # enable_cache_control only for multi-turn opt-in callers (explicit_cache=True)
    # so one-shot calls do not pay explicit cache-write charges.
    #
    # Live China Mainland verification (2026-11-28 & 2026-11-30, dashscope.aliyuncs.com):
    #   - qwen3.8-flash: explicit cache_control hits ~100% of marked prefix (vs
    #     ~67% implicit); DashScope applies breakpoints at message boundaries, so
    #     static and dynamic system text must split into separate system messages.
    #   - qwen3.8-omni-flash: accepts cache_control (HTTP 200) and falls back to
    #     implicit caching with no explicit cache-write charge.
    #   - qwen3-vl-plus, kimi-k3.1-pro, deepseek-v4.1-flash, glm-5.3, MiniMax-M2.5:
    #     dual system + array content + cache_control return HTTP 200 (2026-11-30);
    #     third-party SKUs stay off the qwen allowlist until multi-turn billing/hit
    #     behavior is verified.
    #   - qwen-long: dual plain system returns HTTP 200, but array content blocks
    #     return HTTP 400 (Input should be a valid string); excluded explicitly.
    #   - x-dashscope-session-cache: enable is a verified no-op on Chat Completions
    #     (both implicit and explicit) and is retained here for compatibility.
    "qwen_intl": CacheProviderConfig(
        provider_id="qwen_intl",
        memory_thinking_extra_body=EXTRA_BODY_DASHSCOPE_MEMORY_THINKING,
        name="阿里云 DashScope (Intl)",
        base_url="https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        base_url_pattern="dashscope-intl.aliyuncs.com",
        cache_mode="session",
        requires_header=True,
        requires_body_flag=True,
        body_flag_model_prefixes=_DASHSCOPE_EXPLICIT_CACHE_PREFIXES,
        body_flag_model_excludes=_DASHSCOPE_EXPLICIT_CACHE_EXCLUDES,
        header_name="x-dashscope-session-cache",
        header_value="enable",
        min_cache_tokens=1024,
        auto_cache=True,
        cache_price=0.10,
        creation_price=1.25,
        cached_token_field="prompt_tokens_details.cached_tokens",
    ),
    "qwen_us": CacheProviderConfig(
        provider_id="qwen_us",
        memory_thinking_extra_body=EXTRA_BODY_DASHSCOPE_MEMORY_THINKING,
        name="阿里云 DashScope (US)",
        base_url="https://dashscope-us.aliyuncs.com/compatible-mode/v1",
        base_url_pattern="dashscope-us.aliyuncs.com",
        cache_mode="session",
        requires_header=True,
        requires_body_flag=True,
        body_flag_model_prefixes=_DASHSCOPE_EXPLICIT_CACHE_PREFIXES,
        body_flag_model_excludes=_DASHSCOPE_EXPLICIT_CACHE_EXCLUDES,
        header_name="x-dashscope-session-cache",
        header_value="enable",
        min_cache_tokens=1024,
        auto_cache=True,
        cache_price=0.10,
        creation_price=1.25,
        cached_token_field="prompt_tokens_details.cached_tokens",
    ),
    "qwen_coding_intl": CacheProviderConfig(
        provider_id="qwen_coding_intl",
        memory_thinking_extra_body=EXTRA_BODY_DASHSCOPE_MEMORY_THINKING,
        name="阿里云 DashScope Coding Plan (Intl)",
        base_url="https://coding-intl.dashscope.aliyuncs.com/v1",
        base_url_pattern="coding-intl.dashscope.aliyuncs.com",
        cache_mode="session",
        requires_header=True,
        requires_body_flag=True,
        body_flag_model_prefixes=_DASHSCOPE_EXPLICIT_CACHE_PREFIXES,
        body_flag_model_excludes=_DASHSCOPE_EXPLICIT_CACHE_EXCLUDES,
        header_name="x-dashscope-session-cache",
        header_value="enable",
        min_cache_tokens=1024,
        auto_cache=True,
        cache_price=0.10,
        creation_price=1.25,
        cached_token_field="prompt_tokens_details.cached_tokens",
    ),
    "qwen_token_plan_intl": CacheProviderConfig(
        provider_id="qwen_token_plan_intl",
        memory_thinking_extra_body=EXTRA_BODY_DASHSCOPE_MEMORY_THINKING,
        name="阿里云百炼 Token Plan (Intl)",
        base_url="https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
        base_url_pattern="token-plan.ap-southeast-1.maas.aliyuncs.com",
        cache_mode="session",
        requires_header=True,
        requires_body_flag=True,
        body_flag_model_prefixes=_DASHSCOPE_EXPLICIT_CACHE_PREFIXES,
        body_flag_model_excludes=_DASHSCOPE_EXPLICIT_CACHE_EXCLUDES,
        header_name="x-dashscope-session-cache",
        header_value="enable",
        min_cache_tokens=1024,
        auto_cache=True,
        cache_price=0.10,
        creation_price=1.25,
        cached_token_field="prompt_tokens_details.cached_tokens",
    ),
    "qwen_token_plan": CacheProviderConfig(
        provider_id="qwen_token_plan",
        memory_thinking_extra_body=EXTRA_BODY_DASHSCOPE_MEMORY_THINKING,
        name="阿里云百炼 Token Plan",
        base_url="https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
        base_url_pattern="token-plan.cn-beijing.maas.aliyuncs.com",
        cache_mode="session",
        requires_header=True,
        requires_body_flag=True,
        body_flag_model_prefixes=_DASHSCOPE_EXPLICIT_CACHE_PREFIXES,
        body_flag_model_excludes=_DASHSCOPE_EXPLICIT_CACHE_EXCLUDES,
        header_name="x-dashscope-session-cache",
        header_value="enable",
        min_cache_tokens=1024,
        auto_cache=True,
        cache_price=0.10,
        creation_price=1.25,
        cached_token_field="prompt_tokens_details.cached_tokens",
    ),
    "qwen": CacheProviderConfig(
        provider_id="qwen",
        memory_thinking_extra_body=EXTRA_BODY_DASHSCOPE_MEMORY_THINKING,
        name="阿里云 DashScope",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        base_url_pattern="dashscope.aliyuncs.com",
        cache_mode="session",
        requires_header=True,
        requires_body_flag=True,
        body_flag_model_prefixes=_DASHSCOPE_EXPLICIT_CACHE_PREFIXES,
        body_flag_model_excludes=_DASHSCOPE_EXPLICIT_CACHE_EXCLUDES,
        header_name="x-dashscope-session-cache",
        header_value="enable",
        min_cache_tokens=1024,
        auto_cache=True,
        cache_price=0.10,
        creation_price=1.25,
        cached_token_field="prompt_tokens_details.cached_tokens",
    ),
    "openai": CacheProviderConfig(
        provider_id="openai",
        name="OpenAI",
        base_url="https://api.openai.com/v1",
        base_url_pattern="api.openai.com",
        cache_mode="auto",
        requires_header=False,
        min_cache_tokens=1024,
        cached_token_field="prompt_tokens_details.cached_tokens",
    ),
    "glm": CacheProviderConfig(
        provider_id="glm",
        name="智谱 GLM",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        base_url_pattern="open.bigmodel.cn",
        cache_mode="auto",
        requires_header=False,
        min_cache_tokens=1024,
        cached_token_field="cached_tokens",
        token_limit_field="max_tokens",
    ),
    # Zhipu international (Z.ai): same API as open.bigmodel.cn, also silently ignores
    # max_completion_tokens (observed 2026-10-08: glm-5.1 emitted 1,434 with cap 300).
    "glm_intl": CacheProviderConfig(
        provider_id="glm_intl",
        name="Z.ai GLM (Intl)",
        base_url="https://api.z.ai/api/paas/v4",
        base_url_pattern="api.z.ai",
        cache_mode="auto",
        requires_header=False,
        min_cache_tokens=1024,
        cached_token_field="cached_tokens",
        token_limit_field="max_tokens",
    ),
    "step": CacheProviderConfig(
        provider_id="step",
        name="阶跃星辰 Step",
        base_url="https://api.stepfun.com/v1",
        base_url_pattern="api.stepfun.com",
        cache_mode="auto",
        requires_header=False,
        min_cache_tokens=1024,
        cached_token_field="cached_tokens",
    ),
    "silicon": CacheProviderConfig(
        provider_id="silicon",
        memory_thinking_extra_body=EXTRA_BODY_SILICON_MEMORY_THINKING,
        name="硅基流动 Silicon",
        base_url="https://api.siliconflow.cn/v1",
        base_url_pattern="api.siliconflow.cn",
        cache_mode="upstream",
        requires_header=False,
        min_cache_tokens=1024,
        cached_token_field="prompt_cache_hit_tokens",
        token_limit_field="max_tokens",
    ),
    # SiliconFlow international: assume same implementation as domestic (untested, no available key).
    "silicon_intl": CacheProviderConfig(
        provider_id="silicon_intl",
        memory_thinking_extra_body=EXTRA_BODY_SILICON_MEMORY_THINKING,
        name="SiliconFlow (Intl)",
        base_url="https://api.siliconflow.com/v1",
        base_url_pattern="api.siliconflow.com",
        cache_mode="upstream",
        requires_header=False,
        min_cache_tokens=1024,
        cached_token_field="prompt_cache_hit_tokens",
        token_limit_field="max_tokens",
    ),
    "deepseek": CacheProviderConfig(
        provider_id="deepseek",
        memory_thinking_extra_body=EXTRA_BODY_DEEPSEEK_MEMORY_THINKING,
        name="DeepSeek",
        base_url="https://api.deepseek.com/v1",
        base_url_pattern="api.deepseek.com",
        cache_mode="auto",
        requires_header=False,
        min_cache_tokens=64,
        cached_token_field="prompt_cache_hit_tokens",
        token_limit_field="max_tokens",
    ),
    "gemini": CacheProviderConfig(
        provider_id="gemini",
        name="Google Gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        base_url_pattern="generativelanguage.googleapis.com",
        cache_mode="auto",
        requires_header=False,
        min_cache_tokens=2048,
        cached_token_field="cached_content_token_count",
    ),
    "kimi": CacheProviderConfig(
        provider_id="kimi",
        name="Moonshot Kimi",
        base_url="https://api.moonshot.cn/v1",
        base_url_pattern="api.moonshot.cn",
        cache_mode="auto",
        requires_header=False,
        min_cache_tokens=1024,
        cached_token_field="prompt_cache_hit_tokens",
        memory_thinking_extra_body=EXTRA_BODY_KIMI_MEMORY_THINKING,
    ),
    "grok": CacheProviderConfig(
        provider_id="grok",
        name="xAI Grok",
        base_url="https://api.x.ai/v1",
        base_url_pattern="api.x.ai",
        cache_mode="auto",
        requires_header=False,
        min_cache_tokens=1024,
        cached_token_field="prompt_tokens_details.cached_tokens",  # Same as OpenAI.
    ),
    "doubao": CacheProviderConfig(
        provider_id="doubao",
        name="豆包大模型(火山方舟)",
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        base_url_pattern="ark.cn-beijing.volces.com",
        cache_mode="auto",
        requires_header=False,
        min_cache_tokens=1024,
        cached_token_field="prompt_tokens_details.cached_tokens",
    ),
    # OpenCode Go asks every request of a session to carry the same x-opencode-session
    # header. The value is made once per process, so when the main and agent servers
    # run as separate processes each sends its own; whether OpenCode wants one value
    # across processes is on the PR's list of checks with a real subscription.
    "opencode_go": CacheProviderConfig(
        provider_id="opencode_go",
        name="OpenCode Go",
        base_url="https://opencode.ai/inference/go/openai/v1",
        base_url_pattern="opencode.ai/inference/go",
        cache_mode="upstream",
        requires_header=True,
        header_name="x-opencode-session",
        header_value=f"ses_{uuid.uuid4().hex}",
    ),
    # Hopscotch passes each upstream's prompt cache through. GLM behind it ignores
    # max_completion_tokens and stops at max_tokens (measured 2026-12-17, cap 40: glm-5.3 wrote
    # 253 tokens under max_completion_tokens and 40 under max_tokens; glm-5.3-flash the same).
    # max_tokens is also accepted for non-GLM upstreams (2026-12-20: openai-main/gpt-5.4-nano,
    # anthropic/claude-haiku-5-5, google-aistudio/gemini-3.1-flash-lite all return 200).
    "hopscotch": CacheProviderConfig(
        provider_id="hopscotch",
        name="Hopscotch",
        base_url="https://api.hopscotchlabs.ai/v1",
        base_url_pattern="api.hopscotchlabs.ai",
        cache_mode="upstream",
        requires_header=False,
        token_limit_field="max_tokens",
    ),
    "anthropic": CacheProviderConfig(
        provider_id="anthropic",
        name="Anthropic Claude",
        base_url="https://api.anthropic.com",
        base_url_pattern="api.anthropic.com",
        cache_mode="explicit",
        requires_header=False,
        requires_body_flag=True,
        min_cache_tokens=1024,
        auto_cache=False,
        cache_price=0.10,
        creation_price=1.25,
        cached_token_field="cache_read_input_tokens",
        token_limit_field="max_tokens",
    ),
}


# Request dialect -> CACHE_PROVIDERS row. Rows of one behaviour class are
# interchangeable (e.g. every DashScope row); the region a built-in key's URL is
# in never changes the behaviour, so one row per dialect reproduces it. Dialects
# absent here (and the NULL rows openai / step / gemini / grok / doubao) get no
# header, no body cache flag, ``max_completion_tokens`` and no memory body.
DIALECT_CACHE_PROVIDER: dict[str, str] = {
    # DashScope (Bailian) and its plan gateways, plus the custom protocol.
    "qwen": "qwen",
    "qwen_intl": "qwen_intl",
    "bailian_token_plan": "qwen_token_plan",
    "bailian_coding_plan": "qwen",
    API_PROTOCOL_DASHSCOPE: "qwen",
    "openai": "openai",
    "chatgpt": "openai",
    "glm": "glm",
    "glm_coding_plan": "glm",
    "step": "step",
    "step_plan": "step",
    "silicon": "silicon",
    "deepseek": "deepseek",
    "gemini": "gemini",
    "kimi": "kimi",
    "grok": "grok",
    "doubao": "doubao",
    "ark_coding_plan": "doubao",
    "opencode_go": "opencode_go",
    "hopscotch": "hopscotch",
    "claude": "anthropic",
    API_PROTOCOL_ANTHROPIC: "anthropic",
}


# Dialects that share a row's header / token field / memory body but never get
# body-level cache_control: the custom ``dashscope`` protocol may front a relay
# (relays never got the body flag before, and an unknown gateway may reject it).
DIALECTS_WITHOUT_BODY_CACHE: frozenset[str] = frozenset({API_PROTOCOL_DASHSCOPE})

# Dialects whose memory-thinking body differs from their row's, or that have no row. The GLM Coding Plan shares the
# ``glm`` row, which also serves pay-as-you-go models below GLM-5.2 (memory default
# glm-4.7-flash) that have no documented reasoning_effort.
DIALECT_MEMORY_THINKING_EXTRA_BODY: dict[str, dict] = {
    "glm_coding_plan": EXTRA_BODY_GLM_PLAN_MEMORY_THINKING,
    "quicksilverpro": EXTRA_BODY_QUICKSILVERPRO_MEMORY_THINKING,
}


def resolve_cache_provider(dialect: str | None) -> CacheProviderConfig | None:
    """CACHE_PROVIDERS row of a request dialect, or ``None``.

    Returns the shared row object itself (never a copy): OpenCode Go's session
    header value is made once per process and must stay the same."""
    key = DIALECT_CACHE_PROVIDER.get(normalize_api_dialect(dialect))
    return CACHE_PROVIDERS.get(key) if key else None


def get_cache_kwargs(dialect: str | None, model: str | None = None) -> dict[str, Any]:
    """Return the cache-related kwargs for constructing an LLM client.

    Two *orthogonal* cache-engagement mechanisms, keyed off the dialect's
    provider row — a provider may need neither, either, or both:

      - ``requires_header`` → inject the provider's session-cache header
        (e.g. DashScope ``x-dashscope-session-cache: enable`` or OpenCode Go
        ``x-opencode-session``).
      - ``requires_body_flag`` + optional model allowlist/excludes → advertise
        explicit body-level ``cache_control: {"type": "ephemeral"}`` support
        for ``model`` (DashScope OpenAI-compatible Qwen models; Anthropic's
        own dialect uses ``ChatAnthropic`` rather than ``ChatOpenAI``).
        ``create_chat_llm`` activates this capability on ``ChatOpenAI`` only
        when a caller opts in via ``explicit_cache=True`` /
        ``cache_conversation=True`` so one-shot calls keep platform implicit
        caching without paying explicit cache-write charges.

    Returns:
        {"default_headers": dict, "enable_cache_control": bool}
    """
    provider = resolve_cache_provider(dialect)
    if provider is None:
        return {"default_headers": {}, "enable_cache_control": False}
    headers: dict[str, str] = {}
    if provider.requires_header and provider.header_name is not None:
        headers[provider.header_name] = provider.header_value or ""
    return {
        "default_headers": headers,
        "enable_cache_control": (
            normalize_api_dialect(dialect) not in DIALECTS_WITHOUT_BODY_CACHE
            and provider.supports_body_cache_for_model(model)
        ),
    }


def get_token_limit_field(dialect: str | None) -> str:
    """Return the output-cap field the dialect's endpoint honours.

    Unknown dialects keep ``max_completion_tokens`` (the OpenAI spec field);
    see ``CacheProviderConfig.token_limit_field`` for the providers that ignore
    it. Anthropic-protocol clients do not consult this."""
    provider = resolve_cache_provider(dialect)
    if provider is None:
        return "max_completion_tokens"
    return provider.token_limit_field
