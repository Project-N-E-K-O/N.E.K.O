"""Read numeric usage from responses without writing a second TokenTracker record."""

from .hooks import _CACHED_TOKEN_FIELDS, _CACHE_WRITE_TOKEN_FIELDS, _NESTED_DETAIL_FIELDS


def _count(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _component(usage: dict, fields: tuple[str, ...]) -> int | None:
    # Keep the tracker's alias order while distinguishing missing data from zero.
    zero = None
    for key in (*_NESTED_DETAIL_FIELDS, "input_tokens_details", None):
        source = usage if key is None else usage.get(key)
        if isinstance(source, dict):
            for field in fields:
                value = _count(source.get(field))
                if value is not None:
                    if value:
                        return value
                    zero = 0
    return zero


def reported_token_counts(usage: dict) -> tuple[int, int, int | None, int | None] | None:
    """Return a complete input/output pair and optional cache read/write counts."""
    inputs = _count(usage.get("prompt_tokens"))
    if inputs is None:
        inputs = _count(usage.get("input_tokens"))
        if inputs is None:
            return None
        # Native Anthropic inputs exclude cache reads and writes. The shared
        # prompt_tokens alias already includes both, so never add them twice.
        for key in ("cache_read_input_tokens", "cache_creation_input_tokens"):
            if usage.get(key) is not None:
                value = _count(usage[key])
                if value is None:
                    return None
                inputs += value
    outputs = _count(usage.get("completion_tokens"))
    if outputs is None:
        outputs = _count(usage.get("output_tokens"))
    if outputs is None:
        return None
    return inputs, outputs, _component(usage, _CACHED_TOKEN_FIELDS), _component(usage, _CACHE_WRITE_TOKEN_FIELDS)
