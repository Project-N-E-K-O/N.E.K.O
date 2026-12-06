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

"""Upstream model list endpoint (/list_models) for the API settings page."""

from ._shared import logger, router
from .candidate_requests import race_candidate_requests
from .connectivity import (
    _classify_anthropic_error,
    _classify_openai_error,
    _get_save_provider_api_key,
    _identify_provider_label,
    _is_mimo_token_plan_url,
    _normalize_provider_type,
    _normalize_provider_url_candidates,
)
from .core_config import CORE_CONFIG_MODEL_TYPES, is_core_config_secret_placeholder

import asyncio
import urllib.parse
from typing import Any, Optional
from pydantic import BaseModel

from utils.http.url import same_endpoint
from utils.config_manager import _as_bool
from utils.decision_client.openrouter_catalog import is_openrouter_dialect


_MODEL_LIST_TIMEOUT_SECONDS = 15.0
# Aggregators like OpenRouter have hundreds of models; the frontend needs only IDs, so cap response size.
_MODEL_LIST_MAX_ITEMS = 2000
# Gemini's OpenAI-compatible list IDs use models/gemini-2.5-flash; requests use bare names. Preserve other providers' IDs.
_GEMINI_MODEL_ID_PREFIX = "models/"


class ModelListRequest(BaseModel):
    """Request model for listing upstream models.

    Two modes, mirroring the connectivity test:
    1. Built-in provider: provide provider_key (+ api_key). The endpoint comes
       from api_providers.json only, so a stored key never leaves for a URL the
       page supplied.
    2. Custom endpoint: provide url + api_key (+ model_type). A masked api_key
       is resolved to the slot's stored key only while url is the slot's saved
       endpoint.
    """
    provider_key: Optional[str] = None
    url: Optional[str] = ""
    api_key: Optional[str] = ""
    provider_type: Optional[str] = "openai_compatible"
    model_type: Optional[str] = ""
    key_source: Optional[str] = ""
    # Custom mode only: the slot's interface protocol (config.providers.API_PROTOCOLS).
    api_protocol: Optional[str] = ""


def _failure(error_code: str, error: str) -> dict[str, Any]:
    return {"success": False, "error": error, "error_code": error_code}


def _is_http_url(url: str) -> bool:
    try:
        return urllib.parse.urlsplit(url).scheme.lower() in ("http", "https")
    except Exception:
        return False


def _resolve_provider_target(req: ModelListRequest, core_cfg: dict, api_config: dict) -> dict[str, Any]:
    """Resolve urls/key/protocol for a built-in assist provider."""
    provider_key = (req.provider_key or "").strip()
    profile = (api_config.get("assist_api_providers") or {}).get(provider_key)
    if not isinstance(profile, dict):
        return _failure("unsupported", "未知的服务商")
    if _as_bool(profile.get("is_free_version")) or _as_bool(profile.get("fixed_model")):
        return _failure("unsupported", "该服务商的模型是固定的")

    urls = _normalize_provider_url_candidates(profile, "openrouter_url")
    resolved_url_key = f"assist:{provider_key}"
    use_token_plan = False
    override_url = (req.url or "").strip()
    # The frontend may switch MiMo only to its HTTPS Token Plan endpoint; other providers use api_providers.json URLs exclusively.
    if override_url and provider_key == "mimo" and _is_mimo_token_plan_url(override_url):
        urls = [override_url] + [
            url for url in _normalize_provider_url_candidates(profile, "token_plan_openrouter_url")
            if url != override_url and _is_mimo_token_plan_url(url)
        ]
        use_token_plan = True
        resolved_url_key = "assist:mimo_token_plan"

    resolved_urls = core_cfg.get("resolvedProviderUrls")
    saved_url = (
        str(resolved_urls.get(resolved_url_key) or "").strip()
        if isinstance(resolved_urls, dict)
        else ""
    )
    if saved_url in urls:
        urls = [saved_url] + [url for url in urls if url != saved_url]
    urls = [url for url in urls if _is_http_url(url)]
    if not urls:
        return _failure("unsupported", "该服务商没有可拉取模型列表的 HTTP 端点")

    submitted_key = req.api_key if isinstance(req.api_key, str) else ""
    if submitted_key.strip() and not is_core_config_secret_placeholder(submitted_key):
        api_key = submitted_key.strip()
    elif use_token_plan:
        api_key = str(core_cfg.get("assistApiKeyMimoTokenPlan") or "").strip()
    elif req.key_source == "core":
        if core_cfg.get("coreApi") == provider_key:
            api_key = (str(core_cfg.get("coreApiKey") or "").strip()
                       or _get_save_provider_api_key(core_cfg, api_config, provider_key))
        else:
            # Unsaved provider switches may reuse only that provider's key-book
            # entry; the resolver never borrows the previous core provider's key.
            api_key = _get_save_provider_api_key(core_cfg, api_config, provider_key)
            if not api_key:
                return _failure("core_key_required", "语音模型供应商已改变，请重新填写 API Key")
    elif (req.model_type or "").strip() == "asr":
        if is_core_config_secret_placeholder(submitted_key):
            from utils.config_manager.core_config import asr_slot_vendor_key

            registry_entry = (api_config.get("api_key_registry") or {}).get(provider_key)
            key_book_field = (
                str(registry_entry.get("config_field") or "")
                if isinstance(registry_entry, dict)
                else ""
            )
            api_key = asr_slot_vendor_key(core_cfg, provider_key.lower(), key_book_field)
        else:
            # Only the mask means "the saved key"; a blank field means cleared in the form,
            # matching the ASR connectivity test and the running slot.
            api_key = ""
    else:
        api_key = _get_save_provider_api_key(core_cfg, api_config, provider_key)

    return {
        "urls": urls,
        "api_key": api_key,
        "provider_type": _normalize_provider_type(profile, provider_key),
        # Built-in providers speak their own dialect (config.providers tables).
        "dialect": provider_key,
    }


