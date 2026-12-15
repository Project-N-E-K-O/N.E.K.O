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
INDEX_CSS = ROOT / "static" / "css" / "index.css"
CHAT_STYLES_CSS = ROOT / "frontend" / "react-neko-chat" / "src" / "styles.css"
MEMORY_CSS = ROOT / "static" / "css" / "memory_browser.css"
MEMORY_RECENT_CSS = ROOT / "static" / "css" / "memory_browser_recent.css"
MEMORY_HISTORY_CSS = ROOT / "static" / "css" / "memory_browser_history.css"
MEMORY_IMPRINT_CSS = ROOT / "static" / "css" / "memory_browser_imprint.css"
MEMORY_PROFILE_CSS = ROOT / "static" / "css" / "memory_browser_profile.css"
MEMORY_SHEET_CSS = ROOT / "static" / "css" / "memory_browser_sheet.css"
MEMORY_PANELS_CSS = ROOT / "static" / "css" / "memory_browser_panels.css"
STORAGE_CSS = ROOT / "static" / "css" / "storage-location.css"
TOAST_CSS = ROOT / "static" / "css" / "toast_window.css"
EMOTE_CSS = ROOT / "static" / "css" / "emote_maker.css"
VOICE_CLONE_CSS = ROOT / "static" / "css" / "voice_clone.css"
WATCH_TOGETHER_CSS = ROOT / "static" / "game" / "games" / "watch-together" / "watch-together.css"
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
              <div class="system-chip" id="system-chip">
                <span class="system-chip-time" id="system-chip-time">12:00</span>
                <span class="system-chip-source" id="system-chip-source">Visit</span>
                <div class="system-chip-content">
                  <div class="message-block message-block-text message-block-text-plain" id="system-chip-plain">Visit diary quote line</div>
                  <div class="message-block message-block-markdown" id="system-chip-md"><p id="system-chip-md-p">System markdown detail</p></div>
                </div>
              </div>
              <div class="compact-export-history-bubble" id="compact-bubble" role="button" tabindex="0">
                Compact history bubble copy
              </div>
              <div class="compact-chat-speech" id="compact-speech-collapsed" data-speech-expanded="false" style="position: relative; width: 320px; --compact-line: 24px;">
                <span class="compact-chat-speech-label" aria-hidden="true"></span>
                <span class="compact-chat-speech-view">
                  <span class="compact-chat-speech-line"><span class="compact-chat-capsule-text">Collapsed marquee reply</span></span>
                  <span class="compact-chat-speech-scroll">
                    <span class="compact-chat-speech-wrap" id="compact-speech-collapsed-wrap">Collapsed marquee reply</span>
                  </span>
                </span>
              </div>
              <div class="compact-chat-speech" id="compact-speech-expanded" data-speech-expanded="true" style="position: relative; width: 320px; --compact-line: 24px;">
                <span class="compact-chat-speech-label" aria-hidden="true"></span>
                <span class="compact-chat-speech-view">
                  <span class="compact-chat-speech-line" id="compact-speech-expanded-line"><span class="compact-chat-capsule-text">Expanded compact reply copy</span></span>
                  <span class="compact-chat-speech-scroll">
                    <span class="compact-chat-speech-wrap" id="compact-speech-expanded-wrap">Expanded compact reply copy</span>
                  </span>
                </span>
                <span class="compact-chat-speech-dots" aria-hidden="true"><i></i><i></i><i></i></span>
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
            "system_chip_time": "#system-chip-time",
            "system_chip_source": "#system-chip-source",
            "system_chip_plain": "#system-chip-plain",
            "system_chip_md_p": "#system-chip-md-p",
            "compact_bubble": "#compact-bubble",
            "compact_speech_collapsed": "#compact-speech-collapsed-wrap",
            "compact_speech_expanded": "#compact-speech-expanded-wrap",
        },
    )

    assert styles["chat_panel_title"] == "none"
    assert styles["bubble_btn"] == "none"
    assert styles["bubble_btn_span"] == "none"
    assert styles["bubble_reactions"] == "none"
    assert styles["system_chip_time"] == "none"
    assert styles["system_chip_source"] == "none"
    assert styles["compact_speech_collapsed"] == "none"

    for key in (
        "assistant_bubble",
        "bubble_text",
        "md_heading",
        "md_paragraph",
        "system_chip_plain",
        "system_chip_md_p",
        "compact_bubble",
        "compact_speech_expanded",
    ):
        assert styles[key] == "text", f"{key} should remain selectable, got {styles[key]!r}"

    hit_id = page.evaluate(
        """() => {
            const el = document.querySelector('#compact-speech-expanded-wrap');
            const rect = el.getBoundingClientRect();
            const hit = document.elementFromPoint(rect.left + 8, rect.top + rect.height / 2);
            return hit ? hit.id : null;
        }"""
    )
    assert hit_id == "compact-speech-expanded-wrap", f"Expanded first line should hit wrap, got {hit_id!r}"

    assert _drag_select_text(page, "#chat-panel-title") == ""
    assert "Hello from Neko" in _drag_select_text(page, "#bubble-text")
    assert "Markdown Heading" in _drag_select_text(page, "#md-heading")
    assert "Visit diary quote" in _drag_select_text(page, "#system-chip-plain")
    assert "System markdown" in _drag_select_text(page, "#system-chip-md-p")
    assert "Expanded compact reply" in _drag_select_text(page, "#compact-speech-expanded-wrap")


