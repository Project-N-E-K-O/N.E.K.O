import shutil
from pathlib import Path

import pytest

from tests.node_harness import run_node_script
from tests.static_app_parts import resolve_migrated_part_path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CHAT_EXPORT_JS = resolve_migrated_part_path(PROJECT_ROOT / "static" / "app" / "app-chat-export.js")


def test_export_preview_waits_for_shell_before_rewriting_document():
    script = CHAT_EXPORT_JS.read_text(encoding="utf-8")

    assert "function waitForExportPreviewShell(previewWindow: PreviewWindow, targetUrl: string, timeoutMs: number)" in script
    assert "function waitForExportPreviewRewriteGate(previewWindow: PreviewWindow, targetUrl: string)" in script
    assert "function hasExportPreviewWindowControlApi(previewWindow: PreviewWindow)" in script
    assert "function isExportPreviewShellReady(previewWindow: PreviewWindow, targetUrl: string)" in script
    assert "href === 'about:blank'" in script
    assert "previewWindow.addEventListener('load', checkReady)" in script
    assert "waitForExportPreviewShell(previewWindow, targetUrl, 6500)" in script
    assert "shellReady || hasExportPreviewWindowControlApi(previewWindow)" in script

    gate_index = script.index("await waitForExportPreviewRewriteGate(previewWindow, getExportPreviewShellUrl());")
    guard_index = script.index("if (!canRewritePreview) {", gate_index)
    stop_index = script.index("if (typeof previewWindow.stop === 'function') previewWindow.stop();", gate_index)
    doc_open_index = script.index("var doc = previewWindow.document;", gate_index)
    assert gate_index < guard_index < stop_index < doc_open_index


def test_export_preview_window_uses_the_standalone_page_base():
    script = CHAT_EXPORT_JS.read_text(encoding="utf-8")
    window_doc = script[script.index("async function openExportPreviewWindow()"):script.index("async function openPreviewModal")]
    parts = [
        "buildStylesheetHtml('/static/css/neko-ui.css')",
        "buildWindowControlAssetsHtml()",
        "buildStylesheetHtml('/static/css/neko-page.css')",
        "buildStylesheetHtml('/static/css/chat_export_preview.css')",
    ]
    positions = [window_doc.index(part) for part in parts]
    assert positions == sorted(positions), "the page's own sheet comes last, so it overrides the shared base"
    assert "nk nk-standalone-page chat-export-window" in window_doc
    # The main window can be moved only because neko-page.css makes the header a drag region and its buttons not.
    assert "chat-export-preview-header nk-page-header" in script
    page_css = (PROJECT_ROOT / "static" / "css" / "neko-page.css").read_text(encoding="utf-8")
    header = page_css[page_css.index("body.nk-standalone-page .nk-page-header {"):]
    assert "-webkit-app-region: drag;" in header[: header.index("}")]


def test_export_child_window_draws_its_own_drag_bar():
    script = CHAT_EXPORT_JS.read_text(encoding="utf-8")
    assert script.count("buildChildWindowAssetsHtml()") == 3, "defined once, used by the image and the Markdown child"
    css = (PROJECT_ROOT / "static" / "css" / "chat_export_preview.css").read_text(encoding="utf-8")
    bar = css[css.index(".chat-export-child-bar {"):]
    bar = bar[: bar.index("}")]
    assert "-webkit-app-region: drag;" in bar
    # Both child bodies leave room for the bar.
    assert "height: 44px;" in bar
    assert '<div style="padding-top:44px;">' in script
    controls = (PROJECT_ROOT / "static" / "css" / "window_controls.css").read_text(encoding="utf-8")
    group = controls[controls.index("\n.neko-window-controls {"):]
    assert "-webkit-app-region: no-drag;" in group[: group.index("}")]


def test_neko_export_group_time_uses_single_send_time():
    script = CHAT_EXPORT_JS.read_text(encoding="utf-8")

    function_start = script.index("function getGroupTime(group: SpeakerGroup)")
    function_end = script.index("function fitMetaText", function_start)
    get_group_time = script[function_start:function_end]

    assert "return times[0];" in get_group_time
    assert "times[0] + ' - ' + times[times.length - 1]" not in get_group_time


