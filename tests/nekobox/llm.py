"""A small OpenAI-compatible chat client for the roles nekobox drives itself.

The simulated user and the judge call a model through this module. It is
deliberately not ``utils.llm_client``: the orchestrator process must not
import product modules (they build loggers and a ConfigManager on import),
and what is under test is the stack in the child process, not this client.

One request, no streaming. Every call, successful or not, is handed to the
``on_call`` callback as a :class:`LlmCallRecord` so a run can count calls and
tokens per role. Timeouts and retry waits are in real time.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

import httpx

from tests.nekobox.model_config import ModelGroupConfig

#: HTTP statuses worth another attempt: rate limit and transient server errors.
RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
DEFAULT_MAX_ATTEMPTS = 4
#: Request fields a caller's ``extra_body`` may not add.
FORBIDDEN_EXTRA_BODY_KEYS = frozenset({"temperature"})
_BACKOFF_SECONDS = (2.0, 6.0, 15.0)


class LlmError(RuntimeError):
    """A chat call that produced no usable reply after every attempt."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class LlmCallRecord:
    """What one chat call cost, in the shape the run recorder stores."""

    role: str
    model: str
    ok: bool
    attempts: int
    duration_ms: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    status: int | None = None
    error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LlmReply:
    text: str
    record: LlmCallRecord
    raw: dict[str, Any]


#: US dollars per million tokens, by model, for the roles nekobox pays for itself. From the provider's
#: published list; a model that is not here is costed with ``DEFAULT_PRICE_MODEL``'s row and marked as assumed.
USD_PER_MTOK: dict[str, dict[str, float]] = {
    "gpt-6.2-sol": {"input": 2.0, "cached": 0.10, "output": 10.0},
}
DEFAULT_PRICE_MODEL = "gpt-6.2-sol"


def usage_usd(model: str, *, prompt_tokens: int, cached_tokens: int = 0, completion_tokens: int = 0) -> float:
    """What a call cost by the price list. Reasoning tokens are part of ``completion_tokens`` already."""
    price = USD_PER_MTOK.get(model) or USD_PER_MTOK[DEFAULT_PRICE_MODEL]
    plain = max(0, int(prompt_tokens) - int(cached_tokens))
    return (plain * price["input"] + int(cached_tokens) * price["cached"] + int(completion_tokens) * price["output"]) / 1e6


def price_is_known(model: str) -> bool:
    return model in USD_PER_MTOK


def _usage_numbers(usage: Any) -> dict[str, int]:
    """Pull the token counts out of a ``usage`` object of any provider's shape."""
    if not isinstance(usage, dict):
        return {}

    def number(value: Any) -> int:
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

    prompt_details = usage.get("prompt_tokens_details")
    completion_details = usage.get("completion_tokens_details")
    return {
        "prompt_tokens": number(usage.get("prompt_tokens")),
        "completion_tokens": number(usage.get("completion_tokens")),
        "total_tokens": number(usage.get("total_tokens")),
        "cached_tokens": number(prompt_details.get("cached_tokens")) if isinstance(prompt_details, dict) else 0,
        "reasoning_tokens": (
            number(completion_details.get("reasoning_tokens")) if isinstance(completion_details, dict) else 0
        ),
    }


def _reply_text(payload: dict[str, Any]) -> str:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        # Some providers return a list of typed parts.
        parts = [part.get("text", "") for part in content if isinstance(part, dict) and part.get("type") == "text"]
        return "".join(parts)
    return ""


def _finish_reason(payload: dict[str, Any]) -> str:
    choices = payload.get("choices")
    reason = choices[0].get("finish_reason") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
    return f" (finish_reason={reason})" if isinstance(reason, str) and reason else ""