@pytest.mark.frontend
def test_compact_expanded_speech_allows_first_and_last_line_selection_under_web_host(page: Page) -> None:
    page.set_content(
        """<!doctype html>
        <html>
          <body class="subtitle-web-host">
            <div id="react-chat-window-shell" data-chat-surface-mode="compact" style="position: relative; width: 420px; height: 260px;">
              <div id="react-chat-window-root">
                <div
                  class="compact-chat-speech nk-voice"
                  id="host-compact-speech"
                  data-speech-position="ticker"
                  data-speech-expanded="true"
                  data-compact-geometry-owner="surface"
                  style="position: relative; width: 320px; --compact-line: 24px; --compact-speech-h: 48px; translate: none; scale: none;"
                >
                  <span class="compact-chat-speech-label" aria-hidden="true"></span>
                  <span class="compact-chat-speech-view">
                    <span class="compact-chat-speech-line" id="host-speech-line">
                      <span class="compact-chat-capsule-text" id="host-speech-capsule">First line expanded reply text</span>
                    </span>
                    <span class="compact-chat-speech-scroll">
                      <span class="compact-chat-speech-wrap" id="host-speech-wrap">First line expanded reply text
Second line expanded reply text</span>
                    </span>
                  </span>
                  <span class="compact-chat-speech-dots" id="host-speech-dots" aria-hidden="true"><i id="host-speech-dot-0"></i><i></i><i></i></span>
                </div>
              </div>
            </div>
          </body>
        </html>"""
    )
    page.add_style_tag(path=str(NEKO_UI_CSS))
    page.add_style_tag(path=str(CHAT_STYLES_CSS))
    page.add_style_tag(path=str(INDEX_CSS))

    pe_map = page.evaluate(
        """() => {
            const ids = ['host-speech-line', 'host-speech-capsule', 'host-speech-dots', 'host-speech-dot-0', 'host-speech-wrap'];
            const out = {};
            for (const id of ids) {
                const style = getComputedStyle(document.getElementById(id));
                out[id] = { pointerEvents: style.pointerEvents, userSelect: style.userSelect };
            }
            return out;
        }"""
    )
    for overlay_id in ("host-speech-line", "host-speech-capsule", "host-speech-dots", "host-speech-dot-0"):
        assert pe_map[overlay_id]["pointerEvents"] == "none", (
            f"{overlay_id} must stay pointer-events: none under index.css host rules, got {pe_map[overlay_id]!r}"
        )
    assert pe_map["host-speech-wrap"]["pointerEvents"] == "auto"
    assert pe_map["host-speech-wrap"]["userSelect"] == "text"

    hits = page.evaluate(
        """() => {
            const wrap = document.getElementById('host-speech-wrap');
            const rect = wrap.getBoundingClientRect();
            const firstHit = document.elementFromPoint(rect.left + 8, rect.top + 8);
            const lastHit = document.elementFromPoint(rect.left + 8, rect.bottom - 8);
            return {
                first: firstHit ? firstHit.id : null,
                last: lastHit ? lastHit.id : null,
            };
        }"""
    )
    assert hits["first"] == "host-speech-wrap", f"First line hit should land on wrap, got {hits!r}"
    assert hits["last"] == "host-speech-wrap", f"Last line hit should land on wrap, got {hits!r}"

    box = page.locator("#host-speech-wrap").bounding_box()
    assert box is not None
    page.evaluate("() => window.getSelection()?.removeAllRanges()")
    page.mouse.move(box["x"] + 2, box["y"] + 8)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] - 4, box["y"] + 8, steps=8)
    page.mouse.up()
    first_selected = str(page.evaluate("() => window.getSelection()?.toString() || ''")).strip()
    assert "First line expanded" in first_selected, f"Expected first line drag selection, got {first_selected!r}"

    page.evaluate("() => window.getSelection()?.removeAllRanges()")
    page.mouse.move(box["x"] + 2, box["y"] + box["height"] - 8)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] - 4, box["y"] + box["height"] - 8, steps=8)
    page.mouse.up()
    last_selected = str(page.evaluate("() => window.getSelection()?.toString() || ''")).strip()
    assert "Second line expanded" in last_selected, f"Expected last line drag selection, got {last_selected!r}"