def test_export_preview_reuses_only_shell_window_handles():
    script = CHAT_EXPORT_JS.read_text(encoding="utf-8")

    assert "function isReusableExportPreviewWindow(win: PreviewWindow | null)" in script
    assert "function isExportPreviewDocumentWindow(win: PreviewWindow | null)" in script
    assert "win.__nekoChatExportPreviewWindow === true" in script
    assert "classList.contains('chat-export-window')" in script
    assert "isExportPreviewShellUrl(getWindowHref(win)) || isExportPreviewDocumentWindow(win)" in script

    function_start = script.index("async function openExportPreviewWindow()")
    function_end = script.index("async function openPreviewModal", function_start)
    open_export = script[function_start:function_end]

    assert "var existingPreviewWindow = isReusableExportPreviewWindow(state.previewWindow)" in open_export
    assert "state.previewWindow = null;" in open_export
    assert "function isCurrentChatWindowHandle(win: PreviewWindow | null)" in script
    assert "win.document === document" in script
    assert "window.open('', getExportPreviewWindowName('main'), buildExportWindowFeatures())" in open_export
    assert "if (isCurrentChatWindowHandle(previewWindow))" in open_export
    assert "var returnedHref = getWindowHref(previewWindow);" in open_export
    assert "returnedHref !== 'about:blank' && !isExportPreviewShellUrl(returnedHref)" in open_export
    assert "var openedShellWindow = isExportPreviewShellUrl(returnedHref);" in open_export
    assert "previewWindow.__nekoChatExportPreviewWindow = true;" in open_export


