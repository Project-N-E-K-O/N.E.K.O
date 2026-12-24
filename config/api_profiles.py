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

"""Default core configuration, provider profiles, and persisted config payloads."""

from .character_defaults import DEFAULT_CHARACTERS_CONFIG

DEFAULT_CORE_CONFIG = {
    "coreApiKey": "",
    "coreApi": "qwen",
    "assistApi": "qwen",
    "assistApiKeyQwen": "",
    "assistApiKeyOpenai": "",
    "assistApiKeyGlm": "",
    "assistApiKeyStep": "",
    "assistApiKeySilicon": "",
    "assistApiKeyGemini": "",
    "assistApiKeyKimi": "",
    "assistApiKeyKimiCode": "",
    "assistApiKeyQwenIntl": "",
    "assistWorkspaceHostQwen": "",
    "assistWorkspaceHostQwenIntl": "",
    "assistApiKeyMinimax": "",
    "assistApiKeyMimo": "",
    "useMimoTokenPlan": False,
    "assistApiKeyMimoTokenPlan": "",
    "assistApiKeyElevenlabs": "",
    "assistApiKeyClaude": "",
    "assistApiKeyOrcarouter": "",
    "assistApiKeyRequesty": "",
    "assistApiKeyOpper": "",
    "assistApiKeyAtlascloud": "",
    "assistApiKeyStandardcompute": "",
    "assistApiKeyCheaperinference": "",
    "assistApiKeyMartllm": "",
    "assistApiKeyWorldrouter": "",
    "assistApiKeyNodecode": "",
    "assistApiKeyAigrow": "",
    "assistApiKeyGrok": "",
    "assistApiKeyDoubao": "",
    "assistApiKeyDoubaoTts": "",
    "assistApiKeyQwenTokenPlan": "",
    "doubaoVoiceManagementAccessKey": "",
    "doubaoVoiceManagementSecretKey": "",
    "doubaoVoiceManagementAppId": "",
    "doubaoVoiceManagementProjectName": "",
    "mcpToken": "",
    "agentModelUrl": "",
    "agentModelId": "",
    "agentModelApiKey": "",
    "openclawUrl": "http://127.0.0.1:8088",
    "openclawTimeout": 300.0,
    "openclawDefaultSenderId": "neko_user",
    "textGuardMaxLength": 300,
}

DEFAULT_USER_PREFERENCES = []

DEFAULT_VOICE_STORAGE = {}

# Default API configuration (fallback for utils.api_config_loader).
DEFAULT_CORE_API_PROFILES = {
    'free': {
        'CORE_URL': "wss://www.lanlan.tech/core",
        'CORE_MODEL': "free-model",
        'CORE_API_KEY': "free-access",
    },
    'qwen': {
        'CORE_URL': "wss://dashscope.aliyuncs.com/api-ws/v1/realtime",
        'CORE_MODEL': "qwen3.8-omni-flash-realtime",
    },
    'qwen_intl': {
        'CORE_URL': "wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime",
        'CORE_MODEL': "qwen3.8-omni-flash-realtime",
    },
    'glm': {
        'CORE_URL': "wss://open.bigmodel.cn/api/paas/v4/realtime",
        'CORE_MODEL': "glm-realtime-plus",
    },
    'openai': {
        'CORE_URL': "wss://api.openai.com/v1/realtime",
        'CORE_MODEL': "gpt-realtime-2.1",
    },
    'step': {
        'CORE_URL': "wss://api.stepfun.com/v1/realtime",
        'CORE_MODEL': "stepaudio-3-realtime",
    },
    'gemini': {
        # Gemini uses google-genai SDK rather than native WebSocket.
        'CORE_MODEL': "gemini-3.8-live",
    },
    'grok': {
        'CORE_URL': "wss://api.x.ai/v1/realtime",
        'CORE_MODEL': "grok-voice-latest",
    },
}

