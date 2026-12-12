"""Real-browser verification of desktop text-selection baseline and allowlists.

Verifies computed `user-select` values and real mouse drag selection in Chromium
across the shared UI layers (`neko-ui.css`, `neko-page.css`, `base.css`,
`frontend/plugin-manager/src/assets/base.css`) and key content surfaces (chat
bubbles and markdown headings, common dialogs, memory browser, storage paths,
toast/notice bodies, license text, and editable controls).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import Page

ROOT = Path(__file__).resolve().parents[2]
NEKO_UI_CSS = ROOT / "static" / "css" / "neko-ui.css"
NEKO_PAGE_CSS = ROOT / "static" / "css" / "neko-page.css"
BASE_CSS = ROOT / "static" / "css" / "base.css"
CHAT_STYLES_CSS = ROOT / "frontend" / "react-neko-chat" / "src" / "styles.css"
MEMORY_CSS = ROOT / "static" / "css" / "memory_browser.css"
MEMORY_HISTORY_CSS = ROOT / "static" / "css" / "memory_browser_history.css"
MEMORY_IMPRINT_CSS = ROOT / "static" / "css" / "memory_browser_imprint.css"
STORAGE_CSS = ROOT / "static" / "css" / "storage-location.css"
TOAST_CSS = ROOT / "static" / "css" / "toast_window.css"
EMOTE_CSS = ROOT / "static" / "css" / "emote_maker.css"
PLUGIN_MANAGER_BASE_CSS = ROOT / "frontend" / "plugin-manager" / "src" / "assets" / "base.css"


def _drag_select_text(page: Page, selector: str) -> str:
    """Drag across an element horizontally and return the resulting window selection."""
    page.evaluate("() => window.getSelection()?.removeAllRanges()")
    box = page.locator(selector).bounding_box()
    assert box is not None and box["width"] > 4 and box["height"] > 4, f"Missing box for {selector}"
    y = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + 2, y)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] - 2, y, steps=8)
    page.mouse.up()
    return str(page.evaluate("() => window.getSelection()?.toString() || ''")).strip()


def _computed_user_select(page: Page, selectors: dict[str, str]) -> dict[str, str]:
    """Read computed `userSelect` for a mapping of logical names to CSS selectors."""
    return page.evaluate(
        """(mapping) => {
            const out = {};
            for (const [key, sel] of Object.entries(mapping)) {
                const el = document.querySelector(sel);
                if (!el) throw new Error(`Selector not found: ${sel}`);
                out[key] = getComputedStyle(el).userSelect;
            }
            return out;
        }""",
        selectors,
    )


@pytest.mark.frontend
def test_neko_ui_blocks_chrome_titles_and_allows_controls_and_dialog_body(page: Page) -> None:
    page.set_content(
        """<!doctype html>
        <html>
          <body class="nk-standalone-page nk-dialogs">
            <header class="nk-page-header">
              <h1 id="page-title" class="nk-page-header__title">Standalone Page Title</h1>
            </header>
            <main class="nk" style="padding: 20px;">
              <h2 id="section-heading">Section Heading</h2>
              <div id="row-title" class="nk-row__title">Setting Row Title</div>
              <label id="field-label" class="nk-label">Field Label</label>
              <button id="primary-btn" type="button" class="nk-btn nk-btn--primary"><span>Save</span></button>
              <input id="text-input" type="text" value="Editable Input Value" />
              <textarea id="text-area">Editable Textarea Value</textarea>
              <div id="editable-div" contenteditable="true">Inline Editable Song Name</div>
              <pre id="code-pre">const value = 42;</pre>
              <code id="inline-code">neko-plugin-id</code>
              <span id="mono-span" class="nk-mono">C:\\Neko\\Data</span>
              <p id="selectable-copy" class="nk-selectable">Explicitly selectable copy</p>
              <div class="modal-overlay" style="position: static;">
                <div class="modal-dialog">
                  <div class="modal-header"><h3 id="modal-title" class="modal-title">Error Dialog</h3></div>
                  <div id="modal-body" class="modal-body">Copyable error details from backend</div>
                  <div id="modal-note" class="modal-note">Additional diagnostic note</div>
                </div>
              </div>
              <div class="modal-dialog visit-persona">
                <div class="modal-body visit-persona-body">
                  <div id="visit-dialog-title" class="visit-dialog-title">Visit Persona Header</div>
                </div>
              </div>
              <div class="modal-content">
                <div class="modal-body ccm-modal-body">
                  <div id="form-modal-label" class="control-label">Workshop Title Label</div>
                </div>
              </div>
            </main>
          </body>
        </html>"""
    )
    page.add_style_tag(path=str(NEKO_UI_CSS))
    page.add_style_tag(path=str(NEKO_PAGE_CSS))

    styles = _computed_user_select(
        page,
        {
            "page_title": "#page-title",
            "section_heading": "#section-heading",
            "row_title": "#row-title",
            "field_label": "#field-label",
            "primary_btn": "#primary-btn",
            "modal_title": "#modal-title",
            "visit_dialog_title": "#visit-dialog-title",
            "form_modal_label": "#form-modal-label",
            "text_input": "#text-input",
            "text_area": "#text-area",
            "editable_div": "#editable-div",
            "code_pre": "#code-pre",
            "inline_code": "#inline-code",
            "mono_span": "#mono-span",
            "selectable_copy": "#selectable-copy",
            "modal_body": "#modal-body",
            "modal_note": "#modal-note",
        },
    )

    for key in (
        "page_title",
        "section_heading",
        "row_title",
        "field_label",
        "primary_btn",
        "modal_title",
        "visit_dialog_title",
        "form_modal_label",
    ):
        assert styles[key] == "none", f"{key} should be non-selectable, got {styles[key]!r}"

    for key in (
        "text_input",
        "text_area",
        "editable_div",
        "code_pre",
        "inline_code",
        "mono_span",
        "selectable_copy",
        "modal_body",
        "modal_note",
    ):
        assert styles[key] == "text", f"{key} should be selectable, got {styles[key]!r}"

    assert _drag_select_text(page, "#section-heading") == ""
    assert _drag_select_text(page, "#modal-title") == ""
    assert "Copyable error details" in _drag_select_text(page, "#modal-body")
    assert "Explicitly selectable" in _drag_select_text(page, "#selectable-copy")
    assert "Inline Editable" in _drag_select_text(page, "#editable-div")


@pytest.mark.frontend
def test_chat_bubbles_and_markdown_headings_remain_selectable_under_default_none(page: Page) -> None:
    page.set_content(
        """<!doctype html>
        <html>
          <body class="nk-dialogs">
            <div class="app-shell" style="padding: 20px;">
              <h2 id="chat-panel-title">Chat Panel Heading</h2>
              <div class="message-bubble message-bubble-assistant" id="assistant-bubble">
                <div class="message-block-text" id="bubble-text">Hello from Neko assistant</div>
                <div class="message-block-markdown" id="bubble-markdown">
                  <h1 id="md-heading">Markdown Heading Inside Reply</h1>
                  <p id="md-paragraph">Markdown paragraph copy</p>
                </div>
                <button id="bubble-btn" type="button"><span>Copy</span></button>
                <div id="bubble-reactions" class="message-reactions"><span>❤️</span></div>
              </div>
              <div class="compact-export-history-bubble" id="compact-bubble" role="button" tabindex="0">
                Compact history bubble copy
              </div>
              <div class="compact-chat-speech" id="compact-speech-collapsed" data-speech-expanded="false">
                <span class="compact-chat-speech-wrap" id="compact-speech-collapsed-wrap">Collapsed marquee reply</span>
              </div>
              <div class="compact-chat-speech" id="compact-speech-expanded" data-speech-expanded="true">
                <span class="compact-chat-speech-wrap" id="compact-speech-expanded-wrap">Expanded compact reply copy</span>
              </div>
            </div>
          </body>
        </html>"""
    )
    page.add_style_tag(path=str(NEKO_UI_CSS))
    page.add_style_tag(path=str(CHAT_STYLES_CSS))

    styles = _computed_user_select(
        page,
        {
            "chat_panel_title": "#chat-panel-title",
            "assistant_bubble": "#assistant-bubble",
            "bubble_text": "#bubble-text",
            "md_heading": "#md-heading",
            "md_paragraph": "#md-paragraph",
            "bubble_btn": "#bubble-btn",
            "bubble_btn_span": "#bubble-btn span",
            "bubble_reactions": "#bubble-reactions",
            "compact_bubble": "#compact-bubble",
            "compact_speech_collapsed": "#compact-speech-collapsed-wrap",
            "compact_speech_expanded": "#compact-speech-expanded-wrap",
        },
    )

    assert styles["chat_panel_title"] == "none"
    assert styles["bubble_btn"] == "none"
    assert styles["bubble_btn_span"] == "none"
    assert styles["bubble_reactions"] == "none"
    assert styles["compact_speech_collapsed"] == "none"

    for key in (
        "assistant_bubble",
        "bubble_text",
        "md_heading",
        "md_paragraph",
        "compact_bubble",
        "compact_speech_expanded",
    ):
        assert styles[key] == "text", f"{key} should remain selectable, got {styles[key]!r}"

    assert _drag_select_text(page, "#chat-panel-title") == ""
    assert "Hello from Neko" in _drag_select_text(page, "#bubble-text")
    assert "Markdown Heading" in _drag_select_text(page, "#md-heading")
    assert "Expanded compact reply" in _drag_select_text(page, "#compact-speech-expanded-wrap")


@pytest.mark.frontend
def test_legacy_memory_storage_toast_and_license_selection_contract(page: Page) -> None:
    page.set_content(
        """<!doctype html>
        <html>
          <body class="memory-browser-page">
            <h1 id="mem-title">Memory Browser</h1>
            <h5 id="visit-sub" class="memory-visit-details-subtitle">Transcript</h5>
            <dl class="memory-visit-details-summary"><dt id="visit-dt">Peer</dt><dd id="visit-dd">NekoPeer</dd></dl>
            <div id="visit-line" class="memory-visit-line-text">Visit transcript text</div>
            <div id="archive-id" class="chat-archive-row-id">msg_12345</div>
            <p id="archive-text" class="chat-archive-text">Archived conversation body</p>
            <div id="archive-err" class="chat-archive-status-error">Failed to load archive</div>
            <p id="imprint-summary" class="imprint-summary-text">Imprint summary paragraph</p>
            <div id="imprint-commentary" class="imprint-commentary-box">Imprint commentary</div>
            <p id="memory-entry" class="memory-entry-text">Long-term memory entry text</p>
            <div id="lineage-snippet" class="lineage-snippet">Lineage snippet text</div>
            <div id="storage-path" class="storage-location-path">D:\\NekoData\\storage</div>
            <p id="storage-err" class="storage-location-error-text">Storage error detail</p>
            <div id="toast-text" style="display:block"><span id="status-toast-text">Toast message</span></div>
            <h3 id="notice-title" class="prominent-notice-title">Notice Heading</h3>
            <div id="notice-body" class="prominent-notice-body">Important notice content</div>
            <article id="license-article" class="builtin-license-text">
              <h3 id="license-h3">YUI License Title</h3>
              <p id="license-p">Full license clause text</p>
            </article>
          </body>
        </html>"""
    )
    page.add_style_tag(path=str(BASE_CSS))
    page.add_style_tag(path=str(MEMORY_CSS))
    page.add_style_tag(path=str(MEMORY_HISTORY_CSS))
    page.add_style_tag(path=str(MEMORY_IMPRINT_CSS))
    page.add_style_tag(path=str(STORAGE_CSS))
    page.add_style_tag(path=str(TOAST_CSS))
    page.add_style_tag(path=str(EMOTE_CSS))

    styles = _computed_user_select(
        page,
        {
            "mem_title": "#mem-title",
            "visit_sub": "#visit-sub",
            "visit_dt": "#visit-dt",
            "notice_title": "#notice-title",
            "visit_dd": "#visit-dd",
            "visit_line": "#visit-line",
            "archive_id": "#archive-id",
            "archive_text": "#archive-text",
            "archive_err": "#archive-err",
            "imprint_summary": "#imprint-summary",
            "imprint_commentary": "#imprint-commentary",
            "memory_entry": "#memory-entry",
            "lineage_snippet": "#lineage-snippet",
            "storage_path": "#storage-path",
            "storage_err": "#storage-err",
            "status_toast": "#status-toast-text",
            "notice_body": "#notice-body",
            "license_h3": "#license-h3",
            "license_p": "#license-p",
        },
    )

    for key in ("mem_title", "visit_sub", "visit_dt", "notice_title"):
        assert styles[key] == "none", f"{key} should be non-selectable, got {styles[key]!r}"

    for key in (
        "visit_dd",
        "visit_line",
        "archive_id",
        "archive_text",
        "archive_err",
        "imprint_summary",
        "imprint_commentary",
        "memory_entry",
        "lineage_snippet",
        "storage_path",
        "storage_err",
        "status_toast",
        "notice_body",
        "license_h3",
        "license_p",
    ):
        assert styles[key] == "text", f"{key} should remain selectable, got {styles[key]!r}"


@pytest.mark.frontend
def test_plugin_manager_base_blocks_headings_and_button_code_while_allowing_copyable_nodes(page: Page) -> None:
    page.set_content(
        """<!doctype html>
        <html>
          <body>
            <div id="app" style="padding: 20px;">
              <h1 id="console-title">Familiars</h1>
              <h2 id="card-title">Plugins</h2>
              <button id="readme-btn" type="button"><code id="btn-code">README.md</code></button>
              <code id="standalone-code">plugin_id_demo</code>
              <pre id="log-pre">stack trace line 1</pre>
              <span id="kn-mono" class="kn-mono">ERR_TIMEOUT</span>
              <div id="readme-md" class="market-plugin-detail__readme markdown-body">
                <h3 id="readme-h3">Install Guide</h3>
                <p id="readme-p">Follow these steps to configure the plugin.</p>
              </div>
              <div id="el-msg" class="el-message__content">Copyable toast error</div>
              <div id="el-alert" class="el-alert__description">Copyable alert description</div>
              <div id="role-alert" role="alert"><span id="alert-text">Copyable alert text</span><button id="alert-btn" type="button">Retry</button></div>
              <input id="pm-input" type="text" value="value" />
            </div>
          </body>
        </html>"""
    )
    page.add_style_tag(path=str(PLUGIN_MANAGER_BASE_CSS))

    styles = _computed_user_select(
        page,
        {
            "console_title": "#console-title",
            "card_title": "#card-title",
            "readme_btn": "#readme-btn",
            "btn_code": "#btn-code",
            "alert_btn": "#alert-btn",
            "standalone_code": "#standalone-code",
            "log_pre": "#log-pre",
            "kn_mono": "#kn-mono",
            "readme_h3": "#readme-h3",
            "readme_p": "#readme-p",
            "el_msg": "#el-msg",
            "el_alert": "#el-alert",
            "alert_text": "#alert-text",
            "pm_input": "#pm-input",
        },
    )

    for key in ("console_title", "card_title", "readme_btn", "btn_code", "alert_btn"):
        assert styles[key] == "none", f"{key} should be non-selectable, got {styles[key]!r}"

    for key in ("standalone_code", "log_pre", "kn_mono", "readme_h3", "readme_p", "el_msg", "el_alert", "alert_text", "pm_input"):
        assert styles[key] == "text", f"{key} should be selectable, got {styles[key]!r}"
