import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect


REPO_ROOT = Path(__file__).resolve().parents[2]
STANDALONE_SCRIPT = (REPO_ROOT / "static" / "jukebox" / "jukebox-standalone.js").read_text(encoding="utf-8")
JUKEBOX_TEMPLATE = (REPO_ROOT / "templates" / "jukebox.html").read_text(encoding="utf-8")
HARNESS_HTML = """
<!DOCTYPE html>
<html>
<head>
  <style>
    html, body { margin: 0; padding: 0; width: 100%; height: 100%; }
    body.neko-jukebox-standalone-page .jukebox-drag-overlay { display: none !important; }
    .jukebox-wrapper { position: fixed; inset: 0; }
    .jukebox-container { position: relative; width: 480px; height: 360px; background: #ddd; }
    .jukebox-header { position: relative; height: 48px; display: flex; align-items: center; justify-content: space-between; background: #999; }
    .jukebox-header-left, .jukebox-header-buttons, .jukebox-content, .jukebox-controls-row, .jukebox-calibration-section, .jukebox-notice { position: relative; z-index: 1; }
    .jukebox-drag-overlay { position: absolute; inset: 0; background: rgba(255, 0, 0, 0.05); }
    .jukebox-content { position: relative; height: 312px; padding: 12px; }
    .jukebox-controls-row { margin-top: 12px; }
    .jukebox-resize-handle { position: absolute; width: 24px; height: 24px; background: #333; z-index: 20; }
    .jukebox-resize-handle[data-dir="se"] { right: 0; bottom: 0; }
    .jukebox-resize-handle[data-dir="nw"] { left: 0; top: 0; }
  </style>
</head>
<body>
  <div class="jukebox-wrapper">
    <div class="jukebox-container">
      <div class="jukebox-header">
        <div class="jukebox-header-left">Header</div>
        <div class="jukebox-header-buttons"><button id="closeBtn">Close</button></div>
      </div>
      <div class="jukebox-drag-overlay"></div>
      <div class="jukebox-content">
        <div class="jukebox-controls-row"><button id="speakerBtn">Speaker</button></div>
        <div class="jukebox-calibration-section">Calibration</div>
        <div class="jukebox-notice">Notice</div>
      </div>
      <div class="jukebox-resize-handle" data-dir="nw"></div>
      <div class="jukebox-resize-handle" data-dir="se"></div>
    </div>
  </div>
</body>
</html>
"""


def test_jukebox_close_fully_closes_window_and_cleans_dom():
    match = re.search(
        r"window\.Jukebox_close = function\(\) \{(?P<body>.*?)\s*\};",
        JUKEBOX_TEMPLATE,
        re.S,
    )
    assert match is not None
    close_body = match.group("body")

    assert "window.Jukebox.close()" in close_body
    assert "window.nekoJukeboxWindow.close()" in close_body
    assert "window.nekoJukeboxWindow.hide()" not in close_body


def test_jukebox_hide_keeps_reusable_window_alive():
    match = re.search(
        r"window\.Jukebox_hide = function\(\) \{(?P<body>.*?)\s*\};",
        JUKEBOX_TEMPLATE,
        re.S,
    )
    assert match is not None
    hide_body = match.group("body")

    assert "window.nekoJukeboxWindow.hide()" in hide_body
    assert "window.nekoJukeboxWindow.close()" not in hide_body
    assert "} finally {" not in hide_body
    assert "window.Jukebox.hide()" in hide_body
    assert hide_body.rfind("window.close()") > hide_body.rfind("window.Jukebox.hide()")


def _jukebox_preload() -> str:
    pc_override = os.environ.get("NEKO_PC_ROOT")
    pc = Path(pc_override).resolve() if pc_override else REPO_ROOT.parent / "N.E.K.O.-PC"
    if not pc_override and not pc.is_dir():
        pc = REPO_ROOT / "N.E.K.O.-PC"  # Older nested checkout.
        if not pc.is_dir():
            pytest.skip("Companion desktop checkout is unavailable")

    # A missing entry in a migrated checkout must not fall back to a stale flat file.
    entries = pc / "src/preload/entries"
    preload = entries / "jukebox.js" if entries.is_dir() else pc / "src/preload-jukebox.js"
    if not preload.is_file():
        pytest.fail(f"Missing Jukebox preload in desktop checkout: {preload}")
    return preload.read_text(encoding="utf-8")


