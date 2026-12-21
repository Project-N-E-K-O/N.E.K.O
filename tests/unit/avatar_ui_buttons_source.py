import re
from pathlib import Path

from tests.static_app_parts import load_domain_sources_manifest, read_path_or_parts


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
    manifest = load_domain_sources_manifest()
    entry = manifest["directories"]["static/avatar/avatar-ui-buttons"]
    companions = entry["companions"].get(part_name, ())
    parts = [(PROJECT_ROOT / path).read_text(encoding="utf-8") for path in companions]
    parts.append(read_path_or_parts(AVATAR_UI_BUTTONS_DIR / part_name))
    return "\n".join(parts)


def avatar_function_source(source: str, *names: str) -> str:
    """Read top-level functions without coupling checks to adjacent module order."""
    blocks = []
    for name in names:
        pattern = rf"^(?:export )?(?:async )?function {re.escape(name)}\(.*?^\}}"
        match = re.search(pattern, source, flags=re.MULTILINE | re.DOTALL)
        assert match, f"Missing avatar function {name}"
        blocks.append(match.group())
    return "\n".join(blocks)


def read_avatar_ui_buttons_source() -> str:
    parts = [path.read_text(encoding="utf-8") for path in _AVATAR_UI_BUTTON_SHARED_SOURCES]
    parts.extend(read_avatar_ui_button_part(name) for name in AVATAR_UI_BUTTON_PART_NAMES)
    return "\n".join(parts)
