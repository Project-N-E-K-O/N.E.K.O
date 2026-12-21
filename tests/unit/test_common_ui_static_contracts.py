from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
COMMON_UI_PATH = PROJECT_ROOT / "static" / "common_ui.js"
INDEX_CSS_PATH = PROJECT_ROOT / "static" / "css" / "index.css"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_common_ui_drops_legacy_chat_container_and_preserves_hotkeys_and_react_css_size():
    script = _read(COMMON_UI_PATH)
    css = _read(INDEX_CSS_PATH)

    for legacy_token in (
        "chat-container",
        "chat-content-wrapper",
        "toggle-chat-btn",
        "CHAT_MINIMIZED_SIZE_PX",
        "getElementById('sidebar')",
        'getElementById("sidebar")',
        "ChatDialogSnap",
    ):
        assert legacy_token not in script

    assert "window.toggleVoiceSession = function" in script
    assert "window.toggleScreenShare = function" in script
    assert "window.triggerScreenshot = function" in script
    assert "isNekoGoodbyeModeActive" in script

    assert "#chat-container.minimized {" not in css
    minimized_block = css.split("body.subtitle-web-host #react-chat-window-shell.is-minimized:where(:not(.neko-e-collapsed)) {", 1)[1].split("}", 1)[0]
    assert "width: 51px !important;" in minimized_block
    assert "height: 51px !important;" in minimized_block
