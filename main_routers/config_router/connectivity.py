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

"""Provider connectivity test endpoint (/test_connectivity) and
per-provider probe helpers.

Split out of the former monolithic ``main_routers/config_router.py``.
"""

from ._shared import logger, router
from .candidate_requests import race_candidate_requests

import asyncio
import ssl
import urllib.parse
from typing import Any, Optional
from pydantic import BaseModel


_MIMO_TOKEN_PLAN_HOSTS = {
    "token-plan-cn.xiaomimimo.com",
    "token-plan-sgp.xiaomimimo.com",
    "token-plan-ams.xiaomimimo.com",
}


def _is_mimo_token_plan_url(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
    except ValueError:
        return False
    # Token Plan keys must not be sent in plaintext: reject matching hostnames when the URL is not HTTPS as well.
    return parts.scheme.lower() == "https" and (parts.hostname or "").lower() in _MIMO_TOKEN_PLAN_HOSTS


# ---------------------------------------------------------------------------
# Connectivity Test Models & Endpoint
# ---------------------------------------------------------------------------

class ConnectivityTestRequest(BaseModel):
    """Request model for connectivity testing.

    Two modes:
    1. Built-in provider: provide provider_key + provider_scope + api_key.
       Backend resolves url/model/provider_type from api_providers.json.
    2. Custom API: provide url + api_key + model (+ provider_type).
       Frontend passes all details directly.
    """
    # Built-in provider mode
    provider_key: Optional[str] = None       # e.g. "qwen", "openai", "glm"
    provider_scope: Optional[str] = None     # "core" or "assist"
    # Custom / fallback mode
    url: Optional[str] = ""
    api_key: Optional[str] = ""
    model: Optional[str] = ""
    provider_type: Optional[str] = "openai_compatible"
    # Recognized TTS values are 'openai_tts' for HTTP(S) /audio/speech and
    # 'vllm_omni_tts' for the vLLM-Omni WebSocket speech endpoint. The latter
    # does not speak the OpenAI Realtime protocol (no session.update), so it
    # requires a handshake-only probe instead of _test_websocket.
    sub_type: Optional[str] = ""
    voice_id: Optional[str] = ""
    is_free: Optional[bool] = False
    # provider_scope='decision' only: Bailian workspace API Host (or bare
    # workspace ID) for providers whose native decision endpoint lives on a
    # workspace-only host (qwen / qwen_intl). workspace_id is the name a page
    # loaded before hosts were accepted still sends.
    workspace_host: Optional[str] = ""
    workspace_id: Optional[str] = ""
    # Custom mode only: the slot's interface protocol (config.providers.API_PROTOCOLS),
    # which decides how the probe speaks (e.g. ``anthropic``). Built-in mode
    # uses the provider key itself.
    api_protocol: Optional[str] = ""


class ConnectivityTestResponse(BaseModel):
    success: bool
    error: Optional[str] = None
    error_code: Optional[str] = None
    resolved_url: Optional[str] = None


async def _test_openai_compatible(
    url: str, api_key: str, model: str = "gpt-3.5-turbo", is_free: bool = False, dialect: str = "",
) -> dict:
    """Test an OpenAI-compatible REST API endpoint.

    Uses the project's ChatOpenAI client (same as actual conversations) to send
    a minimal chat completion request (bounded by the provider's test budget).
    This ensures the test exercises the exact same auth and request path as
    real usage.

    Args:
        url: Base URL for the API endpoint.
        api_key: API key for authentication (optional for keyless services).
        model: Model name to use for the test request. For built-in providers,
               this comes from api_providers.json (e.g. "qwen3.6-plus", "glm-4.5-air").
               For custom APIs, this comes from the frontend.
        is_free: If True, 400 Bad Request is treated as success.
        dialect: Request dialect (provider key for built-ins, the protocol for
               custom APIs), as real requests use it.

    Future: TTS/GPT-SoVITS connectivity testing is not yet supported here;
    those use different protocols and will need dedicated test paths.
    """
    from utils.llm_client import ChatOpenAI as _ChatOpenAI
    from config import CONNECTIVITY_TEST_MAX_TOKENS, OPENAI_CONNECTIVITY_TEST_MAX_TOKENS

    try:
        from config.providers import normalize_api_dialect

        max_tokens = CONNECTIVITY_TEST_MAX_TOKENS
        if normalize_api_dialect(dialect) == "openai":
            max_tokens = max(max_tokens, OPENAI_CONNECTIVITY_TEST_MAX_TOKENS)
        client = _ChatOpenAI(
            model=model,
            base_url=url,
            api_key=api_key or "sk-placeholder",
            max_completion_tokens=max_tokens,
            timeout=10.0,
            max_retries=0,
            api_protocol=dialect,
        )
        try:
            await client.ainvoke([{"role": "user", "content": "hi"}])
            return {"success": True}
        finally:
            await client.aclose()

    except Exception as e:
        return _classify_openai_error(e, is_free=is_free)


def _classify_openai_error(e: Exception, is_free: bool = False) -> dict:
    """Classify an OpenAI client exception into a connectivity test result."""
    from openai import AuthenticationError, APITimeoutError, APIConnectionError, APIStatusError, RateLimitError

    # Auth errors (401, 403)
    if isinstance(e, AuthenticationError):
        return {"success": False, "error": "API Key无效或已过期", "error_code": "auth_failed"}

    # Rate limit (429) — key is valid but temporarily throttled, treat as success
    if isinstance(e, RateLimitError):
        return {"success": True}

    # Timeout
    if isinstance(e, (APITimeoutError, TimeoutError, asyncio.TimeoutError)):
        return {"success": False, "error": "请求超时（10秒）", "error_code": "timeout"}

    # Connection errors (DNS, refused, etc.)
    if isinstance(e, APIConnectionError):
        err_str = str(e).lower()
        if "getaddrinfo" in err_str or "name or service not known" in err_str or "nodename nor servname" in err_str:
            return {"success": False, "error": "域名解析失败", "error_code": "dns_error"}
        if "connection refused" in err_str or "connect call failed" in err_str:
            return {"success": False, "error": "无法连接到目标服务器", "error_code": "connection_refused"}
        return {"success": False, "error": f"连接失败: {e}", "error_code": "connection_refused"}

    # SSL errors
    if isinstance(e, ssl.SSLError):
        return {"success": False, "error": "SSL证书验证失败", "error_code": "ssl_error"}

    # HTTP status errors (400, 500, etc.)
    if isinstance(e, APIStatusError):
        status = e.status_code
        if status in (401, 403):
            return {"success": False, "error": "API Key无效或已过期", "error_code": "auth_failed"}
        # Free-tier API: 400 means the service is reachable and the key was not rejected.
        if is_free and status == 400:
            return {"success": True}
        # Match only the known output-exhaustion response, and never return
        # provider-supplied text: error bodies may echo credentials or prompts.
        body = getattr(e, "body", None)
        if isinstance(body, dict):
            detail = body.get("error", body)
            if isinstance(detail, dict) and status == 400:
                message = detail.get("message")
                if isinstance(message, str) and message.startswith(
                    "Could not finish the message because max_tokens or model output limit was reached."
                ):
                    return {
                        "success": False,
                        "error": "测试请求的输出额度不足",
                        "error_code": "output_limit",
                    }
        return {"success": False, "error": f"HTTP {status}", "error_code": "unknown"}

    # Fallback
    return {"success": False, "error": str(e), "error_code": "unknown"}


async def _test_anthropic(
    url: str, api_key: str, model: str = "", is_free: bool = False, dialect: str = "",
) -> dict:
    """Test an Anthropic Messages API endpoint (Kimi Code / Anthropic)."""
    from utils.llm_client import ChatAnthropic as _ChatAnthropic
    from config import CONNECTIVITY_TEST_MAX_TOKENS
    from config.providers import is_kimi_code_dialect

    try:
        kimi_code = is_kimi_code_dialect(dialect)
        test_model = str(model or "").strip()
        if not test_model:
            if kimi_code:
                test_model = "kimi-for-coding"
            else:
                return {"success": False, "error": "缺少模型 ID", "error_code": "missing_params"}
        default_headers = {"User-Agent": "claude-code/0.1.0"} if kimi_code else None
        client = _ChatAnthropic(
            model=test_model,
            base_url=url,
            api_key=api_key or "sk-placeholder",
            max_tokens=CONNECTIVITY_TEST_MAX_TOKENS,
            timeout=10.0,
            max_retries=0,
            default_headers=default_headers,
            api_protocol=dialect,
        )
        try:
            await client.ainvoke([{"role": "user", "content": "hi"}])
            return {"success": True}
        finally:
            await client.aclose()
    except Exception as e:
        return _classify_anthropic_error(e, is_free=is_free)


def _classify_anthropic_error(e: Exception, is_free: bool = False) -> dict:
    """Classify an Anthropic SDK exception into a connectivity test result."""
    try:
        from anthropic import AuthenticationError, APITimeoutError, APIConnectionError, APIStatusError, RateLimitError
    except Exception:
        return {"success": False, "error": str(e), "error_code": "unknown"}

    if isinstance(e, AuthenticationError):
        return {"success": False, "error": "API Key无效或已过期", "error_code": "auth_failed"}
    if isinstance(e, RateLimitError):
        return {"success": True}
    if isinstance(e, (APITimeoutError, TimeoutError, asyncio.TimeoutError)):
        return {"success": False, "error": "请求超时（10秒）", "error_code": "timeout"}
    if isinstance(e, APIConnectionError):
        err_str = str(e).lower()
        if "getaddrinfo" in err_str or "name or service" in err_str or "nodename" in err_str:
            return {"success": False, "error": "域名解析失败", "error_code": "dns_error"}
        if "connection refused" in err_str or "connect call failed" in err_str:
            return {"success": False, "error": "无法连接到目标服务器", "error_code": "connection_refused"}
        return {"success": False, "error": f"连接失败: {e}", "error_code": "connection_refused"}
    if isinstance(e, ssl.SSLError):
        return {"success": False, "error": "SSL证书验证失败", "error_code": "ssl_error"}
    if isinstance(e, APIStatusError):
        status = e.status_code
        if status in (401, 403):
            return {"success": False, "error": "API Key无效或已过期", "error_code": "auth_failed"}
        if is_free and status == 400:
            return {"success": True}
        return {"success": False, "error": f"HTTP {status}", "error_code": "unknown"}
    return {"success": False, "error": str(e), "error_code": "unknown"}


async def _test_websocket(url: str, api_key: str, model: str = "") -> dict:
    """Test a WebSocket endpoint by performing a handshake AND a minimal session.update.

    Mirrors the project's OmniRealtimeClient.connect() behavior:
    - Appends ?model={model} to the URL (same as omni_realtime_client.py)
    - Sends Authorization header with Bearer token
    - After handshake, sends a minimal session.update and waits for server response
    - If server responds with any non-error event → key is valid and model is accessible
    - If server responds with error or closes connection → key/model issue

    This goes beyond a simple handshake to verify key permissions at the model level,
    ensuring "green = 100% usable, red = 100% not usable".
    """
    import websockets
    import json as _json

    try:
        # Build WebSocket URL with model parameter (same as OmniRealtimeClient.connect)
        ws_url = url.rstrip("/")
        if model and model.lower() != "free-model":
            separator = "&" if "?" in ws_url else "?"
            ws_url = f"{ws_url}{separator}model={urllib.parse.quote(model, safe='')}"

        # Authorization header only (same as OmniRealtimeClient.connect — no api_key in URL)
        if api_key:
            extra_headers = {"Authorization": f"Bearer {api_key}"}
        else:
            extra_headers = {}

        async with asyncio.timeout(10):
            async with websockets.connect(
                ws_url,
                additional_headers=extra_headers,
                open_timeout=10,
                close_timeout=5,
            ) as ws:
                # For free-model: handshake-only test is sufficient
                # (key is pre-configured "free-access", no need to verify permissions)
                if model and model.lower() == "free-model":
                    return {"success": True}

                # For paid models: send a minimal session.update to verify
                # key permissions at the model level (same as OmniRealtimeClient)
                session_update = {
                    "type": "session.update",
                    "session": {
                        "modalities": ["text"],
                        "instructions": "connectivity test",
                    }
                }
                await ws.send(_json.dumps(session_update))

                # Wait for first server response (with 5s inner timeout)
                try:
                    response = await asyncio.wait_for(ws.recv(), timeout=5.0)
                    event = _json.loads(response)
                    event_type = event.get("type", "")

                    if event_type == "error":
                        # Realtime protocol: event["error"] can be dict or string
                        raw_error = event.get("error", "")
                        if isinstance(raw_error, dict):
                            error_code = str(raw_error.get("code", "")).lower()
                            error_message = str(raw_error.get("message", ""))
                            error_msg = error_message or str(raw_error)
                        else:
                            error_code = ""
                            error_msg = str(raw_error)
                            error_message = error_msg
                        error_lower = (error_code + " " + error_message).lower()
                        if any(kw in error_lower for kw in ("401", "403", "auth", "unauthorized", "invalid api key", "invalid key", "api key", "invalid_api_key", "authentication_error")):
                            return {"success": False, "error": "API Key无效或已过期", "error_code": "auth_failed"}
                        return {"success": False, "error": f"服务端错误: {error_msg[:200]}", "error_code": "unknown"}

                    # Any non-error response (session.created, session.updated, etc.) = success
                    return {"success": True}

                except asyncio.TimeoutError:
                    # Handshake succeeded but no response to session.update within 5s
                    # This is still a partial success — service is reachable
                    return {"success": True}

    except (TimeoutError, asyncio.TimeoutError):
        return {"success": False, "error": "请求超时（10秒）", "error_code": "timeout"}
    except ssl.SSLError:
        return {"success": False, "error": "SSL证书验证失败", "error_code": "ssl_error"}
    except OSError as e:
        err_str = str(e).lower()
        if "getaddrinfo" in err_str or "name or service not known" in err_str or "nodename nor servname" in err_str:
            return {"success": False, "error": "域名解析失败", "error_code": "dns_error"}
        if "connection refused" in err_str or "connect call failed" in err_str:
            return {"success": False, "error": "无法连接到目标服务器", "error_code": "connection_refused"}
        return {"success": False, "error": f"WebSocket连接失败: {e}", "error_code": "ws_error"}
    except Exception as e:
        err_str = str(e).lower()
        # websockets library raises InvalidStatus for HTTP 401/403 during handshake
        # websockets 15.0.1: status code is at e.response.status_code, not e.status_code
        status_code = getattr(e, "status_code", None)
        if status_code is None:
            _resp = getattr(e, "response", None)
            status_code = getattr(_resp, "status_code", None)
        if status_code in (401, 403):
            return {"success": False, "error": "API Key无效或已过期", "error_code": "auth_failed"}
        return {"success": False, "error": f"WebSocket连接失败: {e}", "error_code": "ws_error"}


async def _test_vllm_omni_ws_handshake(url: str, api_key: str) -> dict:
    """vLLM-Omni TTS WebSocket handshake-only probe (no application frames).

    Background: vLLM-Omni's /v1/audio/speech/stream speaks the Qwen custom
    protocol (session.config / input.text / input.done) and does not understand
    OpenAI Realtime's session.update. Reusing _test_websocket would cause vLLM
    to drop the connection and produce a false connectivity failure. This
    function performs the WebSocket handshake and immediately closes — a
    successful handshake proves the endpoint is reachable and (empty) auth
    passes; HTTP 401/403 is mapped to auth_failed exactly like _test_websocket
    so the frontend handles them uniformly (#1764 review round 6).

    When api_key is empty no Authorization header is sent (vLLM self-hosted
    deployments commonly run without auth).
    """
    import websockets

    # Backward compatibility with older websockets: <12 uses extra_headers; >=12 uses additional_headers.
    # Keep in sync with vllm_omni_tts_worker._connect_and_config (#1764, sixth review round+).
    ws_kwargs = {"open_timeout": 10, "close_timeout": 5}
    if api_key:
        ws_kwargs["additional_headers"] = {"Authorization": f"Bearer {api_key}"}

    try:
        async with asyncio.timeout(10):
            try:
                async with websockets.connect(url, **ws_kwargs) as ws:
                    _ = ws  # Prevent an unused-variable warning.
                    return {"success": True}
            except TypeError:
                if "additional_headers" in ws_kwargs:
                    ws_kwargs["extra_headers"] = ws_kwargs.pop("additional_headers")
                async with websockets.connect(url, **ws_kwargs) as ws:
                    _ = ws
                    return {"success": True}

    except (TimeoutError, asyncio.TimeoutError):
        return {"success": False, "error": "请求超时（10秒）", "error_code": "timeout"}
    except ssl.SSLError:
        return {"success": False, "error": "SSL证书验证失败", "error_code": "ssl_error"}
    except OSError as e:
        err_str = str(e).lower()
        if "getaddrinfo" in err_str or "name or service not known" in err_str or "nodename nor servname" in err_str:
            return {"success": False, "error": "域名解析失败", "error_code": "dns_error"}
        if "connection refused" in err_str or "connect call failed" in err_str:
            return {"success": False, "error": "无法连接到目标服务器", "error_code": "connection_refused"}
        return {"success": False, "error": f"WebSocket连接失败: {e}", "error_code": "ws_error"}
    except Exception as e:
        # websockets 15.0.1: 401/403 uses e.response.status_code; align with _test_websocket.
        status_code = getattr(e, "status_code", None)
        if status_code is None:
            _resp = getattr(e, "response", None)
            status_code = getattr(_resp, "status_code", None)
        if status_code in (401, 403):
            return {"success": False, "error": "API Key无效或已过期", "error_code": "auth_failed"}
        return {"success": False, "error": f"WebSocket连接失败: {e}", "error_code": "ws_error"}


async def _test_doubao_tts_connectivity(url: str, api_key: str, model: str = "", voice_id: str = "") -> dict:
    import httpx
    from utils.doubao_tts import (
        DoubaoTtsError,
        build_doubao_tts_payload,
        doubao_api_headers,
        doubao_tts_url,
        extract_doubao_audio_bytes,
        DOUBAO_TTS_DEFAULT_BASE_URL,
        DOUBAO_TTS_DEFAULT_RESOURCE_ID,
    )

    speaker = (voice_id or "").strip()
    if not speaker:
        return {"success": False, "error": "缺少 Voice ID", "error_code": "missing_params"}

    base_url = (url or DOUBAO_TTS_DEFAULT_BASE_URL).strip()
    resource_id = (model or DOUBAO_TTS_DEFAULT_RESOURCE_ID).strip()
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                doubao_tts_url(base_url),
                headers=doubao_api_headers(api_key, resource_id),
                json=build_doubao_tts_payload("测试", speaker, context_texts=()),
            )
        if resp.status_code in (401, 403):
            return {"success": False, "error": "API Key无效或已过期", "error_code": "auth_failed"}
        if resp.status_code == 429:
            return {"success": True}
        if resp.status_code != 200:
            return {"success": False, "error": f"HTTP {resp.status_code}", "error_code": "unknown"}
        if not extract_doubao_audio_bytes(resp.content):
            return {"success": False, "error": "豆包 TTS 未返回音频数据", "error_code": "empty_response"}
        return {"success": True}
    except DoubaoTtsError as exc:
        return {"success": False, "error": str(exc), "error_code": "unknown"}
    except httpx.TimeoutException:
        return {"success": False, "error": "请求超时（10秒）", "error_code": "timeout"}
    except httpx.ConnectError as exc:
        err_str = str(exc).lower()
        if "getaddrinfo" in err_str or "name or service" in err_str or "nodename" in err_str:
            return {"success": False, "error": "域名解析失败", "error_code": "dns_error"}
        return {"success": False, "error": "无法连接到目标服务器", "error_code": "connection_refused"}
    except ssl.SSLError:
        return {"success": False, "error": "SSL证书验证失败", "error_code": "ssl_error"}
    except Exception as exc:
        return {"success": False, "error": str(exc), "error_code": "unknown"}