def test_jukebox_header_buttons_are_outside_native_drag_region():
    assert ".jukebox-container" in JUKEBOX_TEMPLATE
    assert "-webkit-app-region: no-drag !important;" in JUKEBOX_TEMPLATE
    assert ".jukebox-header" in JUKEBOX_TEMPLATE
    assert re.search(r"\.jukebox-header\s*\{[\s\S]*?-webkit-app-region:\s*drag\s*!important", JUKEBOX_TEMPLATE)
    assert ".jukebox-header-drag-fill" in JUKEBOX_TEMPLATE
    assert re.search(r"\.jukebox-header-left,\s*\n\s*\.jukebox-header-drag-fill\s*\{[\s\S]*?-webkit-app-region:\s*drag\s*!important", JUKEBOX_TEMPLATE)
    assert ".jukebox-header-buttons *" in JUKEBOX_TEMPLATE

    assert "setAppRegion(container, 'no-drag')" in STANDALONE_SCRIPT
    assert "useRendererNativeDrag ? 'no-drag' : 'drag'" in STANDALONE_SCRIPT
    assert ".neko-jukebox-bridge-drag .jukebox-header" in JUKEBOX_TEMPLATE
    assert ".jukebox-header-left, .jukebox-header-drag-fill" in STANDALONE_SCRIPT
    assert "setAppRegion(el, 'no-drag')" in STANDALONE_SCRIPT

    preload = _jukebox_preload()
    drag = re.search(r"setupNativeDrag\(\s*\[([^\]]*)\]\s*,\s*\[([^\]]*)\]", preload)
    assert drag is not None
    assert ".jukebox-header-left" in drag[1]
    assert ".jukebox-container" not in drag[1]
    assert ".jukebox-header-buttons" not in drag[1]
    assert ".jukebox-header-buttons button" in drag[2]


def test_jukebox_standalone_template_disables_open_close_transform_transition():
    assert "body.neko-jukebox-standalone-page .jukebox-container.open" in JUKEBOX_TEMPLATE
    assert "body.neko-jukebox-standalone-page .jukebox-container.hidden" in JUKEBOX_TEMPLATE
    assert "transition: none !important;" in JUKEBOX_TEMPLATE
    assert "transform: none !important;" in JUKEBOX_TEMPLATE


def _bootstrap_page(page: Page, stub_script: str) -> None:
    page.set_viewport_size({"width": 800, "height": 600})
    page.set_content(HARNESS_HTML)
    page.evaluate(
        """
        () => {
          window.__NEKO_JUKEBOX_STANDALONE__ = true;
          window.__speakerClicks = 0;
          document.getElementById('speakerBtn').addEventListener('click', () => {
            window.__speakerClicks += 1;
          });
          window.Jukebox = {
            State: {
              container: document.querySelector('.jukebox-wrapper'),
              isDragging: false,
              _dragGuard: {
                disconnect() {
                  window.__dragGuardCleared = true;
                }
              }
            }
          };
        }
        """
    )
    page.evaluate(stub_script)
    page.add_script_tag(content=STANDALONE_SCRIPT)
    assert page.evaluate("window.NekoJukeboxStandalonePage.mount()") is True