def _resolve_custom_target(req: ModelListRequest, core_cfg: dict) -> dict[str, Any]:
    """Resolve url/key/protocol for a user-typed endpoint."""
    url = (req.url or "").strip()
    if not url:
        return _failure("missing_params", "缺少 API URL")
    if not _is_http_url(url):
        return _failure("unsupported", "只有 HTTP(S) 端点支持拉取模型列表")

    is_asr = (req.model_type or "").strip() == "asr"
    if is_asr:
        from main_logic.asr_client.slot import (
            custom_asr_models_base_url,
            normalize_custom_asr_url,
            saved_custom_asr_key_may_go_to,
        )

        # The slot accepts a base URL or the full transcription URL; compare
        # credentials on the normalized request URL so equivalent spellings
        # share the saved key and different endpoints still never do.
        url = normalize_custom_asr_url(url)
        if not url:
            return _failure("unsupported", "只有 HTTP(S) 端点支持拉取模型列表")

    submitted_key = req.api_key if isinstance(req.api_key, str) else ""
    if is_core_config_secret_placeholder(submitted_key):
        from utils.config_manager.api_protocol_migration import migrate_custom_slot_protocols
        from utils.config_manager.gptsovits_migration import migrate_legacy_gptsovits_provider
        from utils.config_manager.tier_renames import canonical_model_type, migrate_renamed_tier_fields
        model_type = canonical_model_type((req.model_type or "").strip())
        # A file still under the old tier names (emotion / summary) holds the key there.
        saved = dict(core_cfg)
        migrate_renamed_tier_fields(saved)
        migrate_custom_slot_protocols(saved)
        migrate_legacy_gptsovits_provider(saved)
        stored_url = ""
        stored_key = ""
        if model_type in CORE_CONFIG_MODEL_TYPES:
            stored_url = str(saved.get(f"{model_type}ModelUrl") or "").strip()
            stored_key = str(saved.get(f"{model_type}ModelApiKey") or "").strip()
        # Saved keys belong only to their saved endpoints: reusing one after editing the URL would send credentials elsewhere.
        if is_asr:
            # The slot's own rules, shared with saving, the snapshot and the
            # connectivity test: which saved key it is (a hand-edited 0 is
            # one), and where that key may go.
            from utils.config_manager.core_config import custom_asr_slot_key

            stored_key = custom_asr_slot_key(saved)
            key_may_be_reused = saved_custom_asr_key_may_go_to(stored_url, url)
        else:
            key_may_be_reused = bool(stored_url) and same_endpoint(url, stored_url)
        if not (stored_key and key_may_be_reused):
            return _failure("key_required", "已保存的 Key 只能用于保存时的地址，请重新填写 API Key")
        api_key = stored_key
    else:
        api_key = submitted_key.strip()

    if is_asr:
        # /models hangs off the OpenAI-compatible base (.../v1).
        url = custom_asr_models_base_url(url)
        if not url:
            return _failure("unsupported", "只有 HTTP(S) 端点支持拉取模型列表")
        from main_logic.asr_client.slot import custom_asr_url_for_key

        # Same rule as the slot's own request: its key wins over URL credentials.
        url = custom_asr_url_for_key(url, api_key)

    from config.providers import custom_slot_dialect

    # The same dialect the slot's real requests use (Kimi Code's endpoint included).
    dialect = custom_slot_dialect(req.api_protocol, url)
    provider_type = _normalize_provider_type({"provider_type": req.provider_type}, dialect)
    return {
        "urls": [url],
        "api_key": api_key,
        "provider_type": "anthropic" if provider_type == "anthropic" else "openai_compatible",
        "dialect": dialect,
    }