DEFAULT_ASSIST_API_PROFILES = {
    "chatgpt": {
        "OPENROUTER_URL": "https://api.openai.com/v1",
        "PROVIDER_TYPE": "chatgpt",
    },
    'free': {
        'OPENROUTER_URL': "https://www.lanlan.tech/text/v1",
        'CONVERSATION_MODEL': "free-model",
        'MEMORY_MODEL': "free-memory-model",
        'RECOGNITION_MODEL': "free-mini-model",
        'DECISION_MODEL': "free-mini-model",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "free-model",
        # Must match api_providers.json free agent_model and _free_agent_model_name,
        # or fallback to these defaults when JSON is missing skips free-agent quota and misclassifies is_agent_free.
        'AGENT_MODEL': "free-agent-model",
        'AUDIO_API_KEY': "free-access",
        'OPENROUTER_API_KEY': "free-access",
    },
    'qwen': {
        'OPENROUTER_URL': "https://dashscope.aliyuncs.com/compatible-mode/v1",
        'CONVERSATION_MODEL': "qwen3.8-omni-flash",
        'MEMORY_MODEL': "qwen3.8-flash",
        'RECOGNITION_MODEL': "qwen3.7-flash",
        'DECISION_MODEL': "decision-model",
        'DECISION_PROTOCOL': "systemone",
        'DECISION_URL_TEMPLATE': "https://{workspace_host}/compatible-mode/v1/systemone",
        'VISION_MODEL': "qwen3.8-omni-flash",
        'AGENT_MODEL': "qwen3.8-flash",
    },
    'qwen_intl': {
        'OPENROUTER_URL': "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        'OPENROUTER_URLS': [
            "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
            "https://dashscope-us.aliyuncs.com/compatible-mode/v1",
        ],
        'CONVERSATION_MODEL': "qwen3.8-omni-flash",
        'MEMORY_MODEL': "qwen3.8-flash",
        'RECOGNITION_MODEL': "qwen3.7-flash",
        'DECISION_MODEL': "decision-model",
        'DECISION_PROTOCOL': "systemone",
        'DECISION_URL_TEMPLATE': "https://{workspace_host}/compatible-mode/v1/systemone",
        'VISION_MODEL': "qwen3.8-omni-flash",
        'AGENT_MODEL': "qwen3.8-flash",
    },
    'openai': {
        'OPENROUTER_URL': "https://api.openai.com/v1",
        'CONVERSATION_MODEL': "gpt-6-luna",
        'MEMORY_MODEL': "gpt-6-luna",
        'RECOGNITION_MODEL': "gpt-6-luna",
        'DECISION_MODEL': "gpt-6-luna",
        'DECISION_PROTOCOL': "openai_decisions",
        'VISION_MODEL': "gpt-6-luna",
        'AGENT_MODEL': "gpt-6.1-terra",
    },
    'glm': {
        'OPENROUTER_URL': "https://open.bigmodel.cn/api/paas/v4",
        'CONVERSATION_MODEL': "glm-5.3-flash",
        'MEMORY_MODEL': "glm-4.7-flash",
        'RECOGNITION_MODEL': "glm-4.7-flash",
        'DECISION_MODEL': "glm-4.7-flash",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "glm-5.3-flash",
        'AGENT_MODEL': "glm-5.3-flash",
    },
    'step': {
        'OPENROUTER_URL': "https://api.stepfun.com/v1",
        'CONVERSATION_MODEL': "step-1o-turbo-vision",
        'MEMORY_MODEL': "step-1o-turbo-vision",
        'RECOGNITION_MODEL': "step-1o-turbo-vision",
        'DECISION_MODEL': "step-1o-turbo-vision",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "step-1o-turbo-vision",
        'AGENT_MODEL': "step-5",
    },
    'silicon': {
        'OPENROUTER_URL': "https://api.siliconflow.cn/v1",
        'CONVERSATION_MODEL': "deepseek-ai/DeepSeek-V4.1-Flash",
        'MEMORY_MODEL': "deepseek-ai/DeepSeek-V4.1-Flash",
        'RECOGNITION_MODEL': "Qwen/Qwen3-VL-30B-A3B-Instruct",
        'DECISION_MODEL': "Kev-4B",
        'DECISION_PROTOCOL': "systemone",
        'DECISION_URL': "https://api.siliconflow.cn/v1/systemone",
        'VISION_MODEL': "deepseek-ai/DeepSeek-V4.1-Flash",
        'AGENT_MODEL': "deepseek-ai/DeepSeek-V4.1-Flash",
    },
    'gemini': {
        'OPENROUTER_URL': "https://generativelanguage.googleapis.com/v1beta/openai/",
        'CONVERSATION_MODEL': "gemini-3.5-flash-lite",
        'MEMORY_MODEL': "gemini-3.5-flash-lite",
        'RECOGNITION_MODEL': "gemini-3.5-flash-lite",
        'DECISION_MODEL': "gemini-decision-2",
        'DECISION_PROTOCOL': "gemini_decisions",
        'DECISION_URL': "https://generativelanguage.googleapis.com/v1beta/decisions",
        'VISION_MODEL': "gemini-3.5-flash-lite",
        'AGENT_MODEL': "gemini-4-hydrogen",
    },
    'kimi': {
        'OPENROUTER_URL': "https://api.moonshot.cn/v1",
        'CONVERSATION_MODEL': "kimi-k3",
        'MEMORY_MODEL': "kimi-k3",
        'RECOGNITION_MODEL': "kimi-k3",
        'DECISION_MODEL': "kimi-k3",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "kimi-k3",
        'AGENT_MODEL': "kimi-k3",
    },
    'kimi_code': {
        'OPENROUTER_URL': "https://api.kimi.com/coding",
        'CONVERSATION_MODEL': "kimi-for-coding",
        'MEMORY_MODEL': "kimi-for-coding",
        'RECOGNITION_MODEL': "kimi-for-coding",
        'DECISION_MODEL': "kimi-for-coding",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "kimi-for-coding",
        'AGENT_MODEL': "kimi-for-coding",
        'PROVIDER_TYPE': "anthropic",
    },
    'deepseek': {
        'OPENROUTER_URL': "https://api.deepseek.com/v1",
        'CONVERSATION_MODEL': "deepseek-flash",
        'MEMORY_MODEL': "deepseek-flash",
        'RECOGNITION_MODEL': "deepseek-flash",
        'DECISION_MODEL': "deepseek-flash",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "deepseek-flash",
        'AGENT_MODEL': "deepseek-flash",
    },
    'claude': {
        'OPENROUTER_URL': "https://api.anthropic.com/v1",
        'CONVERSATION_MODEL': "claude-sonnet-5-5",
        'MEMORY_MODEL': "claude-sonnet-5-5",
        'RECOGNITION_MODEL': "claude-haiku-5-5",
        'DECISION_MODEL': "claude-haiku-5-5",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "claude-sonnet-5-5",
        'AGENT_MODEL': "claude-sonnet-5-5",
        'PROVIDER_TYPE': "anthropic",
    },
    'openrouter': {
        'OPENROUTER_URL': "https://openrouter.ai/api/v1",
        'CONVERSATION_MODEL': "google/gemini-3.5-flash-lite",
        'MEMORY_MODEL': "deepseek/deepseek-v4.1-flash-1017",
        'RECOGNITION_MODEL': "qwen/qwen3.5-9b",
        'DECISION_MODEL': "liquid/d1.2-ultra",
        'DECISION_PROTOCOL': "openrouter_decisions",
        'DECISION_URL': "https://openrouter.ai/api/alpha/decisions",
        'VISION_MODEL': "google/gemini-3.5-flash-lite",
        'AGENT_MODEL': "google/gemini-4-hydrogen",
    },
    'orcarouter': {
        'OPENROUTER_URL': "https://api.orcarouter.ai/v1",
        'CONVERSATION_MODEL': "anthropic/claude-sonnet-5.5",
        'MEMORY_MODEL': "anthropic/claude-sonnet-5.5",
        'RECOGNITION_MODEL': "anthropic/claude-haiku-4.5",
        'DECISION_MODEL': "typesafe/jev-1.14",
        'DECISION_PROTOCOL': "systemone",
        'DECISION_URL': "https://api.orcarouter.ai/v1/systemone",
        'VISION_MODEL': "anthropic/claude-sonnet-5.5",
        'AGENT_MODEL': "anthropic/claude-sonnet-5.5",
    },
    'requesty': {
        'OPENROUTER_URL': "https://router.requesty.ai/v1",
        'CONVERSATION_MODEL': "google/gemini-3.5-flash-lite",
        'MEMORY_MODEL': "google/gemini-3.5-flash-lite",
        'RECOGNITION_MODEL': "google/gemini-3.5-flash-lite",
        'DECISION_MODEL': "typesafe/jev-1.14.0",
        'DECISION_PROTOCOL': "systemone",
        'DECISION_URL': "https://router.requesty.ai/v1/systemone",
        'VISION_MODEL': "google/gemini-3.5-flash-lite",
        'AGENT_MODEL': "google/gemini-4-hydrogen",
    },
    'opper': {
        'OPENROUTER_URL': "https://api.opper.ai/v3/compat",
        'CONVERSATION_MODEL': "gpt-6-luna",
        'MEMORY_MODEL': "gpt-6-luna",
        'RECOGNITION_MODEL': "gpt-6-luna",
        'DECISION_MODEL': "typesafe/jev-1.14.0",
        'DECISION_PROTOCOL': "systemone",
        'DECISION_URL': "https://api.opper.ai/v3/compat/v1/systemone",
        'VISION_MODEL': "gpt-6-luna",
        'AGENT_MODEL': "gpt-6.1-terra",
    },
    'atlascloud': {
        'OPENROUTER_URL': "https://api.atlascloud.ai/v1",
        'CONVERSATION_MODEL': "google/gemini-3.5-flash-lite",
        'MEMORY_MODEL': "deepseek-ai/deepseek-v4-flash",
        'RECOGNITION_MODEL': "google/gemini-3.5-flash-lite",
        'DECISION_MODEL': "deepseek-ai/deepseek-v4-flash",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "google/gemini-3.5-flash-lite",
        'AGENT_MODEL': "google/gemini-4-hydrogen",
    },
    'standardcompute': {
        'OPENROUTER_URL': "https://api.stdcmpt.com/v1",
        'CONVERSATION_MODEL': "StandardCompute",
        'MEMORY_MODEL': "StandardCompute",
        'RECOGNITION_MODEL': "StandardCompute",
        'DECISION_MODEL': "StandardCompute",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "StandardCompute",
        'AGENT_MODEL': "StandardCompute",
    },
    'cheaperinference': {
        'OPENROUTER_URL': "https://api.cheaperinference.com/v1",
        'CONVERSATION_MODEL': "gpt-6-luna",
        'MEMORY_MODEL': "gpt-6-luna",
        'RECOGNITION_MODEL': "gpt-6-luna",
        'DECISION_MODEL': "gpt-6-luna",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "gpt-6-luna",
        'AGENT_MODEL': "gpt-6.1-terra",
    },
    'martllm': {
        'OPENROUTER_URL': "https://api.martllm.com/v1",
        'CONVERSATION_MODEL': "google/gemini-3.1-flash-lite",
        'MEMORY_MODEL': "deepseek/deepseek-v4.1-flash",
        'RECOGNITION_MODEL': "google/gemini-3.5-flash-lite",
        'DECISION_MODEL': "deepseek/deepseek-v4.1-flash",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "google/gemini-3.1-flash-lite",
        'AGENT_MODEL': "google/gemini-4-hydrogen",
    },
    'worldrouter': {
        'OPENROUTER_URL': "https://inference-api.worldrouter.ai/v1",
        'CONVERSATION_MODEL': "claude-sonnet-5-5:value-lite",
        # WorldRouter cannot switch deepseek-v4-flash thinking off (measured 2026-12-06); see
        # config.providers._WORLDROUTER_REASONING for the numbers and the Claude alias.
        'MEMORY_MODEL': "deepseek-v4-flash",
        'RECOGNITION_MODEL': "deepseek-v4-flash",
        'DECISION_MODEL': "deepseek-v4-flash",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "claude-sonnet-5-5:value-lite",
        'AGENT_MODEL': "claude-sonnet-5-5:value-lite",
    },
    'nodecode': {
        'OPENROUTER_URL': "https://api.nodecode.ai/v1",
        'CONVERSATION_MODEL': "nodecode-cyber-v1",
        'MEMORY_MODEL': "nodecode-cyber-v1",
        'RECOGNITION_MODEL': "nodecode-cyber-v1",
        'DECISION_MODEL': "nodecode-cyber-v1",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "nodecode-cyber-v1",
        'AGENT_MODEL': "nodecode-cyber-v1",
    },
    'aigrow': {
        'OPENROUTER_URL': "https://aigrow.gg/v1",
        # Thinking is off on both models, so the small output caps of these slots hold an answer
        # (numbers in config.providers, above _AIGROW_REASONING). Claude there refuses
        # response_format json_object, which conversation and vision requests can carry.
        'CONVERSATION_MODEL': "gpt-6.1-terra",
        'MEMORY_MODEL': "claude-haiku-5.5",
        'RECOGNITION_MODEL': "claude-haiku-5.5",
        'DECISION_MODEL': "claude-haiku-5.5",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "gpt-6.1-terra",
        'AGENT_MODEL': "gemini-3.8-flash",
    },
    'vllm_omni': {
        'OPENROUTER_URL': "ws://localhost:8091/v1",
        'CONVERSATION_MODEL': "",
        'MEMORY_MODEL': "",
        'RECOGNITION_MODEL': "",
        'DECISION_MODEL': "",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "",
        'AGENT_MODEL': "",
    },
    'grok': {
        'OPENROUTER_URL': "https://api.x.ai/v1",
        'CONVERSATION_MODEL': "grok-4.20-0309-non-reasoning",
        'MEMORY_MODEL': "grok-4.20-0309-non-reasoning",
        'RECOGNITION_MODEL': "grok-4.20-0309-non-reasoning",
        'DECISION_MODEL': "grok-4.20-0309-non-reasoning",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "grok-4.20-0309-non-reasoning",
        'AGENT_MODEL': "grok-4.3",
    },
    'doubao': {
        'OPENROUTER_URL': "https://ark.cn-beijing.volces.com/api/v3",
        'CONVERSATION_MODEL': "doubao-seed-character-260628",
        'MEMORY_MODEL': "doubao-seed-2-1-lite-260915",
        'RECOGNITION_MODEL': "doubao-seed-2-0-mini-260428",
        # Ark's System One decision model (beta). Only memory recall asks it; the
        # other sites rehost their questions on Doubao chat (utils.decision_client.routing).
        'DECISION_MODEL': "doubao-seed-2-1-lite-260915",
        'DECISION_PROTOCOL': "systemone",
        'DECISION_URL': "https://ark.cn-beijing.volces.com/api/v1/systemone",
        'VISION_MODEL': "doubao-seed-character-260628",
        'AGENT_MODEL': "doubao-seed-2-1-lite-260915",
    },
    'minimax': {
        'OPENROUTER_URL': "https://api.minimaxi.com/v1",
        'CONVERSATION_MODEL': "MiniMax-M3.1-Flash",
        'MEMORY_MODEL': "MiniMax-M3.1-Flash",
        'RECOGNITION_MODEL': "MiniMax-M3.1-Flash",
        'DECISION_MODEL': "MiniMax-M3.1-Flash",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "MiniMax-M3.1-Flash",
        'AGENT_MODEL': "MiniMax-M3.1-Flash",
    },
    'minimax_intl': {
        'OPENROUTER_URL': "https://api.minimax.io/v1",
        'CONVERSATION_MODEL': "MiniMax-M3.1-Flash",
        'MEMORY_MODEL': "MiniMax-M3.1-Flash",
        'RECOGNITION_MODEL': "MiniMax-M3.1-Flash",
        'DECISION_MODEL': "MiniMax-M3.1-Flash",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "MiniMax-M3.1-Flash",
        'AGENT_MODEL': "MiniMax-M3.1-Flash",
    },
    'mimo': {
        'OPENROUTER_URL': "https://api.xiaomimimo.com/v1",
        'MIMO_TOKEN_PLAN_OPENROUTER_URL': "https://token-plan-cn.xiaomimimo.com/v1",
        'MIMO_TOKEN_PLAN_OPENROUTER_URLS': [
            "https://token-plan-cn.xiaomimimo.com/v1",
            "https://token-plan-sgp.xiaomimimo.com/v1",
            "https://token-plan-ams.xiaomimimo.com/v1",
        ],
        # mimo-v2.5 was retired on 2026-10-21; MiMo names mimo-v2.6-flash as its replacement.
        'CONVERSATION_MODEL': "mimo-v2.6-flash",
        'MEMORY_MODEL': "mimo-v2.6-flash",
        'RECOGNITION_MODEL': "mimo-v2.6-flash",
        'DECISION_MODEL': "mimo-v2.6-flash",
        'DECISION_PROTOCOL': "chat_fallback",
        'VISION_MODEL': "mimo-v2.6-flash",
        'AGENT_MODEL': "mimo-v2.6-flash",
    },
}