def test_markdown_preview_replaces_hidden_frame_and_waits_for_latest_document_load():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is required for the export preview lifecycle harness")

    # Exercise the compiled preview lifecycle, including type-only imports and
    # DOM annotations that cannot be inserted directly into the JS fixture.
    source = run_node_script(
        node,
        "process.stdout.write(require(process.cwd() + '/tests/helpers/flat-domain-source.cjs')"
        ".flatDomainScript('static/app/app-chat-export.js'));",
        check=True,
        capture_output=True,
        cwd=PROJECT_ROOT,
    ).stdout
    frame_start = source.index("function createPreviewFrame(")
    frame_end = source.index("function createPreviewModal(", frame_start)
    frame_functions = source[frame_start:frame_end]
    render_start = source.index("function schedulePreviewRender()")
    render_end = source.index("function buildExportWindowFeatures()", render_start)
    render_functions = source[render_start:render_end]

    harness = (
        """
const assert = require('node:assert/strict');

const animationFrames = [];
function requestAnimationFrame(callback) {
    animationFrames.push(callback);
}
function runAnimationFrame() {
    const callback = animationFrames.shift();
    assert.ok(callback, 'expected a queued animation frame');
    callback();
}

let doc;
function makeFrame() {
    const listeners = new Map();
    return {
        ownerDocument: doc,
        parentNode: null,
        className: '',
        hidden: false,
        srcdoc: '',
        attributes: {},
        setAttribute(name, value) {
            this.attributes[name] = value;
        },
        addEventListener(type, callback, options) {
            listeners.set(type, { callback, once: !!(options && options.once) });
        },
        dispatch(type) {
            const listener = listeners.get(type);
            assert.ok(listener, `expected a ${type} listener`);
            if (listener.once) listeners.delete(type);
            listener.callback();
        }
    };
}
doc = {
    createElement(tagName) {
        assert.equal(tagName, 'iframe');
        return makeFrame();
    }
};

const previewBody = {
    child: null,
    replaceChild(nextFrame, currentFrame) {
        assert.equal(this.child, currentFrame);
        assert.notEqual(
            nextFrame.srcdoc,
            '',
            'srcdoc must be assigned before the replacement iframe is inserted'
        );
        currentFrame.parentNode = null;
        nextFrame.parentNode = this;
        this.child = nextFrame;
    }
};
const initialFrame = makeFrame();
initialFrame.hidden = true;
initialFrame.parentNode = previewBody;
previewBody.child = initialFrame;

const modal = {
    panel: { hidden: false },
    previewBody,
    frame: initialFrame,
    previewImage: { src: '' },
    previewImageWrap: { hidden: true },
    placeholder: { hidden: true, textContent: '' },
    downloadButton: { disabled: false },
    openWindowButton: { disabled: false }
};
const state = {
    previewModal: modal,
    previewRenderToken: 0,
    previewRenderPending: false,
    previewCurrentCacheKey: '',
    isPreviewRendering: false,
    exportFormat: 'image'
};
let selectedEntries = [{ id: 'message-1' }];
const requestedFormats = [];
let resolveFirstPreview;

function ensurePreviewModal() { return modal; }
function getSelectedEntries() { return selectedEntries; }
function renderControls() {}
function updateSummary() {}
function translateLabel(_key, fallback) { return fallback; }
function logExportError() {}
function getErrorMessage(error) { return String(error); }
function getOrBuildPreviewPayload(_entries, formatId) {
    requestedFormats.push(formatId);
    if (requestedFormats.length === 1) {
        return new Promise(function (resolve) {
            resolveFirstPreview = resolve;
        });
    }
    return Promise.resolve({
        cacheKey: `markdown-${requestedFormats.length}`,
        previewKind: 'document',
        previewDocument: `<p>Markdown preview ${requestedFormats.length}</p>`
    });
}
"""
        + frame_functions
        + render_functions
        + """
(async function () {
    // Start an image render, then request Markdown while it still owns the
    // render lock. The latest request must be replayed after the image becomes
    // stale instead of leaving the frame blank.
    schedulePreviewRender();
    runAnimationFrame();
    assert.equal(state.isPreviewRendering, true);

    state.exportFormat = 'markdown';
    schedulePreviewRender();
    runAnimationFrame();
    assert.equal(state.previewRenderPending, true);

    resolveFirstPreview({
        cacheKey: 'stale-image',
        previewKind: 'image',
        previewUrl: 'blob:stale-image'
    });
    await Promise.resolve();

    assert.equal(animationFrames.length, 1);
    runAnimationFrame();
    await Promise.resolve();

    const firstMarkdownFrame = modal.frame;
    assert.notEqual(firstMarkdownFrame, initialFrame);
    assert.equal(firstMarkdownFrame.hidden, false);
    assert.equal(firstMarkdownFrame.srcdoc, '<p>Markdown preview 2</p>');
    assert.equal(modal.placeholder.hidden, false);
    firstMarkdownFrame.dispatch('load');
    assert.equal(modal.placeholder.hidden, true);

    // Exercise the other reported path: selected -> empty -> selected. A new
    // visible frame must be mounted and its own load event must reveal it.
    selectedEntries = [];
    schedulePreviewRender();
    runAnimationFrame();
    assert.equal(modal.frame.hidden, true);
    assert.equal(modal.placeholder.hidden, false);

    selectedEntries = [{ id: 'message-1' }];
    schedulePreviewRender();
    runAnimationFrame();
    await Promise.resolve();

    const secondMarkdownFrame = modal.frame;
    assert.notEqual(secondMarkdownFrame, firstMarkdownFrame);
    assert.equal(secondMarkdownFrame.hidden, false);
    assert.equal(secondMarkdownFrame.srcdoc, '<p>Markdown preview 3</p>');
    assert.equal(modal.placeholder.hidden, false);
    secondMarkdownFrame.dispatch('load');
    assert.equal(modal.placeholder.hidden, true);
    assert.deepEqual(requestedFormats, ['image', 'markdown', 'markdown']);
})().catch(function (error) {
    console.error(error);
    process.exitCode = 1;
});
"""
    )

    run_node_script(node, harness, check=True, cwd=PROJECT_ROOT)


def test_export_preview_locale_change_updates_the_current_replaced_frame():
    source = CHAT_EXPORT_JS.read_text(encoding="utf-8")
    modal_start = source.index("function createPreviewModal(targetDocument: Document)")
    modal_end = source.index("function getPreviewModalDocument(modal: PreviewModal | null)", modal_start)
    locale_handler = source[modal_start:modal_end].split(
        "var localeHandler = function () {", 1
    )[1].split("window.addEventListener('localechange', localeHandler);", 1)[0]

    assert "modal.frame.setAttribute('title'" in locale_handler
    assert "\n            frame.setAttribute('title'" not in locale_handler
