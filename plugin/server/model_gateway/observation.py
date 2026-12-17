"""One upstream attempt's usage snapshot, independent of response presentation."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field


_TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")
_DETAIL_FIELDS = {
    "prompt_tokens_details": ("cached_tokens", "audio_tokens"),
    "completion_tokens_details": (
        "accepted_prediction_tokens", "audio_tokens", "reasoning_tokens", "rejected_prediction_tokens",
    ),
}


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


def normalize_usage(value: object, *, protocol: str = "openai_chat") -> dict | None:
    """Keep only recognized numeric counters; never store arbitrary provider data."""
    if not isinstance(value, dict):
        return None
    if protocol == "anthropic_messages":
        if not all(_count(value.get(key)) for key in ("input_tokens", "output_tokens")):
            return None
        if not all(_count(value.get(key, 0)) for key in ("cache_read_input_tokens", "cache_creation_input_tokens")):
            return None
        cached = value.get("cache_read_input_tokens", 0)
        prompt = value["input_tokens"] + cached + value.get("cache_creation_input_tokens", 0)
        return {
            "prompt_tokens": prompt,
            "completion_tokens": value["output_tokens"],
            "total_tokens": prompt + value["output_tokens"],
            "prompt_tokens_details": {"cached_tokens": cached},
        }
    if not all(_count(value.get(key)) for key in _TOKEN_FIELDS):
        return None
    result = {key: value[key] for key in _TOKEN_FIELDS}
    for field, keys in _DETAIL_FIELDS.items():
        details = value.get(field)
        if details is None:
            continue
        if not isinstance(details, dict):
            return None
        normalized = {}
        for key in keys:
            count = details.get(key)
            if count is not None:
                if not _count(count):
                    return None
                normalized[key] = count
        if normalized:
            result[field] = normalized
    # Preserve top-level cache hit counters (e.g. StepFun ``cached_tokens`` or
    # DeepSeek ``prompt_cache_hit_tokens``) under the standard OpenAI details key
    # when ``prompt_tokens_details.cached_tokens`` was not supplied.
    prompt_details = result.get("prompt_tokens_details")
    if not (isinstance(prompt_details, dict) and "cached_tokens" in prompt_details):
        for top_key in ("cached_tokens", "prompt_cache_hit_tokens"):
            top_val = value.get(top_key)
            if _count(top_val):
                result.setdefault("prompt_tokens_details", {})["cached_tokens"] = top_val
                break
    return result


@dataclass
class AttemptObservation:
    """Mutable attempt result owned by the execution policy, never a token ledger.

    Streaming counters are cumulative snapshots, not deltas. A failed/cancelled
    stream retains its last valid snapshot as partial rather than inventing zero.
    """

    upstream_started: bool = False
    usage: dict | None = None
    usage_status: str = "unknown"
    on_retry: Callable[[str], None] | None = field(default=None, repr=False)

    def restart(self, error_code: str) -> None:
        """Finalize the rejected send before resetting counters for its retry."""
        if self.on_retry is not None:
            self.on_retry(error_code)
        self.upstream_started = False
        self.usage = None
        self.usage_status = "unknown"

    def observe(self, value: object, *, protocol: str = "openai_chat", reported: bool = False) -> None:
        usage = normalize_usage(value, protocol=protocol)
        if usage is not None:
            self.usage = usage
            self.usage_status = "reported" if reported else "partial"