def _normalize_model_entries(
    raw_models: list[dict[str, str]], *, strip_gemini_prefix: bool
) -> list[dict[str, str]]:
    """Strip, de-duplicate and sort the upstream entries by id."""
    entries: dict[str, dict[str, str]] = {}
    for item in raw_models:
        model_id = str(item.get("id") or "").strip()
        if strip_gemini_prefix and model_id.startswith(_GEMINI_MODEL_ID_PREFIX):
            model_id = model_id[len(_GEMINI_MODEL_ID_PREFIX):]
        if not model_id or model_id in entries:
            continue
        entry = {"id": model_id}
        name = str(item.get("name") or "").strip()
        if name and name != model_id:
            entry["name"] = name
        entries[model_id] = entry
    return sorted(entries.values(), key=lambda entry: entry["id"].lower())


def _classify_model_list_error(exc: Exception, provider_type: str) -> dict[str, Any]:
    status = getattr(exc, "status_code", None)
    if status in (404, 405):
        result = _failure("unsupported", "该端点不提供模型列表，请手动填写模型 ID")
        if status == 404:
            result["check_url"] = True
        return result
    if status == 429:
        return _failure("rate_limited", "请求过于频繁，请稍后再试")
    classify = _classify_anthropic_error if provider_type == "anthropic" else _classify_openai_error
    result = classify(exc)
    # Connectivity checks treat responses like 429 as reachable; model-list retrieval without data is failure.
    if result.get("success"):
        return _failure("unknown", str(exc))
    return result


async def _fetch_models(url: str, api_key: str, provider_type: str, dialect: str = "") -> dict[str, Any]:
    from config.providers import is_gemini_native_dialect
    from utils.llm_client import ChatAnthropic, ChatOpenAI

    try:
        if provider_type == "chatgpt":
            from utils.llm_client.chatgpt_client import acreate_chatgpt_client
            client = await acreate_chatgpt_client(base_url=url, timeout=_MODEL_LIST_TIMEOUT_SECONDS)
        elif provider_type == "anthropic":
            client = ChatAnthropic(
                base_url=url,
                api_key=api_key or None,
                timeout=_MODEL_LIST_TIMEOUT_SECONDS,
                max_retries=0,
                api_protocol=dialect,
            )
        else:
            client = ChatOpenAI(  # noqa: LLM_OUTPUT_BUDGET  # GET /models only, no completion generation.
                base_url=url,
                api_key=api_key or None,
                timeout=_MODEL_LIST_TIMEOUT_SECONDS,
                max_retries=0,
                api_protocol=dialect,
            )
        try:
            raw_models = await client.alist_models(limit=_MODEL_LIST_MAX_ITEMS)
        finally:
            await client.aclose()
    except Exception as exc:
        return _classify_model_list_error(exc, provider_type)

    models = _normalize_model_entries(raw_models, strip_gemini_prefix=is_gemini_native_dialect(dialect))
    if not models:
        return {**_failure("empty", "上游没有返回任何模型"), "resolved_url": url}
    return {"success": True, "models": models, "resolved_url": url}


async def _fetch_openrouter_decision_entries() -> list[dict[str, str]]:
    """OpenRouter's decision models, or ``[]`` when the list cannot be fetched."""
    from utils.decision_client.openrouter_catalog import fetch_openrouter_decision_models

    try:
        # httpx timeouts bound each step, not the whole request; keep the total in budget.
        return await asyncio.wait_for(fetch_openrouter_decision_models(), timeout=_MODEL_LIST_TIMEOUT_SECONDS)
    except Exception as exc:
        logger.info("[ModelList] OpenRouter 决策模型列表拉取失败: %s", type(exc).__name__)
        return []


def _with_openrouter_decision_models(
    result: dict[str, Any], fallback_url: str, decision_entries: list[dict[str, str]]
) -> dict[str, Any]:
    """Add OpenRouter's decision models (absent from its default list) ahead of the rest.

    When the decision list could not be fetched (*decision_entries* is empty),
    the chat list is kept and only the IDs the built-in catalog already knows
    are tagged.
    """
    if not result.get("success") and not decision_entries:
        return result
    merged = _normalize_model_entries(
        [*decision_entries, *(result.get("models") or [])], strip_gemini_prefix=False
    )
    resolved_url = result.get("resolved_url") or fallback_url
    return _tag_decision_models({"success": True, "models": merged, "resolved_url": resolved_url}, resolved_url)


