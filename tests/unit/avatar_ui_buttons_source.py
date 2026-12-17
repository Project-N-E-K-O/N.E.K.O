from pathlib import Path

from tests.static_app_parts import read_path_or_parts


PROJECT_ROOT = Path(__file__).resolve().parents[2]
AVATAR_UI_BUTTONS_DIR = PROJECT_ROOT / "static" / "avatar" / "avatar-ui-buttons"
_AVATAR_UI_BUTTON_SHARED_SOURCES = (
    PROJECT_ROOT / "frontend" / "app-shell" / "src" / "avatar" / "floating-controls" / "constants.ts",
    PROJECT_ROOT / "frontend" / "app-shell" / "src" / "avatar" / "floating-controls" / "state.ts",
)
AVATAR_UI_BUTTON_PART_NAMES = (
    "cat-resource-registry.js",
    "core.js",
    "idle-assets-and-question.js",
    "idle-playground.js",
    "idle-actions-and-audio.js",
    "idle-drag-and-subactions.js",
    "idle-journey-and-presentation.js",
    "idle-cat-mind-observations.js",
    "methods-setup.js",
    "methods-buttons.js",
    "methods-return.js",
    "methods-state-and-cleanup.js",
)


def read_avatar_ui_button_part(part_name: str) -> str:
    return read_path_or_parts(AVATAR_UI_BUTTONS_DIR / part_name)


def read_avatar_ui_buttons_source() -> str:
    parts = [path.read_text(encoding="utf-8") for path in _AVATAR_UI_BUTTON_SHARED_SOURCES]
    parts.extend(read_avatar_ui_button_part(name) for name in AVATAR_UI_BUTTON_PART_NAMES)
    return "\n".join(parts)