DEFAULT_ASSIST_API_KEY_FIELDS = {
    'qwen': 'ASSIST_API_KEY_QWEN',
    'openai': 'ASSIST_API_KEY_OPENAI',
    'glm': 'ASSIST_API_KEY_GLM',
    'step': 'ASSIST_API_KEY_STEP',
    'silicon': 'ASSIST_API_KEY_SILICON',
    'gemini': 'ASSIST_API_KEY_GEMINI',
    'kimi': 'ASSIST_API_KEY_KIMI',
    'kimi_code': 'ASSIST_API_KEY_KIMI_CODE',
    'deepseek': 'ASSIST_API_KEY_DEEPSEEK',
    'qwen_intl': 'ASSIST_API_KEY_QWEN_INTL',
    'minimax': 'ASSIST_API_KEY_MINIMAX',
    'minimax_intl': 'ASSIST_API_KEY_MINIMAX_INTL',
    'mimo': 'ASSIST_API_KEY_MIMO',
    'elevenlabs': 'ASSIST_API_KEY_ELEVENLABS',
    'claude': 'ASSIST_API_KEY_CLAUDE',
    'openrouter': 'ASSIST_API_KEY_OPENROUTER',
    'orcarouter': 'ASSIST_API_KEY_ORCAROUTER',
    'requesty': 'ASSIST_API_KEY_REQUESTY',
    'opper': 'ASSIST_API_KEY_OPPER',
    'atlascloud': 'ASSIST_API_KEY_ATLASCLOUD',
    'standardcompute': 'ASSIST_API_KEY_STANDARDCOMPUTE',
    'cheaperinference': 'ASSIST_API_KEY_CHEAPERINFERENCE',
    'martllm': 'ASSIST_API_KEY_MARTLLM',
    'worldrouter': 'ASSIST_API_KEY_WORLDROUTER',
    'nodecode': 'ASSIST_API_KEY_NODECODE',
    'aigrow': 'ASSIST_API_KEY_AIGROW',
    'grok': 'ASSIST_API_KEY_GROK',
    'doubao': 'ASSIST_API_KEY_DOUBAO',
    'doubao_tts': 'ASSIST_API_KEY_DOUBAO_TTS',
    'qwen_token_plan': 'ASSIST_API_KEY_QWEN_TOKEN_PLAN',
}