def build_request_body(
    cfg: ModelGroupConfig,
    messages: list[dict[str, Any]],
    *,
    response_format: dict[str, Any] | None = None,
    extra_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The JSON body of one chat-completions request. No temperature is ever set."""
    body: dict[str, Any] = {"model": cfg.model, "messages": messages}
    if cfg.max_tokens is not None:
        # Current OpenAI models reject ``max_tokens``; the newer name is accepted
        # by them and by the compatible servers nekobox has been pointed at.
        body["max_completion_tokens"] = cfg.max_tokens
    if response_format is not None:
        body["response_format"] = response_format
    if extra_body:
        refused = sorted(key for key in extra_body if key in FORBIDDEN_EXTRA_BODY_KEYS)
        if refused:
            raise ValueError(f"extra_body must not set {refused}: nekobox never sends a temperature")
        body.update(extra_body)
    return body


async def chat_completion(
    cfg: ModelGroupConfig,
    messages: list[dict[str, Any]],
    *,
    role: str,
    response_format: dict[str, Any] | None = None,
    extra_body: dict[str, Any] | None = None,
    on_call: Callable[[LlmCallRecord], None] | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    client: httpx.AsyncClient | None = None,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> LlmReply:
    """Send one chat request and return the reply text with its cost record.

    Raises :class:`LlmError` when no attempt produced a reply; the failed call
    is still reported through ``on_call``.
    """
    if not cfg.is_configured():
        raise LlmError(f"model config for role {role!r} has no base_url or model")
    body = build_request_body(cfg, messages, response_format=response_format, extra_body=extra_body)
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    url = f"{cfg.base_url}/chat/completions"

    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=cfg.timeout)
    started = time.perf_counter()
    attempts = 0
    status: int | None = None
    error: str | None = None
    usage: dict[str, int] = {}
    try:
        while attempts < max_attempts:
            attempts += 1
            try:
                response = await client.post(url, json=body, headers=headers)
            except httpx.HTTPError as exc:
                status, error = None, f"{type(exc).__name__}: {exc}"
            else:
                status = response.status_code
                if status == 200:
                    try:
                        payload = response.json()
                    except ValueError:
                        payload = None
                    if isinstance(payload, dict):
                        # Tokens are billed whether or not the reply is usable.
                        for name, value in _usage_numbers(payload.get("usage")).items():
                            usage[name] = usage.get(name, 0) + value
                        text = _reply_text(payload)
                        if text.strip():
                            record = LlmCallRecord(
                                role=role,
                                model=cfg.model,
                                ok=True,
                                attempts=attempts,
                                duration_ms=int((time.perf_counter() - started) * 1000),
                                status=status,
                                **usage,
                            )
                            if on_call is not None:
                                on_call(record)
                            return LlmReply(text=text, record=record, raw=payload)
                        # A 200 without text (the output budget went on reasoning,
                        # a filtered reply): not a reply, and worth another attempt.
                        error = "reply has no text" + _finish_reason(payload)
                    else:
                        error = "response body is not a JSON object"
                else:
                    # The body of an error response never carries the key, but
                    # keep it short: it ends up in a record file.
                    error = f"HTTP {status}: {response.text[:300]}"
                    if status not in RETRYABLE_STATUS:
                        break
            if attempts < max_attempts:
                await sleep(_BACKOFF_SECONDS[min(attempts - 1, len(_BACKOFF_SECONDS) - 1)])
    finally:
        if owns_client:
            await client.aclose()

    record = LlmCallRecord(
        role=role,
        model=cfg.model,
        ok=False,
        attempts=attempts,
        duration_ms=int((time.perf_counter() - started) * 1000),
        status=status,
        error=error,
        **usage,
    )
    if on_call is not None:
        on_call(record)
    raise LlmError(error or "chat call failed", status=status)


__all__ = [
    "DEFAULT_PRICE_MODEL",
    "FORBIDDEN_EXTRA_BODY_KEYS",
    "LlmCallRecord",
    "LlmError",
    "LlmReply",
    "USD_PER_MTOK",
    "build_request_body",
    "chat_completion",
    "price_is_known",
    "usage_usd",
]