def _tag_asr_models(result: dict[str, Any], vendor: str) -> dict[str, Any]:
    """Mark the models the vendor's speech-recognition request can use.

    Vendors' /models lists every model (chat, embedding, TTS, and ASR models
    that need another API) without a capability flag. For a named vendor the
    slot's own model families are tagged ``asr: true`` and listed first, and
    the vendor's default model is added when the listing omits it (DashScope
    does not list ``qwen3-asr-flash``). ``asr_filtered`` tells the picker
    whether the tags mean anything: a custom server names its models freely,
    so its list is returned untagged and the picker shows all of it.
    """
    from main_logic.asr_client.slot import ASR_SLOT_VENDORS, is_asr_model_candidate

    if not result.get("success"):
        return result
    spec = ASR_SLOT_VENDORS.get(str(vendor or "").strip().lower())
    models = [dict(entry) for entry in result.get("models") or []]
    if spec is None or not spec.filters_models:
        return {**result, "models": models, "asr_filtered": False}
    for entry in models:
        if is_asr_model_candidate(spec.vendor, entry["id"]):
            entry["asr"] = True
    if spec.default_model and not any(
        entry["id"].lower() == spec.default_model.lower() for entry in models
    ):
        models.append({"id": spec.default_model, "asr": True})
    models.sort(key=lambda entry: (not entry.get("asr"), entry["id"].lower()))
    return {**result, "models": models, "asr_filtered": True}


def _tag_decision_models(result: dict[str, Any], url: str, dialect: str = "") -> dict[str, Any]:
    """Mark models that use a native decision API on *url* with ``decision: true`` and list them first.

    Uses the same protocol rule as the runtime decision slot, so a tagged model
    is one the slot would call natively.
    """
    from utils.decision_client.schema import infer_decision_protocol, is_native_decision_protocol

    if not result.get("success"):
        return result
    models = [dict(entry) for entry in result.get("models") or []]
    for entry in models:
        if is_native_decision_protocol(infer_decision_protocol(entry["id"], url, dialect=dialect)):
            entry["decision"] = True
    models.sort(key=lambda entry: (not entry.get("decision"), entry["id"].lower()))
    return {**result, "models": models}


@router.post("/list_models")
async def list_models(req: ModelListRequest) -> dict:
    """List the models an upstream endpoint offers, for the model ID pickers."""
    from utils.api_config_loader import get_config as _get_api_config
    from utils.config_manager import get_config_manager

    api_config = await asyncio.to_thread(_get_api_config)
    if not isinstance(api_config, dict):
        api_config = {}
    try:
        core_cfg = await asyncio.to_thread(
            get_config_manager().load_json_config, "core_config.json", {}
        )
    except Exception:
        core_cfg = {}
    if not isinstance(core_cfg, dict):
        core_cfg = {}

    if (req.provider_key or "").strip():
        target = _resolve_provider_target(req, core_cfg, api_config)
    else:
        target = _resolve_custom_target(req, core_cfg)
    if "urls" not in target:
        return target

    # The decision slot on OpenRouter also needs the decision models, which are not
    # in its default list. Fetch them alongside, so both share one time budget that
    # stays below the page's request timeout.
    decision_task = None
    if (req.model_type or "").strip() == "decision" and is_openrouter_dialect(target.get("dialect")):
        decision_task = asyncio.create_task(_fetch_openrouter_decision_entries())
    try:
        result = await race_candidate_requests(
            target["urls"],
            lambda url: _fetch_models(url, target["api_key"], target["provider_type"], target.get("dialect", "")),
            timeout=_MODEL_LIST_TIMEOUT_SECONDS,
            prefer_configured_order=True,
            timeout_result=_failure("timeout", "拉取模型列表超时"),
        )
        if (req.provider_key or "").strip():
            result.pop("check_url", None)
        if decision_task is not None:
            result = _with_openrouter_decision_models(result, target["urls"][0], await decision_task)
        elif (req.model_type or "").strip() == "decision":
            result = _tag_decision_models(
                result, result.get("resolved_url") or target["urls"][0], target.get("dialect", ""),
            )
        elif (req.model_type or "").strip() == "asr":
            vendor = (req.provider_key or "").strip() or "custom"
            if result.get("success"):
                result = _tag_asr_models(result, vendor)
            elif result.get("error_code") == "empty" and (req.provider_key or "").strip():
                seeded = _tag_asr_models(
                    {
                        "success": True,
                        "models": [],
                        "resolved_url": result.get("resolved_url") or target["urls"][0],
                    },
                    vendor,
                )
                if seeded.get("models"):
                    result = seeded
    finally:
        if decision_task is not None and not decision_task.done():
            decision_task.cancel()
    if result.get("success"):
        logger.info(
            "[ModelList] %s 拉取到 %d 个模型",
            _identify_provider_label(result["resolved_url"], False, target.get("dialect", "")),
            len(result["models"]),
        )
        return result
    logger.info(
        "[ModelList] %s 拉取失败: %s",
        _identify_provider_label(target["urls"][0], False, target.get("dialect", "")),
        result.get("error_code", "unknown"),
    )
    return result
