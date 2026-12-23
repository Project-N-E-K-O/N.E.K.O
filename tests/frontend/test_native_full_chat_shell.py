"""Computed full-shell rules with and without a native desktop host."""

import re
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Page, Route

ROOT = Path(__file__).resolve().parents[2]
ORIGIN = "http://full-shell.test"


def _load_shell(page: Page) -> None:
    template = (ROOT / "templates/chat.html").read_text(encoding="utf-8")
    # Keep production CSS order, including index.css imports, without booting
    # media, renderer IPC or the backend. Source CSS also works before a build.
    styles = "\n".join(re.findall(r'<link rel="stylesheet"[^>]+>|<style[^>]*>.*?</style>', template, re.S))
    styles = re.sub(r"\?v={{.*?}}", "", styles)
    bundle = "static/react/neko-chat/neko-chat-window.css"
    if not (ROOT / bundle).exists():
        styles = styles.replace(bundle, "frontend/react-neko-chat/src/styles.css")
    markup = f"""<!DOCTYPE html><html><head>{styles}</head>
        <body class="electron-chat-window subtitle-web-host nk-dialogs">
          <div id="react-chat-window-overlay">
            <div id="react-chat-window-shell" data-chat-surface-mode="full"></div>
          </div>
        </body></html>"""

    def serve(route: Route) -> None:
        url = route.request.url
        if url == ORIGIN + "/chat_full":
            route.fulfill(content_type="text/html", body=markup)
            return
        path = (ROOT / urlsplit(url).path.lstrip("/")).resolve()
        if url.startswith(ORIGIN + "/") and path.is_relative_to(ROOT) and path.suffix == ".css" and path.is_file():
            route.fulfill(path=path, content_type="text/css")
        else:
            route.abort()

    page.route("**/*", serve)
    page.goto(ORIGIN + "/chat_full")
    assert page.evaluate("!!document.querySelector('style#neko-full-chat-shell-v1')?.sheet")


def test_native_full_chat_shares_the_expanded_inset_and_releases_the_collapsed_minimum(page: Page):
    page.set_viewport_size({"width": 920, "height": 980})
    _load_shell(page)

    def read(state: str, options: str = "", mode: str = "full", electron: bool = True):
        return page.evaluate(
            """({state, options, mode, electron}) => {
                const shell = document.getElementById('react-chat-window-shell');
                const html = document.documentElement;
                if (mode) html.dataset.nekoSurfaceMode = mode;
                else delete html.dataset.nekoSurfaceMode;
                document.body.className = 'electron-chat-window subtitle-web-host nk-dialogs ' + options;
                document.body.classList.toggle('neko-electron-runtime', electron);
                shell.className = state;
                for (const a of shell.getAnimations()) if (a.transitionProperty) a.finish();
                const s = getComputedStyle(shell);
                const rect = shell.getBoundingClientRect();
                return {
                    box: [rect.left, rect.top, rect.width, rect.height],
                    border: s.borderTopWidth, radius: s.borderRadius, shadow: s.boxShadow,
                    min: [getComputedStyle(document.body).minHeight, s.minHeight],
                };
            }""",
            {"state": state, "options": options, "mode": mode, "electron": electron},
        )

    # Shared /chat_full in a regular browser must retain the normal centered panel.
    assert read("", mode="", electron=False)["box"] == [245, 60, 430, 860]
    expanded = read("")
    assert expanded["box"] == [30, 30, 860, 920]
    assert expanded["border"] != "0px"
    for phase in ("is-collapsing", "is-expanding"):
        motion = read("neko-e-animating " + phase)
        assert motion["box"] == expanded["box"]
        assert motion["border"] == "0px"

    choices = "galgame-mode-enabled"
    attachments = "composer-has-attachments"
    both = choices + " " + attachments
    assert read("", both)["min"] == ["495px", "430px"]
    page.set_viewport_size({"width": 360, "height": 410})
    assert read("", both)["min"] == ["495px", "350px"]
    page.set_viewport_size({"width": 88, "height": 88})
    for options in (choices, attachments, both):
        for state in ("neko-e-collapsed", "neko-e-collapsed neko-e-animating", "neko-e-collapsed is-dragging"):
            collapsed = read(state, options)
            assert collapsed["min"] == ["0px", "0px"]
            assert collapsed["border"] == "0px"
            assert collapsed["radius"] == "0px"
            assert collapsed["shadow"] == "none"
    # A compact native window can temporarily host full during a legacy handoff.
    assert read("neko-e-collapsed", choices, mode="compact")["min"] == ["0px", "0px"]
    for mode in ("", "unknown"):
        assert read("neko-e-collapsed", choices, mode=mode)["min"] == ["385px", "320px"]


def test_native_compact_ball_owns_geometry_during_game_and_attachment_handoff(page: Page):
    page.set_viewport_size({"width": 320, "height": 240})
    _load_shell(page)
    assert page.evaluate("!!document.querySelector('style#neko-native-chat-shell-v2')?.sheet")

    def read(state: str, *, same_window: bool = False):
        return page.evaluate(
            """({state, sameWindow}) => {
                const root = document.documentElement;
                root.dataset.nekoSurfaceMode = 'compact';
                document.body.className = 'electron-chat-window subtitle-web-host neko-electron-runtime '
                    + 'galgame-mode-enabled composer-has-attachments';
                document.body.classList.toggle('neko-same-window-chat', sameWindow);
                const shell = document.getElementById('react-chat-window-shell');
                shell.dataset.chatSurfaceMode = 'compact';
                shell.style.cssText = '--compact-surface-left: 62px; --compact-surface-top: 31px; --compact-surface-width: 120px';
                shell.className = state;
                shell.innerHTML = '<div id="react-chat-window-drag-handle"><span class="react-chat-minimized-icon"></span></div>';
                for (const a of shell.getAnimations()) if (a.transitionProperty) a.finish();
                const css = getComputedStyle(shell);
                const box = shell.getBoundingClientRect();
                return { rect: [box.left, box.top, box.width, box.height],
                    min: [getComputedStyle(document.body).minHeight, css.minHeight],
                    handle: getComputedStyle(shell.firstElementChild).display,
                    webIcon: getComputedStyle(shell.querySelector('.react-chat-minimized-icon')).display };
            }""",
            {"state": state, "sameWindow": same_window},
        )

    for state in ("neko-e-collapsed", "neko-e-collapsed is-minimized", "neko-e-collapsed neko-e-wayland-self-ball-carrier"):
        ball = read(state)
        assert ball["rect"] == [0, 0, 320, 240], (state, ball)
        assert ball["min"] == ["0px", "0px"]
        assert ball["handle"] != "none"
        assert ball["webIcon"] == "none", "The old web icon must not cover the native ball"

    # The hosted yarn ball keeps the web layout, and a restored chat uses its saved position again.
    hosted = read("is-minimized", same_window=True)
    assert hosted["rect"][2:] == [58, 58]
    assert hosted["webIcon"] != "none"
    restored = read("")
    assert restored["rect"][:3] == [62, 31, 120]
    assert restored["handle"] == "none"