@pytest.mark.frontend
def test_jukebox_standalone_bridge_fast_interactions(mock_page: Page):
    _bootstrap_page(
        mock_page,
        """
        () => {
          window.__bridgeLog = [];
          window.nekoJukeboxBridge = {
            getBounds() {
              return { x: 100, y: 120, width: 480, height: 360 };
            },
            setBounds(x, y, width, height) {
              window.__bridgeLog.push(['setBounds', x, y, width, height]);
            },
            getWorkArea() {
              return { x: 0, y: 0, width: 1920, height: 1080 };
            },
            dragStart(x, y) {
              window.__bridgeLog.push(['dragStart', x, y]);
            },
            dragStop() {
              window.__bridgeLog.push(['dragStop']);
            }
          };
        }
        """,
    )

    expect(mock_page.locator(".jukebox-drag-overlay")).to_be_hidden()
    assert "neko-jukebox-bridge-drag" in (mock_page.locator("body").get_attribute("class") or "")
    assert mock_page.evaluate("getComputedStyle(document.querySelector('.jukebox-header')).cursor") == "grab"
    assert mock_page.evaluate("getComputedStyle(document.querySelector('.jukebox-header')).webkitAppRegion") == "no-drag"
    mock_page.click("#speakerBtn")
    assert mock_page.evaluate("window.__speakerClicks") == 1
    assert mock_page.evaluate("window.__dragGuardCleared") is True

    mock_page.evaluate("window.__bridgeLog = []")
    header = mock_page.locator(".jukebox-header").bounding_box()
    assert header is not None
    mock_page.mouse.move(header["x"] + 30, header["y"] + 20)
    mock_page.mouse.down(button="right")
    mock_page.mouse.move(header["x"] + 180, header["y"] + 80)
    mock_page.mouse.up(button="right")
    mock_page.wait_for_timeout(50)
    assert mock_page.evaluate("window.__bridgeLog") == []

    mock_page.evaluate("window.__bridgeLog = []")
    handle = mock_page.locator('.jukebox-resize-handle[data-dir="se"]').bounding_box()
    assert handle is not None
    mock_page.mouse.move(handle["x"] + 10, handle["y"] + 10)
    mock_page.mouse.down(button="middle")
    mock_page.mouse.move(handle["x"] + 90, handle["y"] + 70)
    mock_page.mouse.up(button="middle")
    mock_page.wait_for_timeout(50)
    assert mock_page.evaluate("window.__bridgeLog") == []

    mock_page.mouse.move(header["x"] + 30, header["y"] + 20)
    mock_page.mouse.down()
    mock_page.mouse.move(header["x"] + 180, header["y"] + 80)
    mock_page.mouse.up()

    mock_page.mouse.move(handle["x"] + 10, handle["y"] + 10)
    mock_page.mouse.down()
    mock_page.mouse.move(handle["x"] + 90, handle["y"] + 70)
    mock_page.mouse.up()
    mock_page.wait_for_timeout(50)

    log = mock_page.evaluate("window.__bridgeLog")
    assert ["dragStop"] in log
    assert any(entry[0] == "dragStart" for entry in log)
    assert any(entry[0] == "setBounds" for entry in log)

    mock_page.evaluate("window.__bridgeLog = []")
    content = mock_page.locator(".jukebox-content").bounding_box()
    assert content is not None
    mock_page.mouse.move(content["x"] + 150, content["y"] + 120)
    mock_page.mouse.down()
    mock_page.mouse.move(content["x"] + 240, content["y"] + 180)
    mock_page.mouse.up()
    mock_page.wait_for_timeout(50)

    content_log = mock_page.evaluate("window.__bridgeLog")
    assert not any(entry[0] == "dragStart" for entry in content_log)

    mock_page.evaluate("window.__bridgeLog = []")
    nw_handle = mock_page.locator('.jukebox-resize-handle[data-dir="nw"]').bounding_box()
    assert nw_handle is not None
    mock_page.mouse.move(nw_handle["x"] + 10, nw_handle["y"] + 10)
    mock_page.mouse.down()
    mock_page.mouse.move(nw_handle["x"] - 190, nw_handle["y"] - 190)
    mock_page.mouse.up()
    mock_page.wait_for_timeout(50)

    resize_log = mock_page.evaluate(
        """
        () => window.__bridgeLog.filter((entry) => entry[0] === 'setBounds')
        """
    )
    assert resize_log
    x, y, width, height = resize_log[-1][1:]
    assert (x, y) == (0, 0)
    assert (width, height) == (580, 480)

    mock_page.evaluate(
        """
        () => {
          document.body.classList.add('jukebox-dragging');
          window.Jukebox.State.isDragging = false;
          const header = document.querySelector('.jukebox-header');
          header.dispatchEvent(new TouchEvent('touchstart', {
            bubbles: true,
            cancelable: true,
            touches: [new Touch({
              identifier: 1,
              target: header,
              clientX: 50,
              clientY: 20,
              screenX: 150,
              screenY: 140
            })]
          }));
        }
        """
    )
    mock_page.wait_for_timeout(50)
    mock_page.evaluate("document.dispatchEvent(new TouchEvent('touchcancel', { bubbles: true, cancelable: true }))")
    mock_page.wait_for_timeout(50)
    assert "jukebox-dragging" not in mock_page.locator("body").get_attribute("class")

    mock_page.evaluate(
        """
        () => {
          const handle = document.querySelector('.jukebox-resize-handle[data-dir="se"]');
          handle.dispatchEvent(new TouchEvent('touchstart', {
            bubbles: true,
            cancelable: true,
            touches: [new Touch({
              identifier: 2,
              target: handle,
              clientX: 470,
              clientY: 350,
              screenX: 570,
              screenY: 470
            })]
          }));
        }
        """
    )
    mock_page.wait_for_timeout(50)
    mock_page.evaluate("document.dispatchEvent(new TouchEvent('touchcancel', { bubbles: true, cancelable: true }))")
    mock_page.wait_for_timeout(50)
    body_class = mock_page.locator("body").get_attribute("class") or ""
    assert "jukebox-resizing" not in body_class