async def _test_qwen_token_plan_tts_connectivity(url: str, api_key: str, model: str = "", voice_id: str = "") -> dict:
    import httpx
    from utils.qwen_token_plan_tts import (
        QwenTokenPlanTtsError,
        build_qwen_token_plan_tts_payload,
        extract_qwen_token_plan_audio,
        qwen_token_plan_api_headers,
        qwen_token_plan_key_looks_like_bailian_key,
        qwen_token_plan_tts_url,
        select_qwen_token_plan_tts_voice,
        QWEN_TOKEN_PLAN_TTS_DEFAULT_MODEL,
    )

    try:
        # Whitelisted HTTPS hosts only: the probe sends the subscription key.
        api_url = qwen_token_plan_tts_url(url)
    except ValueError:
        return {"success": False, "error": "Token Plan 地址必须是 https 的 Token Plan 域名", "error_code": "token_plan_url_invalid"}
    voice, _ = select_qwen_token_plan_tts_voice(voice_id)
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            # Non-streaming: the reply carries only a signed URL, which is enough to prove the key works.
            resp = await client.post(
                api_url,
                headers=qwen_token_plan_api_headers(api_key, stream=False),
                json=build_qwen_token_plan_tts_payload(
                    "测试", voice, model=(model or QWEN_TOKEN_PLAN_TTS_DEFAULT_MODEL).strip(),
                ),
            )
        if resp.status_code in (401, 403):
            if qwen_token_plan_key_looks_like_bailian_key(api_key):
                # A hint only; the key is still saved as entered.
                return {"success": False, "error": "Token Plan 需要 sk-sp- 开头的专属 Key", "error_code": "token_plan_key_mismatch"}
            return {"success": False, "error": "API Key无效或已过期", "error_code": "auth_failed"}
        if resp.status_code == 429:
            return {"success": True}
        if resp.status_code != 200:
            return {"success": False, "error": f"HTTP {resp.status_code}", "error_code": "unknown"}
        chunk, audio_url, _ = extract_qwen_token_plan_audio(resp.json())
        if not chunk and not audio_url:
            return {"success": False, "error": "Token Plan TTS 未返回音频数据", "error_code": "empty_response"}
        return {"success": True}
    except QwenTokenPlanTtsError as exc:
        return {"success": False, "error": str(exc), "error_code": "unknown"}
    except ValueError:
        return {"success": False, "error": "响应格式错误", "error_code": "invalid_response"}
    except httpx.TimeoutException:
        return {"success": False, "error": "请求超时（10秒）", "error_code": "timeout"}
    except httpx.ConnectError as exc:
        err_str = str(exc).lower()
        if "getaddrinfo" in err_str or "name or service" in err_str or "nodename" in err_str:
            return {"success": False, "error": "域名解析失败", "error_code": "dns_error"}
        return {"success": False, "error": "无法连接到目标服务器", "error_code": "connection_refused"}
    except ssl.SSLError:
        return {"success": False, "error": "SSL证书验证失败", "error_code": "ssl_error"}
    except Exception as exc:
        return {"success": False, "error": str(exc), "error_code": "unknown"}


