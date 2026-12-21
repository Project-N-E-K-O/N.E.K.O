"""A small OpenAI-compatible client for the roles nekobox drives itself.

The simulated user and the judge call a model through this module. It is
deliberately not ``utils.llm_client``: the orchestrator process must not
import product modules (they build loggers and a ConfigManager on import),
and what is under test is the stack in the child process, not this client.

Two kinds of request, both one request with no streaming:

- :func:`chat_completion`, the Chat Completions endpoint: the judge, and
  anything that wants one reply text.
- :func:`responses_call`, the Responses endpoint, with function tools: the
  simulated user. The model she runs on takes no function tools on Chat
  Completions while it thinks, and its thinking cannot be switched off. Her
  thinking comes back sealed (``reasoning.encrypted_content``) and goes back
  into her context as it came; nothing is stored on the provider's side.

Every call, successful or not, is handed to the ``on_call`` callback as a
:class:`LlmCallRecord` so a run can count calls and tokens per role.
Timeouts and retry waits are in real time.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

import httpx2 as httpx

from tests.nekobox.model_config import ModelGroupConfig

#: HTTP statuses worth another attempt: rate limit and transient server errors.
RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})
DEFAULT_MAX_ATTEMPTS = 4
#: Request fields a caller's ``extra_body`` may not add.
FORBIDDEN_EXTRA_BODY_KEYS = frozenset({"temperature"})
#: Fields of a Responses request the caller does not set through ``extra_body``: they are what makes the
#: request one of this module's (her context, her tools, nothing kept on the provider's side).
RESPONSES_FIXED_KEYS = frozenset({"model", "input", "tools", "tool_choice", "store", "include", "max_output_tokens"})
_BACKOFF_SECONDS = (2.0, 6.0, 15.0)


class LlmError(RuntimeError):
    """A model call that produced no usable reply after every attempt."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class LlmCallRecord:
    """What one model call cost, in the shape the run recorder stores."""

    role: str
    model: str
    ok: bool
    attempts: int
    duration_ms: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    #: Input read back from the provider's prompt cache.
    cached_tokens: int = 0
    #: Input written into the provider's prompt cache by this call (billed above the plain input price).
    cache_write_tokens: int = 0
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


@dataclass
class ResponsesReply:
    """What a Responses call gave back: its output items, as they came."""

    output: list[dict[str, Any]]
    record: LlmCallRecord
    raw: dict[str, Any]

    def function_calls(self) -> list[dict[str, Any]]:
        return [item for item in self.output if item.get("type") == "function_call"]


#: US dollars per million tokens, by model, for the roles nekobox pays for itself. From the provider's
#: published list; a model that is not here is costed with ``DEFAULT_PRICE_MODEL``'s row and marked as assumed.
#: ``cache_write`` is what input written into the prompt cache (30-minute kind) costs in all, not on top of
#: ``input``; input neither read from nor written to the cache costs ``input``.
USD_PER_MTOK: dict[str, dict[str, float]] = {
    "gpt-6.2-sol": {"input": 2.0, "cached": 0.10, "cache_write": 2.50, "output": 10.0},
}
DEFAULT_PRICE_MODEL = "gpt-6.2-sol"


def usage_usd(
    model: str, *, prompt_tokens: int, cached_tokens: int = 0, completion_tokens: int = 0, cache_write_tokens: int = 0,
) -> float:
    """What a call cost by the price list. Reasoning tokens are part of ``completion_tokens`` already.

    A record from before cache writes were counted has none, and its whole
    uncached input is costed at the plain input price, as it was then.
    """
    price = USD_PER_MTOK.get(model) or USD_PER_MTOK[DEFAULT_PRICE_MODEL]
    cached = max(0, int(cached_tokens))
    written = max(0, min(int(cache_write_tokens), int(prompt_tokens) - cached))
    plain = max(0, int(prompt_tokens) - cached - written)
    return (
        plain * price["input"] + cached * price["cached"] + written * price.get("cache_write", price["input"])
        + int(completion_tokens) * price["output"]
    ) / 1e6


def price_is_known(model: str) -> bool:
    return model in USD_PER_MTOK