# TTS-only providers whose key lives in a dedicated Key Book field (core_config.json
# name) and is mirrored into the shared TTS slot (ttsModelApiKey) while selected.
TTS_KEY_BOOK_FIELDS = {
    'doubao_tts': 'assistApiKeyDoubaoTts',
    'qwen_token_plan': 'assistApiKeyQwenTokenPlan',
}

# Bailian workspace API Hosts, one per provider: (core_config.json field,
# legacy ID-only field read while the host field is empty, resolved config key).
# The native decision endpoint lives on the workspace host (see
# DECISION_URL_TEMPLATE); without one the decision slot uses a chat model.
ASSIST_WORKSPACE_HOST_FIELDS = {
    'qwen': ('assistWorkspaceHostQwen', 'assistWorkspaceIdQwen', 'ASSIST_WORKSPACE_HOST_QWEN'),
    'qwen_intl': ('assistWorkspaceHostQwenIntl', 'assistWorkspaceIdQwenIntl', 'ASSIST_WORKSPACE_HOST_QWEN_INTL'),
}

DEFAULT_CONFIG_DATA = {
    'characters.json': DEFAULT_CHARACTERS_CONFIG,
    'core_config.json': DEFAULT_CORE_CONFIG,
    'user_preferences.json': DEFAULT_USER_PREFERENCES,
    'voice_storage.json': DEFAULT_VOICE_STORAGE,
}