async def _test_openai_tts_connectivity(
    url: str,
    api_key: str,
    model: str = "",
    voice_id: str = "",
) -> dict:
    """Probe the speech endpoint instead of an unrelated chat completion."""

    import httpx
    from utils.openai_tts import (
        OpenAITtsConfigError,
        build_openai_tts_payload,
        openai_tts_extra_body,
        openai_tts_headers,
        openai_tts_speech_url,
    )

    try:
        endpoint = openai_tts_speech_url(url)
        payload = build_openai_tts_payload("测试", model, voice_id)
        payload.update(openai_tts_extra_body(url))
    except OpenAITtsConfigError as exc:
        return {"success": False, "error": str(exc), "error_code": "missing_params"}

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                endpoint,
                headers=openai_tts_headers(api_key),
                json=payload,
            )
        if response.status_code in (401, 403):
            return {"success": False, "error": "API Key无效或已过期", "error_code": "auth_failed"}
        if response.status_code == 429:
            return {"success": True}
        if response.status_code < 200 or response.status_code >= 300:
            return {"success": False, "error": f"HTTP {response.status_code}", "error_code": "unknown"}
        if not response.content:
            return {
                "success": False,
                "error": "OpenAI-compatible TTS 未返回音频数据",
                "error_code": "empty_response",
            }
        return {"success": True}
    except httpx.TimeoutException:
        return {"success": False, "error": "请求超时（15秒）", "error_code": "timeout"}
    except httpx.ConnectError as exc:
        err_str = str(exc).lower()
        if "getaddrinfo" in err_str or "name or service" in err_str or "nodename" in err_str:
            return {"success": False, "error": "域名解析失败", "error_code": "dns_error"}
        return {"success": False, "error": "无法连接到目标服务器", "error_code": "connection_refused"}
    except ssl.SSLError:
        return {"success": False, "error": "SSL证书验证失败", "error_code": "ssl_error"}
    except Exception as exc:
        return {"success": False, "error": str(exc), "error_code": "unknown"}