@pytest.mark.frontend
def test_jukebox_standalone_fallback_fast_interactions(mock_page: Page):
    _bootstrap_page(
        mock_page,
        """
        () => {
          window.__fallbackLog = [];
          let sx = 100;
          let sy = 120;
          let ow = 480;
          let oh = 360;
          Object.defineProperty(window, 'screenX', { configurable: true, get() { return sx; } });
          Object.defineProperty(window, 'screenY', { configurable: true, get() { return sy; } });
          Object.defineProperty(window, 'outerWidth', { configurable: true, get() { return ow; } });
          Object.defineProperty(window, 'outerHeight', { configurable: true, get() { return oh; } });
          Object.defineProperty(window.screen, 'availLeft', { configurable: true, get() { return 0; } });
          Object.defineProperty(window.screen, 'availTop', { configurable: true, get() { return 0; } });
          Object.defineProperty(window.screen, 'availWidth', { configurable: true, get() { return 1920; } });
          Object.defineProperty(window.screen, 'availHeight', { configurable: true, get() { return 1080; } });
          window.moveTo = function(x, y) {
            sx = x;
            sy = y;
            window.__fallbackLog.push(['moveTo', x, y]);
          };
          window.resizeTo = function(width, height) {
            ow = width;
            oh = height;
            window.__fallbackLog.push(['resizeTo', width, height]);
          };
          window.__setFallbackBounds = function(x, y, width, height) {
            sx = x;
            sy = y;
            ow = width;
            oh = height;
          };
        }
        """,
    )

    assert "neko-jukebox-bridge-drag" not in (mock_page.locator("body").get_attribute("class") or "")
    assert mock_page.evaluate("getComputedStyle(document.querySelector('.jukebox-header')).webkitAppRegion") == "drag"

    mock_page.evaluate("window.__fallbackLog = []")
    header = mock_page.locator(".jukebox-header").bounding_box()
    assert header is not None
    mock_page.mouse.move(header["x"] + 30, header["y"] + 20)
    mock_page.mouse.down(button="right")
    mock_page.mouse.move(header["x"] + 180, header["y"] + 80)
    mock_page.mouse.up(button="right")
    mock_page.wait_for_timeout(50)
    assert mock_page.evaluate("window.__fallbackLog") == []

    mock_page.evaluate("window.__fallbackLog = []")
    handle = mock_page.locator('.jukebox-resize-handle[data-dir="se"]').bounding_box()
    assert handle is not None
    mock_page.mouse.move(handle["x"] + 10, handle["y"] + 10)
    mock_page.mouse.down(button="middle")
    mock_page.mouse.move(handle["x"] + 90, handle["y"] + 70)
    mock_page.mouse.up(button="middle")
    mock_page.wait_for_timeout(50)
    assert mock_page.evaluate("window.__fallbackLog") == []

    mock_page.mouse.move(header["x"] + 30, header["y"] + 20)
    mock_page.mouse.down()
    mock_page.mouse.move(header["x"] + 180, header["y"] + 80)
    mock_page.mouse.up()

    mock_page.mouse.move(handle["x"] + 10, handle["y"] + 10)
    mock_page.mouse.down()
    mock_page.mouse.move(handle["x"] + 90, handle["y"] + 70)
    mock_page.mouse.up()
    mock_page.wait_for_timeout(50)

    log = mock_page.evaluate("window.__fallbackLog")
    assert any(entry[0] == "moveTo" and entry[1] != 100 for entry in log)
    assert any(entry[0] == "resizeTo" and entry[1] > 480 for entry in log)

    mock_page.evaluate("window.__fallbackLog = []")
    content = mock_page.locator(".jukebox-content").bounding_box()
    assert content is not None
    mock_page.mouse.move(content["x"] + 150, content["y"] + 120)
    mock_page.mouse.down()
    mock_page.mouse.move(content["x"] + 240, content["y"] + 180)
    mock_page.mouse.up()
    mock_page.wait_for_timeout(50)

    content_log = mock_page.evaluate("window.__fallbackLog")
    assert not any(entry[0] == "moveTo" and entry[1] != 100 for entry in content_log)

    mock_page.evaluate(
        """
        () => {
          window.__fallbackLog = [];
          window.__setFallbackBounds(100, 120, 480, 360);
        }
        """
    )
    nw_handle = mock_page.locator('.jukebox-resize-handle[data-dir="nw"]').bounding_box()
    assert nw_handle is not None
    mock_page.mouse.move(nw_handle["x"] + 10, nw_handle["y"] + 10)
    mock_page.mouse.down()
    mock_page.mouse.move(nw_handle["x"] - 190, nw_handle["y"] - 190)
    mock_page.mouse.up()
    mock_page.wait_for_timeout(50)

    resize_log = mock_page.evaluate("window.__fallbackLog")
    resize_pairs = [entry for entry in resize_log if entry[0] in ('moveTo', 'resizeTo')]
    assert ['moveTo', 0, 0] in resize_pairs
    assert ['resizeTo', 580, 480] in resize_pairs