@pytest.mark.frontend
def test_legacy_memory_storage_and_license_selection_contract(page: Page) -> None:
    page.set_content(
        """<!doctype html>
        <html>
          <body class="memory-browser-page">
            <h1 id="mem-title">Memory Browser</h1>
            <div id="memory-chat-edit">
              <article class="chat-item is-her" data-role="ai">
                <span id="chat-speaker" class="chat-speaker">Neko</span>
                <p id="mem-ai-bubble" class="chat-bubble">Current AI conversation reply</p>
                <span class="recent-meta"><time id="chat-time" class="chat-time">08:35</time></span>
              </article>
              <article class="chat-item is-you" data-role="human">
                <p id="mem-human-bubble" class="chat-bubble">Current user message</p>
              </article>
              <article class="chat-item recent-theater" data-role="theater">
                <p id="theater-cap" class="recent-theater-cap">Theater</p>
                <p id="mem-theater-bubble" class="chat-bubble recent-theater-text">Read-only theater transcript line</p>
              </article>
            </div>
            <!-- the two large sheets: only their computed styles are read, and they must not squeeze the chat above -->
            <section style="flex: none; height: 0; overflow: hidden">
              <ul class="memory-visit-notes"><li id="visit-note">A note about visit memories</li></ul>
              <header class="memory-sheet-head"><p id="visit-facts" class="memory-visit-facts"><span>How long the visit was</span></p></header>
              <ol><li class="memory-visit-line">
                <span id="visit-speaker" class="memory-visit-line-speaker">NekoPeer</span>
                <p class="nk-voice"><span id="visit-line" class="memory-visit-line-body">Visit transcript text</span></p>
              </li></ol>
              <button type="button" class="memory-habitual-row"><span id="habit-phrase" class="memory-sheet-phrase nk-voice">A phrase she repeats</span></button>
              <q id="habit-quote" class="nk-voice memory-habitual-excerpt">A line she said with it</q>
            </section>
            <section class="recent-note">
              <h3 id="note-title" class="recent-note-title">Earlier memo</h3>
              <p id="note-text" class="recent-note-text">What she noted down</p>
            </section>
            <article class="history-row">
              <span id="history-name" class="history-name">Neko</span>
              <p id="history-text" class="history-text">Archived conversation body</p>
            </article>
            <div id="history-err" class="history-status-error">Failed to load archive</div>
            <div id="imprint-letter" class="imprint-letter-text"><p>Her letter paragraph</p></div>
            <span id="imprint-timeline" class="imprint-timeline-text">Timeline entry text</span>
            <p id="card-fact" class="memory-card-fact-text">A line of the character card</p>
            <span id="profile-toc-name" class="profile-toc-name">About you</span>
            <span id="profile-row-text" class="profile-row-text">A memory she keeps in the list</span>
            <p id="profile-ask-text" class="profile-ask-text">Her guess waiting on the stage</p>
            <div id="lineage-words" class="lineage-words">A line of the chat behind a memory</div>
            <p id="lineage-memory" class="lineage-memory">The memory as it is now</p>
            <p id="storage-root" class="storage-location-mini-value">D:\\NekoData</p>
            <div id="storage-path" class="storage-location-path">D:\\NekoData\\storage</div>
            <p id="storage-err" class="storage-location-error-text">Storage error detail</p>
            <article id="license-article" class="builtin-license-text">
              <h3 id="license-h3">YUI License Title</h3>
              <p id="license-p">Full license clause text</p>
            </article>
          </body>
        </html>"""
    )
    page.add_style_tag(path=str(BASE_CSS))
    page.add_style_tag(path=str(MEMORY_CSS))
    page.add_style_tag(path=str(MEMORY_RECENT_CSS))
    page.add_style_tag(path=str(MEMORY_HISTORY_CSS))
    page.add_style_tag(path=str(MEMORY_IMPRINT_CSS))
    page.add_style_tag(path=str(MEMORY_PROFILE_CSS))
    page.add_style_tag(path=str(MEMORY_SHEET_CSS))
    page.add_style_tag(path=str(MEMORY_PANELS_CSS))
    page.add_style_tag(path=str(STORAGE_CSS))
    page.add_style_tag(path=str(EMOTE_CSS))

    styles = _computed_user_select(
        page,
        {
            "mem_title": "#mem-title",
            "chat_speaker": "#chat-speaker",
            "visit_speaker": "#visit-speaker",
            "habit_phrase": "#habit-phrase",
            "chat_time": "#chat-time",
            "theater_cap": "#theater-cap",
            "note_title": "#note-title",
            "note_text": "#note-text",
            "history_name": "#history-name",
            "mem_ai_bubble": "#mem-ai-bubble",
            "mem_human_bubble": "#mem-human-bubble",
            "mem_theater_bubble": "#mem-theater-bubble",
            "visit_note": "#visit-note",
            "visit_facts": "#visit-facts",
            "visit_line": "#visit-line",
            "habit_quote": "#habit-quote",
            "history_text": "#history-text",
            "history_err": "#history-err",
            "imprint_letter": "#imprint-letter",
            "imprint_timeline": "#imprint-timeline",
            "card_fact": "#card-fact",
            "profile_toc_name": "#profile-toc-name",
            "profile_row_text": "#profile-row-text",
            "profile_ask_text": "#profile-ask-text",
            "lineage_words": "#lineage-words",
            "lineage_memory": "#lineage-memory",
            "storage_root": "#storage-root",
            "storage_path": "#storage-path",
            "storage_err": "#storage-err",
            "license_h3": "#license-h3",
            "license_p": "#license-p",
        },
    )

    for key in (
        "mem_title", "chat_speaker", "chat_time", "theater_cap", "note_title", "history_name",
        "visit_speaker", "habit_phrase", "profile_toc_name",
    ):
        assert styles[key] == "none", f"{key} should be non-selectable, got {styles[key]!r}"

    for key in (
        "mem_ai_bubble",
        "mem_human_bubble",
        "mem_theater_bubble",
        "visit_note",
        "visit_facts",
        "visit_line",
        "habit_quote",
        "note_text",
        "history_text",
        "history_err",
        "imprint_letter",
        "imprint_timeline",
        "card_fact",
        "profile_row_text",
        "profile_ask_text",
        "lineage_words",
        "lineage_memory",
        "storage_root",
        "storage_path",
        "storage_err",
        "license_h3",
        "license_p",
    ):
        assert styles[key] == "text", f"{key} should remain selectable, got {styles[key]!r}"

    assert _drag_select_text(page, "#mem-title") == ""
    assert "Current AI conversation" in _drag_select_text(page, "#mem-ai-bubble")
    assert "Current user message" in _drag_select_text(page, "#mem-human-bubble")
    assert "Read-only theater" in _drag_select_text(page, "#mem-theater-bubble")