def _normalize_provider_url_candidates(profile: dict[str, Any], primary_field: str) -> list[str]:
    """Read the provider's primary URL and candidate URLs, removing blanks and duplicates while preserving order."""
    raw_candidates: list[Any] = [profile.get(primary_field)]
    list_field = f"{primary_field}s"
    configured_candidates = profile.get(list_field)
    if isinstance(configured_candidates, list):
        raw_candidates.extend(configured_candidates)
    elif isinstance(configured_candidates, str):
        raw_candidates.append(configured_candidates)

    result: list[str] = []
    seen: set[str] = set()
    for raw_url in raw_candidates:
        url = str(raw_url or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        result.append(url)
    return result


def _speaks_anthropic_messages(dialect: str | None) -> bool:
    """The request dialect (provider key or protocol) uses the Anthropic Messages API."""
    from config.providers import is_anthropic_messages_dialect

    return is_anthropic_messages_dialect(dialect)


def _normalize_provider_type(profile: dict[str, Any] | None, dialect: str | None = None) -> str:
    provider_type = str((profile or {}).get("provider_type") or "openai_compatible").strip().lower()
    if provider_type not in ("openai_compatible", "anthropic", "websocket", "tts", "decision", "chatgpt"):
        return "openai_compatible"
    if provider_type == "openai_compatible" and _speaks_anthropic_messages(dialect):
        return "anthropic"
    return provider_type


async def _test_decision_endpoint(
    url: str,
    api_key: str,
    model: str = "",
    protocol: str = "",
    is_free: bool = False,
    profile_protocol: str = "",
    profile_model: str = "",
    dialect: str = "",
) -> dict:
    """Test a native Decisions API endpoint with a minimal single-question probe."""
    import httpx
    from utils.decision_client import (
        BoolQuestion,
        DecisionClient,
        DecisionProtocolError,
        infer_decision_protocol,
        is_native_decision_protocol,
    )

    resolved_protocol = str(protocol or "").strip().lower()
    if not is_native_decision_protocol(resolved_protocol):
        resolved_protocol = infer_decision_protocol(
            model,
            url,
            dialect=dialect,
            profile_protocol=profile_protocol,
            profile_model=profile_model,
        )
    if not is_native_decision_protocol(resolved_protocol):
        if _speaks_anthropic_messages(dialect):
            return await _test_anthropic(url, api_key, model=model, is_free=is_free, dialect=dialect)
        return await _test_openai_compatible(url, api_key, model=model, is_free=is_free, dialect=dialect)

    if not str(model or "").strip():
        return {"success": False, "error": "缺少模型 ID", "error_code": "missing_params"}

    client = DecisionClient()
    try:
        resp = await client.decide(
            state="ping",
            questions={"ok": BoolQuestion(instructions="Is this a connectivity check?")},
            config={
                "model": model,
                "base_url": url,
                "api_key": api_key,
                "decision_protocol": resolved_protocol,
                "decision_url": url if url.rstrip("/").lower().endswith(("/systemone", "/decisions")) else "",
                **({"api_protocol": dialect} if dialect else {}),
            },
            timeout=10.0,
            allow_fallback=False,
            respect_cooldown=False,
            call_type="connectivity_test",
        )
        ok_answer = (resp.answers or {}).get("ok") if resp is not None else None
        if ok_answer is None or not isinstance(getattr(ok_answer, "value", None), bool):
            return {
                "success": False,
                "error": "决策模型未返回有效应答",
                "error_code": "invalid_response",
            }
        return {"success": True}
    except DecisionProtocolError as e:
        status = e.status_code
        if e.error_code == "workspace_mismatch":
            return {
                "success": False,
                "error": "API Host 和 API Key 不属于同一个百炼业务空间",
                "error_code": "workspace_mismatch",
            }
        if status in (401, 403):
            return {"success": False, "error": "API Key无效或已过期", "error_code": "auth_failed"}
        if status == 429:
            return {"success": True}
        if is_free and status == 400:
            return {"success": True}
        if status is not None:
            return {"success": False, "error": f"HTTP {status}", "error_code": "unknown"}
        return {"success": False, "error": str(e), "error_code": "unknown"}
    except (httpx.TimeoutException, TimeoutError, asyncio.TimeoutError):
        return {"success": False, "error": "请求超时（10秒）", "error_code": "timeout"}
    except ssl.SSLError:
        return {"success": False, "error": "SSL证书验证失败", "error_code": "ssl_error"}
    except httpx.ConnectError as e:
        err_str = str(e).lower()
        if "getaddrinfo" in err_str or "name or service not known" in err_str or "nodename nor servname" in err_str:
            return {"success": False, "error": "域名解析失败", "error_code": "dns_error"}
        if "ssl" in err_str or "certificate" in err_str:
            return {"success": False, "error": "SSL证书验证失败", "error_code": "ssl_error"}
        return {"success": False, "error": "无法连接到目标服务器", "error_code": "connection_refused"}
    except Exception as e:
        return {"success": False, "error": str(e), "error_code": "unknown"}


async def _test_connectivity_candidates(
    urls: list[str],
    api_key: str,
    model: str,
    provider_type: str,
    is_free: bool,
    sub_type: str = "",
    voice_id: str = "",
    profile_protocol: str = "",
    profile_model: str = "",
    dialect: str = "",
) -> dict:
    """Probe the candidate URLs concurrently; return the first that succeeds.

    ``dialect`` is the request dialect real requests use: the provider (or
    subscription plan) key for built-ins, the protocol for a custom API.

    When sub_type='vllm_omni_tts' the OpenAI Realtime session.update probe in
    _test_websocket is bypassed in favour of a lightweight handshake-and-close
    probe, because vLLM-Omni's /v1/audio/speech/stream does not understand
    Realtime protocol frames — sending session.update would trigger an early
    server-side disconnect and produce a false negative (#1764 review round 6).
    """
    if not urls:
        return {"success": False, "error": "缺少必要参数", "error_code": "missing_params"}

    async def _run_one(candidate_url: str) -> dict:
        if provider_type == "websocket":
            if sub_type == "vllm_omni_tts":
                result = await _test_vllm_omni_ws_handshake(candidate_url, api_key)
            else:
                result = await _test_websocket(candidate_url, api_key, model=model)
        elif provider_type == "tts":
            if sub_type == "doubao_tts":
                result = await _test_doubao_tts_connectivity(
                    candidate_url,
                    api_key,
                    model=model,
                    voice_id=voice_id,
                )
            elif sub_type == "qwen_token_plan":
                result = await _test_qwen_token_plan_tts_connectivity(
                    candidate_url,
                    api_key,
                    model=model,
                    voice_id=voice_id,
                )
            elif sub_type == "openai_tts":
                result = await _test_openai_tts_connectivity(
                    candidate_url,
                    api_key,
                    model=model,
                    voice_id=voice_id,
                )
            else:
                result = {"success": False, "error": "不支持的 TTS 探测协议", "error_code": "unsupported"}
        elif provider_type == "chatgpt":
            from config import OPENAI_CONNECTIVITY_TEST_MAX_TOKENS
            from utils.llm_client.chatgpt_client import ChatGPTOutputLimitError, acreate_chatgpt_client
            client = await acreate_chatgpt_client(base_url=candidate_url, model=model,
                                                  max_completion_tokens=OPENAI_CONNECTIVITY_TEST_MAX_TOKENS, timeout=15)
            try:
                await client.ainvoke("Reply OK.")
                result = {"success": True, "message": "ChatGPT connected"}
            except ChatGPTOutputLimitError:
                # A valid response that spent this small probe budget on
                # reasoning still establishes model/account connectivity.
                result = {"success": True, "message": "ChatGPT connected"}
            except Exception:
                result = {"success": False, "error": "ChatGPT request failed. Check sign-in, model and plan usage.", "error_code": "chatgpt_unavailable"}
            finally:
                await client.aclose()
        elif provider_type == "anthropic":
            result = await _test_anthropic(candidate_url, api_key, model=model, is_free=is_free, dialect=dialect)
        elif provider_type == "decision":
            result = await _test_decision_endpoint(
                candidate_url,
                api_key,
                model=model,
                protocol=sub_type,
                is_free=is_free,
                profile_protocol=profile_protocol,
                profile_model=profile_model,
                dialect=dialect,
            )
        else:
            result = await _test_openai_compatible(
                candidate_url, api_key, model=model, is_free=is_free, dialect=dialect,
            )
        return result

    result = await race_candidate_requests(urls, _run_one)
    if result.get("success"):
        return result
    result = dict(result)
    result.setdefault("success", False)
    result["resolved_url"] = None
    if len(urls) > 1:
        result["error"] = result.get("error") or "所有候选 URL 均不可用"
        logger.info(
            "[ConnectivityTest] 候选 URL 均未通过: %s",
            ", ".join(_redact_url_for_log(url) for url in urls),
        )
    return result


def _get_save_provider_api_key(core_cfg: dict, api_config: dict, provider_key: str) -> str:
    """Extract the provider's API key from the config being saved."""
    provider_key = str(provider_key or "").strip()
    if provider_key == "free":
        return "free-access"

    core_provider = str(core_cfg.get("coreApi") or "").strip()
    core_key = str(core_cfg.get("coreApiKey") or "").strip()

    registry_entry = (api_config.get("api_key_registry") or {}).get(provider_key, {})
    field_name = registry_entry.get("config_field") if isinstance(registry_entry, dict) else ""
    provider_key_value = str(core_cfg.get(field_name) or "").strip() if field_name else ""

    if provider_key_value:
        return provider_key_value
    if provider_key == core_provider and core_key:
        return core_key
    # Do not use coreApiKey as a fallback for the assist provider: when core/assist use different
    # providers (for example, coreApi=openai + assistApi=qwen_intl), coreApiKey is
    # OpenAI's key, and using it against the qwen_intl candidate URL will always return 401 →
    # _auto_resolve_provider_urls_for_save incorrectly reports a connectivity failure → it removes
    # the previously verified qwen_intl region pin (Codex P2 #3258802582).
    # The only case that should fall back to coreApiKey is provider_key == core_provider,
    # already handled above; return an empty string here so _build_save_connectivity_targets
    # filters out this target, skips this probe, and preserves the previous resolvedProviderUrls value.
    return ""


def _build_save_connectivity_targets(core_cfg: dict, api_config: dict) -> dict[str, dict[str, Any]]:
    """Collect the built-in providers that need auto-detection on save."""
    targets: dict[str, dict[str, Any]] = {}
    core_providers = api_config.get("core_api_providers", {}) or {}
    assist_providers = api_config.get("assist_api_providers", {}) or {}

    def _add(scope: str, provider_key: str) -> None:
        provider_key = str(provider_key or "").strip()
        if not provider_key:
            return

        if scope == "core":
            profile = core_providers.get(provider_key)
            if not isinstance(profile, dict):
                return
            urls = _normalize_provider_url_candidates(profile, "core_url")
            model = profile.get("core_model", "")
            provider_type = "websocket"
        else:
            profile = assist_providers.get(provider_key)
            if not isinstance(profile, dict):
                return
            urls = _normalize_provider_url_candidates(profile, "openrouter_url")
            model = profile.get("conversation_model", "")
            provider_type = _normalize_provider_type(profile, provider_key)

        # A single URL does not need candidate-region resolution; the page-wide check handles normal connectivity status.
        if len(urls) < 2:
            return

        api_key = _get_save_provider_api_key(core_cfg, api_config, provider_key)
        if not api_key and not profile.get("is_free_version", False):
            return

        targets[f"{scope}:{provider_key}"] = {
            "scope": scope,
            "provider_key": provider_key,
            "urls": urls,
            "api_key": api_key,
            "model": model,
            "provider_type": provider_type,
            "is_free": profile.get("is_free_version", False),
            "label": profile.get("name", provider_key),
            "dialect": provider_key,
        }

    core_provider = str(core_cfg.get("coreApi") or "qwen").strip()
    # Always respect an explicitly selected assistApi (free and paid tiers can be combined in either direction);
    # use the coreApi preference as the default only when missing: core=free defaults to free, all others default to qwen.
    # Keep this consistent with the resolution rules in ConfigManager.get_core_config().
    assist_provider = str(core_cfg.get("assistApi") or "").strip()
    if not assist_provider:
        assist_provider = "free" if core_provider == "free" else "qwen"

    from utils.config_manager import _as_bool

    _add("core", core_provider)
    _add("assist", assist_provider)

    if _as_bool(core_cfg.get("enableCustomApi", False)):
        model_types = [
            "conversation", "memory", "gameMain", "gameSummary", "recognition",
            "decision", "vision", "agent", "agentAdvanced", "agentSmall", "gameRecognition", "omni", "tts",
        ]
        def _add_model_target(model_type: str, provider: str, seen: set[str] | None = None) -> None:
            seen = seen or set()
            provider = str(provider or "").strip()
            if not provider or provider == "custom":
                return
            seen_key = f"{model_type}:{provider}"
            if seen_key in seen:
                return
            seen.add(seen_key)
            if provider == "follow_core":
                _add("core" if model_type == "omni" else "assist", core_provider)
            elif provider == "follow_assist":
                _add("assist", assist_provider)
            elif provider == "follow_conversation":
                _add_model_target("conversation", str(core_cfg.get("conversationModelProvider") or "follow_assist"), seen)
            elif provider == "follow_memory":
                _add_model_target("memory", str(core_cfg.get("memoryModelProvider") or "follow_assist"), seen)
            else:
                _add("core" if model_type == "omni" else "assist", provider)

        for model_type in model_types:
            provider = str(core_cfg.get(f"{model_type}ModelProvider") or "").strip()
            _add_model_target(model_type, provider)

    return targets


async def _auto_resolve_provider_urls_for_save(
    core_cfg: dict,
    checked_resolved_urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    """When saving the API config, auto-detect candidate URLs and persist the regional URL that passes."""
    from utils.api_config_loader import get_config as _get_api_config

    api_config = _get_api_config()
    targets = _build_save_connectivity_targets(core_cfg, api_config)
    summary: dict[str, Any] = {
        "total": len(targets),
        "success": 0,
        "failed": 0,
        "resolved_urls": {},
        "results": {},
    }
    # Start from the resolved snapshot already stored in core_cfg (the _resolvedProviderUrls
    # passed along by the frontend in this save, plus the value persisted last time); auto-resolve changes only providers in the current targets.
    # Keep previously verified URLs for other providers; for example, the core may use GPT
    # while CosyVoice intl still uses the US endpoint for assist:qwen_intl, so saving non-Qwen settings
    # must not also clear the intl region memory.
    existing_resolved: dict[str, str] = {
        str(k): str(v)
        for k, v in (core_cfg.get("resolvedProviderUrls") or {}).items()
        if isinstance(k, str) and isinstance(v, str)
    }
    if not targets:
        core_cfg["resolvedProviderUrls"] = existing_resolved
        return summary

    resolved_urls: dict[str, str] = dict(existing_resolved)

    pending_targets: dict[str, dict[str, Any]] = {}
    checked_resolved_urls = checked_resolved_urls if isinstance(checked_resolved_urls, dict) else {}
    for target_key, target in targets.items():
        checked_url = str(checked_resolved_urls.get(target_key) or "").strip()
        if checked_url and checked_url in target["urls"]:
            resolved_urls[target_key] = checked_url
            summary["success"] += 1
            summary["resolved_urls"][target_key] = checked_url
            summary["results"][target_key] = {
                "success": True,
                "error": None,
                "error_code": None,
                "resolved_url": checked_url,
            }
        else:
            pending_targets[target_key] = target

    if not pending_targets:
        core_cfg["resolvedProviderUrls"] = resolved_urls
        return summary

    async def _run_target(target_key: str, target: dict[str, Any]) -> tuple[str, dict]:
        result = await _test_connectivity_candidates(
            target["urls"],
            target["api_key"],
            target["model"],
            target["provider_type"],
            target["is_free"],
            dialect=target.get("dialect", ""),
        )
        return target_key, result

    task_results = await asyncio.gather(
        *(_run_target(key, target) for key, target in pending_targets.items()),
        return_exceptions=True,
    )

    for item in task_results:
        if isinstance(item, Exception):
            summary["failed"] += 1
            continue
        target_key, result = item
        clean_result = {
            "success": bool(result.get("success")),
            "error": result.get("error"),
            "error_code": result.get("error_code"),
            "resolved_url": result.get("resolved_url"),
        }
        summary["results"][target_key] = clean_result
        if result.get("success") and result.get("resolved_url"):
            summary["success"] += 1
            resolved_urls[target_key] = result["resolved_url"]
            summary["resolved_urls"][target_key] = result["resolved_url"]
        else:
            summary["failed"] += 1
            # A target that failed this time must also discard its old resolved value, to avoid continuing to call an old URL that is not reachable
            # (semantics previously requested by CodeRabbit #3258131687). Other providers not tested
            # are retained by existing_resolved and remain unaffected.
            resolved_urls.pop(target_key, None)
            summary["resolved_urls"].pop(target_key, None)

    core_cfg["resolvedProviderUrls"] = resolved_urls
    logger.info(
        "[ConnectivityTest] 保存前候选 URL 自动检测完成: success=%s failed=%s",
        summary["success"],
        summary["failed"],
    )
    return summary


@router.post("/test_connectivity")
async def test_connectivity(req: ConnectivityTestRequest) -> dict:
    """Test API connectivity.

    Two modes:
    1. Built-in provider: pass provider_key + provider_scope + api_key;
       the backend reads url/model/provider_type from api_providers.json.
    2. Custom API: pass url + api_key + model (+ provider_type);
       the frontend sends the full parameters and the backend uses them directly.

    The test strategy is chosen by provider_type:
    - openai_compatible (default): send a minimal chat completion request via ChatOpenAI (max_completion_tokens governed by CONNECTIVITY_TEST_MAX_TOKENS)
    - websocket: WebSocket handshake, closed immediately on success
    - anthropic: send a minimal Anthropic Messages request

    All requests have a 10-second timeout. The endpoint is async, so it naturally supports concurrent requests without blocking.
    """
    api_key_stripped = (req.api_key or "").strip()
    decision_fallback = ""
    decision_url_override_consumed = False
    mode1_sub_type = ""
    profile_protocol = ""
    profile_model = ""

    # --- Mode 1: Built-in provider (resolve config from api_providers.json) ---
    if req.provider_key and req.provider_scope:
        from utils.api_config_loader import get_config as _get_api_config

        api_config = _get_api_config()
        provider_key = req.provider_key.strip()
        scope = req.provider_scope.strip().lower()
        url_candidates: list[str] = []
        # Built-in providers speak their own dialect (config.providers tables).
        probe_dialect = provider_key

        if scope == "core":
            providers = api_config.get("core_api_providers", {})
            profile = providers.get(provider_key, {})
            url_stripped = profile.get("core_url", "")
            url_candidates = _normalize_provider_url_candidates(profile, "core_url")
            model = profile.get("core_model", "")
            provider_type = "websocket"
            is_free = profile.get("is_free_version", False)
            _source_label = profile.get("name", provider_key)
        elif scope == "assist":
            providers = api_config.get("assist_api_providers", {})
            profile = providers.get(provider_key, {})
            url_stripped = profile.get("openrouter_url", "")
            url_candidates = _normalize_provider_url_candidates(profile, "openrouter_url")
            # Use conversation_model as the test model (most representative)
            model = profile.get("conversation_model", "")
            provider_type = _normalize_provider_type(profile, provider_key)
            if provider_type == "chatgpt":
                model = (req.model or "").strip()
            is_free = profile.get("is_free_version", False)
            _source_label = profile.get("name", provider_key)
        elif scope == "decision":
            from utils.decision_client.schema import (
                infer_decision_protocol,
                is_native_decision_protocol,
            )

            providers = api_config.get("assist_api_providers", {})
            profile = providers.get(provider_key, {})
            profile_openrouter_url = profile.get("openrouter_url", "")
            profile_decision_url = str(profile.get("decision_url") or "").strip()
            profile_model = str(
                profile.get("decision_model") or profile.get("conversation_model") or ""
            ).strip()
            profile_protocol = str(profile.get("decision_protocol") or "").strip().lower()
            model = (req.model or "").strip() or profile_model
            is_free = profile.get("is_free_version", False)
            _source_label = f"{profile.get('name', provider_key)}（决策模型）"

            # Match runtime core_config.py: infer protocol from the provider's chat
            # base URL (profile_openrouter_url) + selected model first, and only pick
            # profile_decision_url when the resolved protocol is native. Otherwise a
            # regular chat model override on Gemini/OpenRouter/Qwen would be forced onto
            # the native endpoint by profile_decision_url's /decisions or /systemone suffix.
            resolved_protocol = infer_decision_protocol(
                model,
                profile_openrouter_url,
                dialect=provider_key,
                profile_protocol=profile_protocol,
                profile_model=profile_model,
            )
            profile_decision_url_template = str(profile.get("decision_url_template") or "").strip()
            regional_url = ""
            if profile_decision_url_template:
                from utils.http.url import same_endpoint

                # The page may pass the chat endpoint the key actually resolved to
                # (e.g. qwen_intl on the US host); only the primary one has a
                # workspace decision host. An endpoint that is not one of the
                # provider's own candidates (e.g. a stale saved one after the
                # candidate list changed) is never requested: it is ignored and
                # the probe falls back to the provider defaults.
                regional_url = (req.url or "").strip()
                if regional_url:
                    decision_url_override_consumed = True
                    if not any(
                        same_endpoint(regional_url, c)
                        for c in _normalize_provider_url_candidates(profile, "openrouter_url")
                    ):
                        regional_url = ""
            if (
                is_native_decision_protocol(resolved_protocol)
                and profile_decision_url_template
                and not profile_decision_url
            ):
                # Same rule as runtime core_config.py: the native endpoint exists only
                # on the workspace host, and a bare ID takes its region from the chat
                # endpoint the key resolved to. Without a usable host the runtime
                # decides with the profile's chat model, so probe exactly that
                # instead of a doomed URL.
                from utils.decision_client.workspace import (
                    InvalidWorkspaceHostError,
                    normalize_workspace_host,
                    resolve_workspace_decision_url,
                )

                submitted_workspace = req.workspace_host or req.workspace_id
                try:
                    workspace_host = normalize_workspace_host(submitted_workspace)
                except InvalidWorkspaceHostError:
                    return {"success": False, "error": "百炼 API Host 格式无效", "error_code": "invalid_workspace_id"}
                workspace_url, decision_fallback = resolve_workspace_decision_url(
                    profile_decision_url_template,
                    workspace_host,
                    regional_url or profile_openrouter_url,
                )
                if workspace_url:
                    profile_decision_url = workspace_url
                else:
                    resolved_protocol = "chat_fallback"
                    model = str(profile.get("recognition_model") or profile.get("memory_model") or "").strip()
                    _source_label = f"{profile.get('name', provider_key)}（决策模型·聊天回退）"
            if regional_url and not is_native_decision_protocol(resolved_protocol):
                # Chat probes (no workspace, unsupported region, or a chat-model
                # override) go to the endpoint the key resolved to.
                profile_openrouter_url = regional_url
            if is_native_decision_protocol(resolved_protocol):
                url_stripped = profile_decision_url or profile_openrouter_url
                url_candidates = (
                    [profile_decision_url]
                    if profile_decision_url
                    else _normalize_provider_url_candidates(profile, "openrouter_url")
                )
                provider_type = "decision"
                mode1_sub_type = resolved_protocol
            else:
                url_stripped = profile_openrouter_url
                url_candidates = (
                    [profile_openrouter_url]
                    if regional_url and profile_openrouter_url
                    else _normalize_provider_url_candidates(profile, "openrouter_url")
                )
                provider_type = _normalize_provider_type(profile, provider_key)
        else:
            return {"success": False, "error": "无效的 provider_scope", "error_code": "missing_params"}

        if not url_stripped:
            if scope == "decision":
                return {"success": False, "error": f"供应商 {_source_label} 暂不支持连通测试", "error_code": "missing_params"}
            # Provider has no core_url (e.g. Gemini uses SDK, not raw WebSocket).
            # Fall back to the assist profile's OpenAI-compatible endpoint to verify the key.
            assist_providers = api_config.get("assist_api_providers", {})
            assist_profile = assist_providers.get(provider_key, {})
            fallback_url = assist_profile.get("openrouter_url", "")
            fallback_model = assist_profile.get("conversation_model", "")
            if fallback_url and fallback_model:
                url_stripped = fallback_url
                url_candidates = _normalize_provider_url_candidates(assist_profile, "openrouter_url")
                model = fallback_model
                provider_type = _normalize_provider_type(assist_profile, provider_key)
                _source_label = assist_profile.get("name", profile.get("name", provider_key)) + "（通过辅助端点验证）"
            else:
                return {"success": False, "error": f"供应商 {_source_label} 暂不支持连通测试", "error_code": "missing_params"}
        elif req.url and req.url.strip() and not decision_url_override_consumed:
            override_url = req.url.strip()
            if scope not in ("assist", "decision") or provider_key != "mimo" or not _is_mimo_token_plan_url(override_url):
                return {"success": False, "error": "无效的 provider URL override", "error_code": "missing_params"}
            url_stripped = override_url
            url_candidates = [url_stripped]

    # --- Mode 2: Custom API (use frontend-provided params directly) ---
    else:
        if not req.url or not req.url.strip():
            return {"success": False, "error": "缺少必要参数", "error_code": "missing_params"}

        url_stripped = req.url.strip()
        url_candidates = [url_stripped]
        from config.providers import custom_slot_dialect

        # The same dialect the slot's real requests use (Kimi Code's endpoint included).
        probe_dialect = custom_slot_dialect(req.api_protocol, url_stripped)
        provider_type = _normalize_provider_type({"provider_type": req.provider_type}, probe_dialect)
        model = (req.model or ("" if provider_type == "chatgpt" else "gpt-3.5-turbo")).strip()
        is_free = bool(req.is_free)
        _source_label = _identify_provider_label(url_stripped, is_free)

    if provider_type == "chatgpt" and not model:
        return {"success": False, "error": "Choose a ChatGPT model before testing connectivity.", "error_code": "missing_params"}

    # sub_type is allowed only for Mode 2 (custom URL); for Mode 1 built-in providers,
    # api_providers.json determines provider_type/sub_type, which must not be overridden
    # by the frontend's sub_type (#1764, sixth review round).
    sub_type = mode1_sub_type
    if not (req.provider_key and req.provider_scope):
        sub_type = (req.sub_type or "").strip().lower()

    try:
        result = await _test_connectivity_candidates(
            url_candidates or [url_stripped],
            api_key_stripped,
            model,
            provider_type,
            is_free,
            sub_type=sub_type,
            voice_id=(req.voice_id or "").strip(),
            profile_protocol=profile_protocol,
            profile_model=profile_model,
            dialect=probe_dialect,
        )
    except Exception as e:
        logger.exception("[ConnectivityTest] 未预期的异常")
        result = {"success": False, "error": str(e), "error_code": "unknown"}
    if decision_fallback:
        # Lets the settings page say "chat model stands in for the decision model".
        result = {**result, "decision_fallback": decision_fallback}

    # Per-result log: provider/custom + success/failure.
    if result.get("success"):
        logger.info("[ConnectivityTest] %s 连通", _source_label)
    else:
        logger.info("[ConnectivityTest] %s 失败: %s", _source_label, result.get("error_code", "unknown"))

    return result


def _identify_provider_label(url: str, is_free: bool) -> str:
    """Identify which provider a URL belongs to and return a human-readable label.
    Known providers show their name; custom ones show the full URL.
    """
    _KNOWN_PROVIDERS = {
        "lanlan.tech": "免费版",
        "dashscope.aliyuncs.com": "阿里百炼",
        "dashscope-intl.aliyuncs.com": "阿里国际版",
        "dashscope-us.aliyuncs.com": "阿里国际版（美国）",
        "api.openai.com": "OpenAI",
        "open.bigmodel.cn": "智谱",
        "api.stepfun.com": "阶跃星辰",
        "api.siliconflow.cn": "硅基流动",
        "generativelanguage.googleapis.com": "Gemini",
        "api.moonshot.cn": "Kimi",
        "api.kimi.com": "Kimi Code",
        "api.xiaomimimo.com": "MiMo",
        "token-plan-cn.xiaomimimo.com": "MiMo Token Plan",
        "token-plan-sgp.xiaomimimo.com": "MiMo Token Plan",
        "token-plan-ams.xiaomimimo.com": "MiMo Token Plan",
        "token-plan.cn-beijing.maas.aliyuncs.com": "阿里百炼 Token Plan",
        "token-plan.maas.qianwenaiapi.com": "阿里百炼 Token Plan",
    }
    url_lower = url.lower()
    for domain, name in _KNOWN_PROVIDERS.items():
        if domain in url_lower:
            if is_free:
                return f"{name}(免费)"
            return name
    # Custom URL: display after redaction (remove sensitive query parameters).
    return f"自定义({_redact_url_for_log(url)})"


def _redact_url_for_log(url: str) -> str:
    """Redact sensitive query parameters and userinfo before logging a custom endpoint URL."""
    try:
        parsed = urllib.parse.urlsplit(url)

        # Redact userinfo (https://user:pass@host/ → https://***:***@host/)
        netloc = parsed.netloc
        if '@' in netloc:
            host_part = netloc.split('@', 1)[1]
            netloc = f"***:***@{host_part}"

        # Redact sensitive query parameters
        sensitive_keys = {
            "api_key", "apikey", "key", "token", "access_token", "authorization",
            "signature", "sig", "client_secret", "password", "jwt", "bearer",
        }
        if parsed.query:
            query_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            redacted_pairs = [
                (k, "***" if k.lower() in sensitive_keys else v)
                for k, v in query_pairs
            ]
            redacted_query = urllib.parse.urlencode(redacted_pairs)
        else:
            redacted_query = ""

        return urllib.parse.urlunsplit((parsed.scheme, netloc, parsed.path, redacted_query, parsed.fragment))
    except Exception:
        return url
