"""Platform-neutral input and bounded headless dialogue limits."""
DIALOGUE_TIMEOUT_SECONDS = 90
DIALOGUE_MAX_OUTPUT_TOKENS = 2048
DIALOGUE_MAX_HISTORY_MESSAGES = 20
DIALOGUE_MAX_CONTEXT_CHARS = 32000
DIALOGUE_MAX_TEXT_CHARS = 8000
DIALOGUE_MAX_PENDING = 128

DIALOGUE_MAX_CONCURRENT = 4

# Total request ceiling, not an independent allowance per context component.
# Model config may supply a smaller context_window; reserve completion + framing.
DIALOGUE_CONTEXT_WINDOW_TOKENS = 8192
DIALOGUE_INPUT_MARGIN_TOKENS = 256