@pytest.mark.frontend
def test_toast_window_allows_toast_and_notice_body_selection(page: Page) -> None:
    page.set_content(
        """<!doctype html>
        <html>
          <body>
            <div id="status-toast" class="show">
              <span id="status-toast-text">Copyable status toast message</span>
            </div>
            <div id="prominent-notice-overlay" style="display: none;">
              <div class="prominent-notice-dialog">
                <div class="prominent-notice-header">
                  <h3 id="notice-title" class="prominent-notice-title">Notice Heading</h3>
                </div>
                <div id="notice-body" class="prominent-notice-body">Important notice content</div>
              </div>
            </div>
          </body>
        </html>"""
    )
    page.add_style_tag(path=str(NEKO_UI_CSS))
    page.add_style_tag(path=str(TOAST_CSS))

    styles = _computed_user_select(
        page,
        {
            "status_toast": "#status-toast-text",
            "notice_title": "#notice-title",
            "notice_body": "#notice-body",
        },
    )

    assert styles["notice_title"] == "none"
    assert styles["status_toast"] == "text"
    assert styles["notice_body"] == "text"

    assert "Copyable status toast" in _drag_select_text(page, "#status-toast-text")

    page.evaluate("() => { document.getElementById('prominent-notice-overlay').style.display = 'flex'; }")
    assert _drag_select_text(page, "#notice-title") == ""
    assert "Important notice content" in _drag_select_text(page, "#notice-body")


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


