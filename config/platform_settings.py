"""Platform-neutral input and bounded headless dialogue limits."""
DIALOGUE_TIMEOUT_SECONDS = 90
DIALOGUE_MAX_OUTPUT_TOKENS = 2048
DIALOGUE_MAX_HISTORY_MESSAGES = 20
DIALOGUE_MAX_CONTEXT_CHARS = 32000
DIALOGUE_MAX_TEXT_CHARS = 8000
DIALOGUE_MAX_PENDING = 128

DIALOGUE_MAX_CONCURRENT = 4

# Fallback only when the model window is unknown, not a cap on configured models.
# Reserve completion + framing from the single shared input allowance.
DIALOGUE_CONTEXT_WINDOW_TOKENS = 8192
DIALOGUE_INPUT_MARGIN_TOKENS = 256

DIALOGUE_RECENT_HISTORY_MESSAGES = 6

# Best-effort persona retention before sacrificing reserved recent history.
DIALOGUE_MIN_PERSONA_CHARS = 512