@pytest.mark.frontend
def test_jukebox_standalone_bridge_drag_keeps_cursor_region_no_drag(mock_page: Page):
    cursor_html = """
<!DOCTYPE html>
<html>
<head>
  <style>
    html, body { margin: 0; padding: 0; width: 100%; height: 100%; }
    body.neko-jukebox-standalone-page .jukebox-header { cursor: grab; }
    body.neko-jukebox-standalone-page.jukebox-dragging .jukebox-header { cursor: grabbing; }
    .jukebox-wrapper { position: fixed; inset: 0; }
    .jukebox-container { position: relative; width: 480px; height: 360px; -webkit-app-region: no-drag !important; }
    .jukebox-header { height: 48px; display: flex; align-items: center; -webkit-app-region: drag !important; }
    .jukebox-header-left, .jukebox-header-drag-fill { -webkit-app-region: drag !important; }
    .jukebox-header-drag-fill { flex: 1; align-self: stretch; }
    .jukebox-header-buttons, .jukebox-header-buttons * { -webkit-app-region: no-drag !important; }
    .jukebox-content { height: 260px; }
  </style>
</head>
<body>
  <div class="jukebox-wrapper">
    <div class="jukebox-container">
      <div class="jukebox-header">
        <div class="jukebox-header-left">Header</div>
        <div class="jukebox-header-drag-fill"></div>
        <div class="jukebox-header-buttons"><button id="closeBtn">Close</button></div>
      </div>
      <div class="jukebox-content">Content</div>
    </div>
  </div>
</body>
</html>
"""
    mock_page.set_viewport_size({"width": 800, "height": 600})
    mock_page.set_content(cursor_html)
    mock_page.evaluate(
        """
        () => {
          window.__NEKO_JUKEBOX_STANDALONE__ = true;
          window.__bridgeLog = [];
          window.nekoJukeboxBridge = {
            getBounds() { return { x: 100, y: 120, width: 480, height: 360 }; },
            setBounds(x, y, width, height) { window.__bridgeLog.push(['setBounds', x, y, width, height]); },
            getWorkArea() { return { x: 0, y: 0, width: 1920, height: 1080 }; },
            dragStart(x, y) { window.__bridgeLog.push(['dragStart', x, y]); },
            dragStop() { window.__bridgeLog.push(['dragStop']); }
          };
          window.Jukebox = {
            State: {
              container: document.querySelector('.jukebox-wrapper'),
              isDragging: false,
              _dragGuard: { disconnect() { window.__dragGuardCleared = true; } }
            }
          };
        }
        """
    )
    mock_page.add_script_tag(content=STANDALONE_SCRIPT)
    assert mock_page.evaluate("window.NekoJukeboxStandalonePage.mount()") is True

    metrics = mock_page.evaluate(
        """
        () => {
          const header = document.querySelector('.jukebox-header');
          const fill = document.querySelector('.jukebox-header-drag-fill');
          const close = document.querySelector('#closeBtn');
          return {
            bodyClass: document.body.className,
            headerRegion: getComputedStyle(header).webkitAppRegion,
            headerPriority: header.style.getPropertyPriority('-webkit-app-region'),
            fillRegion: getComputedStyle(fill).webkitAppRegion,
            closeRegion: getComputedStyle(close).webkitAppRegion,
            headerCursor: getComputedStyle(header).cursor,
            dragGuardCleared: window.__dragGuardCleared === true
          };
        }
        """
    )
    assert "neko-jukebox-bridge-drag" in metrics["bodyClass"]
    assert metrics["headerRegion"] == "no-drag"
    assert metrics["fillRegion"] == "no-drag"
    assert metrics["closeRegion"] == "no-drag"
    assert metrics["headerPriority"] == "important"
    assert metrics["headerCursor"] == "grab"
    assert metrics["dragGuardCleared"] is True

    header = mock_page.locator(".jukebox-header").bounding_box()
    assert header is not None
    mock_page.mouse.move(header["x"] + 30, header["y"] + 20)
    mock_page.mouse.down()
    mock_page.mouse.move(header["x"] + 180, header["y"] + 80)
    mock_page.mouse.up()
    mock_page.wait_for_timeout(50)

    log = mock_page.evaluate("window.__bridgeLog")
    assert any(entry[0] == "dragStart" for entry in log)
    assert ["dragStop"] in log
