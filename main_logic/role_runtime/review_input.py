"""Read-only expression bridge. A later turn may consult a still-current judgment."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager, suppress
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from . import settings
from .deliberation import DELIBERATION_INPUT_MAX_TOKENS, MessageReasoner, PreparedReasoner, message_token_bound


def _phrase(text) -> str:
    return text.strip().casefold().rstrip("？?。.!！") if type(text) is str and len(text) <= 512 else ""


def follow_up(text: str) -> bool:
    return _phrase(text) == "/neko advice"


def _same_fact(original: str, projected: object) -> bool:
    if type(projected) not in (float, int):
        return projected == original
    try:
        return Decimal(str(projected)) == Decimal(original)
    except InvalidOperation:
        return False


_ADVICE_FIELDS = ("suggestion", "conditions", "uncertainty", "ask_user")
_MAX_CHARS = 480
_MAX_BYTES = 1536


def advice_text(advice: dict | None) -> str | None:
    """Display the complete qualified suggestion, or nothing. Never trim off its conditions."""
    if not advice:
        return None
    parts = [advice.get(key, "") for key in _ADVICE_FIELDS]
    if not all(isinstance(part, str) for part in parts) or not all(part.strip() for part in parts[:2]):
        return None
    text = "\n".join(part for part in parts if part.strip())
    return text if len(text) <= _MAX_CHARS and len(text.encode()) <= _MAX_BYTES else None


def render(issue, advice, project=None, *, allow_drift=None, available=_MAX_BYTES):
    facts = {key: value for key, _, value in issue.facts}
    if advice:
        advice = {k: advice[k] for k in _ADVICE_FIELDS}
    if project:
        facts = project(issue, facts)
        if not facts:
            return None
        # A projection may refresh the input dict in place. Keep live facts, but
        # don't pair them with a suggestion made against different evidence.
        if advice and any(
            key in facts and not _same_fact(value, facts[key])
            and not (allow_drift and allow_drift(key, value, facts[key], advice))
            for key, _, value in issue.facts
        ):
            advice = None
    payload = {"role_observation": facts, "authority": "advice only; no actions, no promises"}
    limit = min(_MAX_BYTES, available)
    if advice:
        payload["advice"] = advice
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(text) <= _MAX_CHARS and len(text.encode()) <= limit:
            return text
        # Keep the exact facts from this read. A countdown can change on re-read.
        del payload["advice"]
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return text if len(text) <= _MAX_CHARS and len(text.encode()) <= limit else None


def configured_reasoner(owner):
    try:
        callback = settings.configured_reasoner()
    except Exception:
        return None
    if isinstance(callback, MessageReasoner):
        return callback if callable(callback.invoke) else None
    if callback is not None or settings.has_reasoner_factory():
        return callback if callable(callback) else None
    if os.environ.get("NEKO_DELIBERATION_MODEL"):
        return _dedicated_reasoner(owner)
    return _session_reasoner(owner)


def _record_receipt(pool, role_id, response):
    """Use the first complete snapshot. The client already owns the daily ledger."""
    from utils.token_tracker.receipts import reported_token_counts

    for field in ("response_metadata", "usage_metadata"):
        usage = getattr(response, field, None)
        if field == "response_metadata" and isinstance(usage, dict):
            usage = usage.get("token_usage")
        if not isinstance(usage, dict):
            continue
        counts = reported_token_counts(usage)
        if counts is not None:
            inputs, outputs, cached, written = counts
            pool.record_usage(role_id, "deliberation", input_tokens=inputs, output_tokens=outputs,
                              cached_tokens=cached, cache_write_tokens=written)
            return


async def _invoke_model(llm, instruction, data, pool, role_id):
    if message_token_bound(instruction, data) > DELIBERATION_INPUT_MAX_TOKENS:
        raise ValueError("Judgment input exceeds token budget")
    from utils.llm_client import HumanMessage, SystemMessage
    from utils.token_tracker.call_context import llm_call_context

    with llm_call_context("role_deliberation"):
        response = await llm.ainvoke([SystemMessage(content=instruction), HumanMessage(content=data)])
    # Still inside the original admission. Accounting cannot veto a valid answer.
    with suppress(Exception):
        _record_receipt(pool, role_id, response)
    if getattr(response, "tool_calls", None):
        raise RuntimeError("Unavailable judgment")
    return response


def _dedicated_config():
    """The old dedicated options never borrow a chat instance, endpoint or key."""
    if not settings.deliberation_enabled() or os.environ.get("NEKO_OFFLINE_REVIEW") == "1":
        return None
    model = os.environ.get("NEKO_DELIBERATION_MODEL", "").strip()
    if not model or os.environ.get("NEKO_DELIBERATION_SESSION_MODEL", "").strip():
        return None
    provider = os.environ.get("NEKO_DELIBERATION_PROVIDER", "").strip().lower() or None
    url = os.environ.get("NEKO_DELIBERATION_BASE_URL", "").strip() or None
    key = os.environ.get("NEKO_DELIBERATION_API_KEY", "").strip() or None
    if provider == "chatgpt":
        if os.environ.get("NEKO_DELIBERATION_HARD_LIMIT") == "1":
            return None
    elif not url or not key:
        return None
    protocol = os.environ.get("NEKO_DELIBERATION_PROTOCOL", "").strip() or None
    config = dict(model=model, base_url=url, api_key=key, provider_type=provider, api_protocol=protocol)
    if provider == "anthropic" and protocol is None:
        # Existing Messages configurations only normalized the official base URL.
        try:
            if urlsplit(url).hostname == "api.anthropic.com":
                config["normalize_sdk_base_url"] = True
        except ValueError:
            return None
    return config


def _dedicated_reasoner(owner):
    from .resources import inference_budget

    config = _dedicated_config()
    if config is None:
        return None
    role_id = owner.kernel.role_id

    @asynccontextmanager
    async def open_client():
        from utils.llm_client import create_chat_llm_async

        if _dedicated_config() != config:
            raise RuntimeError("Judgment configuration changed")
        # The SDK factory starts a worker. Retain its setup permit until it really
        # finishes, even when the proposal or its role is cancelled in the meantime.
        setup = asyncio.create_task(create_chat_llm_async(
            **config, max_completion_tokens=512, timeout=10.0, max_retries=0,
            use_shared_http_pool=False, enable_cache_control=False,
            explicit_cache=False, cache_conversation=False,
        ), name="role-deliberation-setup")
        cancelled = False
        while not setup.done():
            try:
                await asyncio.shield(setup)
            except asyncio.CancelledError:
                cancelled = True
        client = setup.result()
        try:
            if cancelled:
                raise asyncio.CancelledError
            if _dedicated_config() != config:
                raise RuntimeError("Judgment configuration changed")

            async def review(instruction, data):
                response = await _invoke_model(client, instruction, data, inference_budget, role_id)
                if (_dedicated_config() != config
                        or getattr(response, "response_metadata", {}).get("finish_reason") not in (None, "stop")):
                    raise RuntimeError("Unavailable judgment")
                return response.content

            yield MessageReasoner(review)
        finally:
            # A transport cleanup error must not discard an already returned
            # response or hide the dispatch error. Cancellation still propagates.
            with suppress(Exception):
                await client.aclose()

    return PreparedReasoner(open_client)


def _session_reasoner(owner):
    """Default role factory, available only with a separately selected text model."""
    model = os.environ.get("NEKO_DELIBERATION_SESSION_MODEL", "").strip()
    if not model or os.environ.get("NEKO_DELIBERATION_MODEL") or os.environ.get("NEKO_OFFLINE_REVIEW") == "1":
        return None

    from .resources import inference_budget

    role_id = owner.kernel.role_id

    async def review(instruction, data):
        # No chat history, tools or shared response stream. The caller owns
        # this invocation's lifetime. A model change never reroutes a request.
        session = getattr(owner.manager, "session", None)
        if (not settings.deliberation_enabled() or os.environ.get("NEKO_OFFLINE_REVIEW") == "1"
                or os.environ.get("NEKO_DELIBERATION_SESSION_MODEL", "").strip() != model
                or os.environ.get("NEKO_DELIBERATION_MODEL") or getattr(session, "model", None) != model):
            raise RuntimeError("No selected judgment instance")
        llm = session.llm
        response = await _invoke_model(llm, instruction, data, inference_budget, role_id)
        if (session is not getattr(owner.manager, "session", None) or llm is not getattr(session, "llm", None)
                or getattr(session, "model", None) != model):
            raise RuntimeError("Unavailable judgment")
        return response.content

    return MessageReasoner(review)
