"""Pure provider tools-refusal classification shared by dialogue entrances."""

# Phrasing in rejected-tools errors indicating only this request's combination is unsupported.
_TOOLS_REFUSAL_REQUEST_QUALIFIERS = (
    "with image",
    "with vision",
    "with audio",
    "in combination with",
    "together with",
    "when using",
    "for this request",
)


def classify_tools_refusal(exc: BaseException) -> str | None:
    """How an endpoint refused the ``tools`` parameter, if it did.

    ``"model"``: the model has no tool support at all (Ollama vision models:
    400 "... does not support tools"), so every later request would fail
    the same way. ``"request"``: tools were refused for something specific
    to this request (e.g. "tool use is not supported with images"); plain
    text turns may still use them. ``None``: not a tools refusal.
    """
    msg = str(exc or "").lower()
    model_wide = "does not support tools" in msg or "does not support function" in msg
    loose = ("tools" in msg and "not support" in msg) or (
        "tool use" in msg and ("unsupported" in msg or "not supported" in msg)
    )
    if not (model_wide or loose):
        return None
    # Check request conditions first: with images / in combination with … limits rejection to that
    # combination, even with does not support tools or this model. Text-only turns
    # still support tools, so never persist session-wide rejection.
    if any(qualifier in msg for qualifier in _TOOLS_REFUSAL_REQUEST_QUALIFIERS):
        return "request"
    # Explicit model-focused wording (... not supported by / for this model) is also
    # model-wide, avoiding rejection/resending on every subsequent turn.
    if model_wide or "this model" in msg:
        return "model"
    return "request"