@pytest.mark.frontend
def test_voice_clone_allows_copyable_ids_and_result_text(page: Page) -> None:
    page.set_content(
        """<!doctype html>
        <html>
          <body>
            <main class="container-content" style="padding: 20px;">
              <h1 id="vc-heading">Voice Clone</h1>
              <div id="vc-result" class="result">Voice registered successfully</div>
              <div id="vc-id" class="voice-id">voice_abc_12345</div>
              <div id="vc-md5" class="silence-md5">d41d8cd98f00b204e9800998ecf8427e</div>
              <div id="vc-remote-id" class="remote-voice-id">remote_voice_98765</div>
            </main>
          </body>
        </html>"""
    )
    page.add_style_tag(path=str(NEKO_UI_CSS))
    page.add_style_tag(path=str(VOICE_CLONE_CSS))

    styles = _computed_user_select(
        page,
        {
            "vc_heading": "#vc-heading",
            "vc_result": "#vc-result",
            "vc_id": "#vc-id",
            "vc_md5": "#vc-md5",
            "vc_remote_id": "#vc-remote-id",
        },
    )
    assert styles["vc_heading"] == "none"
    for key in ("vc_result", "vc_id", "vc_md5", "vc_remote_id"):
        assert styles[key] == "text", f"{key} should be selectable, got {styles[key]!r}"

    assert _drag_select_text(page, "#vc-heading") == ""
    assert "voice_abc_12345" in _drag_select_text(page, "#vc-id")
    assert "remote_voice_98765" in _drag_select_text(page, "#vc-remote-id")
    assert "d41d8cd98f00b204e9800998ecf8427e" in _drag_select_text(page, "#vc-md5")


@pytest.mark.frontend
def test_watch_together_allows_status_and_history_while_keeping_chrome_and_cue_buttons_non_selectable(page: Page) -> None:
    page.set_content(
        """<!doctype html>
        <html>
          <body>
            <main class="wt">
              <header class="topbar"><h1 id="wt-title">Watch together</h1></header>
              <section class="stage">
                <header class="stage-head">
                  <p class="stage-meta"><span id="status" role="status">Backend preparation failed: timeout</span></p>
                  <p id="warnings">Audio track warning detail</p>
                </header>
              </section>
              <section class="extras">
                <details class="panel" open>
                  <summary id="events-summary">Reaction lines</summary>
                  <div id="events"><button id="cue-btn" type="button">00:12 Nice shot</button></div>
                </details>
                <details class="panel" open>
                  <summary id="watches-summary">Viewing history</summary>
                  <div id="watches">BV1xx411c7mD - Demo Video</div>
                </details>
              </section>
            </main>
          </body>
        </html>"""
    )
    page.add_style_tag(path=str(WATCH_TOGETHER_CSS))

    styles = _computed_user_select(
        page,
        {
            "wt_title": "#wt-title",
            "events_summary": "#events-summary",
            "cue_btn": "#cue-btn",
            "status": "#status",
            "warnings": "#warnings",
            "watches": "#watches",
        },
    )
    assert styles["wt_title"] == "none"
    assert styles["events_summary"] == "none"
    assert styles["cue_btn"] == "none"
    for key in ("status", "warnings", "watches"):
        assert styles[key] == "text", f"{key} should be selectable, got {styles[key]!r}"

    assert _drag_select_text(page, "#wt-title") == ""
    assert "Backend preparation failed" in _drag_select_text(page, "#status")
    assert "BV1xx411c7mD" in _drag_select_text(page, "#watches")