def _usage_numbers(usage: Any) -> dict[str, int]:
    """Pull the token counts out of a ``usage`` object of either endpoint's shape."""
    if not isinstance(usage, dict):
        return {}

    def number(value: Any) -> int:
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

    def details(*names: str) -> dict[str, Any]:
        for name in names:
            if isinstance(usage.get(name), dict):
                return usage[name]
        return {}

    # Chat Completions says prompt/completion, Responses says input/output.
    prompt_details = details("prompt_tokens_details", "input_tokens_details")
    completion_details = details("completion_tokens_details", "output_tokens_details")
    prompt = usage.get("prompt_tokens") if "prompt_tokens" in usage else usage.get("input_tokens")
    completion = usage.get("completion_tokens") if "completion_tokens" in usage else usage.get("output_tokens")
    return {
        "prompt_tokens": number(prompt),
        "completion_tokens": number(completion),
        "total_tokens": number(usage.get("total_tokens")),
        "cached_tokens": number(prompt_details.get("cached_tokens")),
        "cache_write_tokens": number(prompt_details.get("cache_write_tokens")),
        "reasoning_tokens": number(completion_details.get("reasoning_tokens")),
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


def _checked_extra_body(extra_body: dict[str, Any] | None, *, also_refused: frozenset[str] = frozenset()) -> dict[str, Any]:
    if not extra_body:
        return {}
    refused = sorted(key for key in extra_body if key in FORBIDDEN_EXTRA_BODY_KEYS)
    if refused:
        raise ValueError(f"extra_body must not set {refused}: nekobox never sends a temperature")
    fixed = sorted(key for key in extra_body if key in also_refused)
    if fixed:
        raise ValueError(f"extra_body must not set {fixed}: they are set by the request itself")
    return dict(extra_body)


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
    body.update(_checked_extra_body(extra_body))
    return body


def build_responses_body(
    cfg: ModelGroupConfig,
    input_items: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]],
    tool_choice: str = "required",
    extra_body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The JSON body of one Responses request with function tools. No temperature is ever set.

    ``store`` is off: nothing of her context is kept on the provider's side,
    so her thinking has to come back with the output to be sent again later,
    which is what ``include`` asks for. Whatever ``extra_body`` adds comes
    after the fixed fields and cannot replace them.
    """
    body: dict[str, Any] = {
        "model": cfg.model,
        "input": input_items,
        "tools": tools,
        "tool_choice": tool_choice,
        "store": False,
        "include": ["reasoning.encrypted_content"],
    }
    if cfg.max_tokens is not None:
        body["max_output_tokens"] = cfg.max_tokens
    body.update(_checked_extra_body(extra_body, also_refused=RESPONSES_FIXED_KEYS))
    return body


async def _post(
    cfg: ModelGroupConfig,
    path: str,
    body: dict[str, Any],
    *,
    role: str,
    accept: Callable[[dict[str, Any]], tuple[Any, str]],
    on_call: Callable[[LlmCallRecord], None] | None,
    max_attempts: int,
    client: httpx.AsyncClient | None,
    sleep: Callable[[float], Any],
) -> tuple[Any, LlmCallRecord, dict[str, Any]]:
    """Send ``body`` until ``accept`` takes an answer; the attempts and their tokens make one record.

    ``accept`` gets the parsed answer of a 200 and returns (result, "") when it
    is usable, or (None, why) when it is not; a 200 that is not usable is
    tried again like a transient error. Raises :class:`LlmError` when no
    attempt was accepted; the failed call is still reported through ``on_call``.
    """
    if not cfg.is_configured():
        raise LlmError(f"model config for role {role!r} has no base_url or model")
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    url = f"{cfg.base_url}{path}"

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
                        result, why = accept(payload)
                        if not why:
                            accepted = _usage_numbers(payload.get("usage"))
                            record = LlmCallRecord(
                                role=role,
                                model=cfg.model,
                                ok=True,
                                attempts=attempts,
                                duration_ms=int((time.perf_counter() - started) * 1000),
                                status=status,
                                **usage,
                                # The tokens above add up every attempt (each was billed); what the accepted
                                # one alone sent and read back is what the next request is measured against.
                                extra={
                                    "accepted_prompt_tokens": accepted.get("prompt_tokens", 0),
                                    "accepted_cached_tokens": accepted.get("cached_tokens", 0),
                                },
                            )
                            if on_call is not None:
                                on_call(record)
                            return result, record, payload
                        error = why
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
    raise LlmError(error or "model call failed", status=status)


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

    def accept(payload: dict[str, Any]) -> tuple[str | None, str]:
        text = _reply_text(payload)
        if text.strip():
            return text, ""
        # A 200 without text (the output budget went on reasoning,
        # a filtered reply): not a reply, and worth another attempt.
        return None, "reply has no text" + _finish_reason(payload)

    text, record, payload = await _post(
        cfg, "/chat/completions", body, role=role, accept=accept, on_call=on_call, max_attempts=max_attempts,
        client=client, sleep=sleep,
    )
    return LlmReply(text=text, record=record, raw=payload)


async def responses_call(
    cfg: ModelGroupConfig,
    input_items: list[dict[str, Any]],
    *,
    role: str,
    tools: list[dict[str, Any]],
    tool_choice: str = "required",
    extra_body: dict[str, Any] | None = None,
    on_call: Callable[[LlmCallRecord], None] | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    client: httpx.AsyncClient | None = None,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> ResponsesReply:
    """Send one Responses request with function tools; return its output items with the cost record.

    An answer whose status is not ``completed`` (cut off by the output
    limit, refused), or that has no output item at all, is not a reply and is
    asked for again. Raises :class:`LlmError` when no attempt produced one;
    the failed call is still reported through ``on_call``.
    """
    if not cfg.is_configured():
        raise LlmError(f"model config for role {role!r} has no base_url or model")
    body = build_responses_body(cfg, input_items, tools=tools, tool_choice=tool_choice, extra_body=extra_body)

    def accept(payload: dict[str, Any]) -> tuple[list[dict[str, Any]] | None, str]:
        output = payload.get("output")
        state = payload.get("status")
        if isinstance(state, str) and state != "completed":
            reason = (payload.get("incomplete_details") or {}).get("reason") if isinstance(payload.get("incomplete_details"), dict) else None
            return None, f"response is {state}" + (f" ({reason})" if reason else "")
        if not isinstance(output, list) or not any(isinstance(item, dict) for item in output):
            return None, "response has no output items"
        return [item for item in output if isinstance(item, dict)], ""

    output, record, payload = await _post(
        cfg, "/responses", body, role=role, accept=accept, on_call=on_call, max_attempts=max_attempts,
        client=client, sleep=sleep,
    )
    return ResponsesReply(output=output, record=record, raw=payload)


__all__ = [
    "DEFAULT_PRICE_MODEL",
    "FORBIDDEN_EXTRA_BODY_KEYS",
    "LlmCallRecord",
    "LlmError",
    "LlmReply",
    "RESPONSES_FIXED_KEYS",
    "ResponsesReply",
    "USD_PER_MTOK",
    "build_request_body",
    "build_responses_body",
    "chat_completion",
    "price_is_known",
    "responses_call",
    "usage_usd",
]
