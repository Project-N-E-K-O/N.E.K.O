import io
import json
import re
import socket
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

import uvicorn
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from playwright.sync_api import BrowserContext, Page, expect

from main_routers import theme_packages_router
from main_routers.system_router._shared import AUTOSTART_CSRF_TOKEN
from services.theme_packages import ThemePackage, ThemePackageStore

ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def _serve_app(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started
            yield origin
        finally:
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()


def test_theme_package_updates_chat_windows_on_selection_without_polling(page: Page, context: BrowserContext):
    origin = "http://neko.test"
    stylesheet = ""
    reads = []
    html = """
        <!doctype html><html lang="en"><head>
        <link rel="stylesheet" href="/chat.css">
        <link id="neko-theme-package" rel="stylesheet" href="/api/theme-packages/active.css">
        <script defer src="/theme-packages.js"></script>
        </head><body>
        <div class="chat-window">
          <header class="window-topbar">Chat</header>
          <div class="chat-body">
            <div class="message-list">
            <div class="message-bubble message-bubble-user">Hello</div>
            <div class="message-bubble message-bubble-assistant"><div class="message-block-markdown">
              <h2>Heading</h2><blockquote>Quote</blockquote>
              <p><a href="#example">Link</a> <code>inline()</code></p>
              <div class="message-code-block"><pre class="message-markdown-pre"><code>block()</code></pre></div>
              <table><tr><th><a href="#column">Header link</a></th></tr></table>
            </div></div>
            </div>
          </div>
          <div class="compact-chat-surface-frame" data-compact-chat-state="default">
            <div class="compact-chat-capsule-text">Compact preview</div>
          </div>
        </div>
        </body></html>
    """

    def serve(route):
        path = route.request.url.removeprefix(origin).split("?", 1)[0]
        if path == "/api/theme-packages/active.css":
            reads.append(route.request.url)
            route.fulfill(body=stylesheet, content_type="text/css")
        elif path == "/chat.css":
            route.fulfill(path=ROOT / "frontend/react-neko-chat/src/styles.css", content_type="text/css")
        elif path == "/theme-packages.js":
            route.fulfill(path=ROOT / "static/js/theme-packages.js", content_type="text/javascript")
        else:
            route.fulfill(body=html, content_type="text/html")

    context.route(f"{origin}/**", serve)
    page.clock.install()
    page.goto(origin)
    page.clock.fast_forward(60_000)
    assert len(reads) == 1
    native_fill = page.locator(".chat-body").evaluate("el => getComputedStyle(el).backgroundColor")
    page.evaluate("document.documentElement.style.setProperty('--neko-chat-opacity-factor', '0')")
    transparent = page.locator(".chat-body").evaluate("""el => {
        const canvas = document.createElement('canvas').getContext('2d');
        canvas.fillStyle = getComputedStyle(el).backgroundColor;
        canvas.fillRect(0, 0, 1, 1);
        return canvas.getImageData(0, 0, 1, 1).data[3] === 0;
    }""")
    assert transparent
    page.evaluate("document.documentElement.style.removeProperty('--neko-chat-opacity-factor')")

    sender = context.new_page()
    sender.goto(origin + "/settings/theme-packages")
    stylesheet = ThemePackage(
        info={}, images={},
        light={
            "--nts-chat-bg": "#112233",
            "--nts-user-bubble-bg": "#445566",
            "--nts-user-bubble-text": "#fff",
            "--nts-chat-blur": "blur(8px)",
            "--nts-chat-panel-bg": "#f4ecdc",
            "--nts-font-family": "Courier New, monospace",
            "--nts-font-size": "18px",
            "--nts-line-height": "1.5",
            "--nts-shadow": "0 6px 18px rgba(35, 58, 78, 0.25)",
            "--nts-panel-glow-color": "#3cabba",
            "--nts-panel-glow-strength": "0.5",
            "--nts-panel-glow-size": "20px",
        },
        dark={"--nts-chat-bg": "#fff", "--nts-ai-bubble-bg": "#fff", "--nts-ai-bubble-text": "#161616"},
    ).stylesheet()
    sender.evaluate("new BroadcastChannel('neko:theme-package').postMessage('selected')")
    expect(page.locator(".message-bubble-user")).to_have_css("color", "rgb(255, 255, 255)")
    expect(page.locator(".compact-chat-surface-frame")).to_have_css("backdrop-filter", "blur(8px)")
    expect(page.locator(".compact-chat-capsule-text")).to_have_css("color", "rgb(52, 83, 108)")
    expect(page.locator(".message-block-markdown")).to_have_css("font-family", '"Courier New", monospace')
    expect(page.locator(".message-block-markdown")).to_have_css("font-size", "18px")
    expect(page.locator(".message-block-markdown")).to_have_css("line-height", "27px")
    expect(page.locator(".message-list")).to_have_css("background-color", "color(srgb 0.956863 0.92549 0.862745)")
    expect(page.locator(".compact-chat-surface-frame")).to_have_css("box-shadow", "rgba(35, 58, 78, 0.25) 0px 6px 18px 0px")
    glow = page.locator(".message-list").evaluate("el => getComputedStyle(el).boxShadow")
    assert "20px" in glow and " / 0.5)" in glow
    assert "20px" in page.locator(".compact-chat-surface-frame").evaluate(
        "el => getComputedStyle(el, '::after').boxShadow"
    )
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    expect(page.locator(".message-list")).to_have_css("box-shadow", "none")
    assert page.locator(".message-block-markdown").evaluate("el => getComputedStyle(el).fontSize") != "18px"
    expect(page.locator(".message-bubble-user")).to_have_css("color", "rgb(216, 230, 255)")
    expect(page.locator(".compact-chat-capsule-text")).to_have_css("color", "rgb(22, 22, 22)")
    for selector in ("h2", "blockquote", "p a", "p code"):
        expect(page.locator(f".message-block-markdown {selector}")).to_have_css("color", "rgb(22, 22, 22)")
    expect(page.locator(".message-markdown-pre code")).to_have_css("color", "rgb(192, 204, 224)")
    expect(page.locator(".message-block-markdown th a")).to_have_css("color", "rgb(111, 168, 255)")
    expect(page.locator(".message-block-markdown p a")).to_have_css("text-decoration-line", "underline")

    stylesheet = ThemePackage(
        info={}, images={},
        light={"--nts-chat-opacity": "0"},
        dark={"--nts-chat-opacity": "0", "--nts-chat-bg": "#fff", "--nts-topbar-bg": "#fff"},
    ).stylesheet()
    page.evaluate("""() => {
        delete document.documentElement.dataset.theme;
        document.documentElement.style.setProperty('--neko-chat-opacity-factor', '0.6');
    }""")
    sender.evaluate("new BroadcastChannel('neko:theme-package').postMessage('selected')")
    expect(page.locator("html")).to_have_css("--neko-chat-opacity-factor", "0")
    for dark in (False, True):
        if dark:
            page.evaluate("document.documentElement.dataset.theme = 'dark'")
        visible_fills = page.evaluate(r"""() => {
            const ctx = document.createElement('canvas').getContext('2d');
            const targets = [
                ['.chat-body'], ['.window-topbar'], ['.compact-chat-surface-frame'],
                ['.compact-chat-surface-frame', '::before'], ['.compact-chat-surface-frame', '::after'],
            ];
            return targets.filter(([selector, pseudo]) => {
                const style = getComputedStyle(document.querySelector(selector), pseudo);
                const colors = [style.backgroundColor, ...(style.backgroundImage.match(/rgba?\([^)]*\)/g) ?? [])];
                return colors.some(color => {
                    ctx.clearRect(0, 0, 1, 1);
                    ctx.fillStyle = color;
                    ctx.fillRect(0, 0, 1, 1);
                    return ctx.getImageData(0, 0, 1, 1).data[3] > 0;
                });
            });
        }""")
        assert visible_fills == []

    stylesheet = ""
    page.evaluate("delete document.documentElement.dataset.theme")
    sender.evaluate("new BroadcastChannel('neko:theme-package').postMessage('selected')")
    expect(page.locator("html")).to_have_css("--neko-chat-opacity-factor", "0.6")
    page.evaluate("document.documentElement.style.removeProperty('--neko-chat-opacity-factor')")
    expect(page.locator(".chat-body")).to_have_css("background-color", native_fill)


@pytest.mark.parametrize(("format_version", "fail_first_list_request"), [
    (1, False), (1, True), (2, False), ("workshop", False),
])
def test_host_settings_preview_install_apply_and_reset(
    page: Page, tmp_path, monkeypatch, format_version, fail_first_list_request,
):
    monkeypatch.setattr(theme_packages_router, "_store", lambda: ThemePackageStore(tmp_path))
    templates = Jinja2Templates(directory=str(ROOT))
    monkeypatch.setattr(theme_packages_router, "get_templates", lambda: templates)
    app = FastAPI()
    app.include_router(theme_packages_router.router)
    fail_read = fail_first_list_request

    @app.middleware("http")
    async def maybe_fail_list(request: Request, call_next):
        nonlocal fail_read
        if fail_read and request.method == "GET" and request.url.path == "/api/theme-packages":
            fail_read = False
            return JSONResponse({"error": "failed"}, status_code=503)
        return await call_next(request)

    @app.get("/static/js/theme-packages-settings.js")
    def settings_script():
        return FileResponse(ROOT / "static/js/theme-packages-settings.js", media_type="text/javascript")

    @app.get("/static/{name}")
    def stub_script(name: str):
        return Response("", media_type="text/javascript")

    @app.get("/api/config/page_config")
    def page_config():
        return {"autostart_csrf_token": AUTOSTART_CSRF_TOKEN}

    @app.get("/chat-styles.css")
    def chat_styles():
        return FileResponse(ROOT / "frontend/react-neko-chat/src/styles.css", media_type="text/css")

    @app.get("/theme-chat-preview")
    def chat_preview():
        template_source = (ROOT / "templates/chat.html").read_text(encoding="utf-8")
        desktop_topbar = "\n".join(re.findall(
            r'[^\n]*body\.neko-electron-runtime #react-chat-window-shell[^\n]* \.window-topbar \{[^}]+\}',
            template_source,
        ))
        assert desktop_topbar.count(".window-topbar") == 2
        return Response(f"""
            <!doctype html><link rel="stylesheet" href="/chat-styles.css">
            <link rel="stylesheet" href="/api/theme-packages/active.css">
            <style>{desktop_topbar}</style>
            <body class="neko-electron-runtime">
            <div id="react-chat-window-shell" data-chat-surface-mode="full">
              <div class="chat-window"><header class="window-topbar"></header>
                <div class="chat-body"><div class="message-list">
                  <div class="message-bubble message-bubble-assistant">Theme bubble</div>
                </div></div>
                <button class="send-button-circle" id="full-send" type="submit"><img alt=""></button>
              </div>
            </div>
            <div class="composer-input-shell"><textarea class="composer-input" placeholder="Full"></textarea></div>
            <div class="compact-chat-surface-frame" data-compact-chat-state="input" data-compact-tool-toggle-visible="true">
              <textarea class="composer-input" placeholder="Compact"></textarea>
              <button class="send-button-circle" id="compact-send" type="submit"><img alt=""></button>
              <button class="send-button-circle" id="compact-tools" type="button"><img alt=""></button>
            </div>
        """, media_type="text/html")

    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        if format_version != "workshop":
            archive.writestr("manifest.json", json.dumps({
                "format_version": format_version, "id": "local-test", "name": "Local test",
                "author": "Neko", "version": "1.0.0", "description": "",
            }))
        if format_version == 1:
            archive.writestr("theme.json", json.dumps({
                "vars": {"--nts-chat-bg": "#112233", "--nts-panel-glow-pulse": "0.5"}, "dark_vars": {},
            }))
        elif format_version == 2:
            archive.writestr("assets/neko/ui/chat.json", '{"light":{"background":"#112233","future":"ignored"}}')
            archive.writestr("assets/neko/ui/composer.json", json.dumps({
                "light": {"background": "#336699", "border": "#224466", "text": "#112233", "placeholder": "#fff"},
            }))
        else:
            gradient = {"angle": 135, "stops": [["#112233", 0], ["#445566", 1]]}
            archive.writestr("theme.json", json.dumps({
                "schema_version": 1, "name": "Local test", "dark": {},
                "light": {
                    "surface": "#112233", "gradients": {"surface": gradient, "panel": gradient},
                    "chrome": {
                        "surfaces": {
                            "composer": {"bg": "#336699", "text": "#112233"},
                            "send": {"bg": "#224466", "text": "#fff"},
                            "topbar": {"bg": "#224466"},
                        },
                        "radii": {"window": 20, "panel": 24, "control": 12},
                        "borders": {"assistant_bubble": {"color": "#112233", "width": 2}},
                    },
                },
                "material": {"preset": "liquid", "quality": "high"},
            }))

    with _serve_app(app) as origin:
        api = origin + "/api/theme-packages"
        page.goto(origin + "/settings/theme-packages")
        retry = page.locator("#theme-retry")
        if fail_first_list_request:
            expect(retry).to_be_visible()
            expect(page.locator("#theme-selection")).to_be_disabled()
            expect(page.locator("#theme-apply")).to_be_disabled()
            retry.click()
        expect(page.locator("#theme-selection")).to_be_enabled()
        expect(page.locator("#theme-apply")).to_be_enabled()
        expect(retry).to_be_hidden()
        filename = "theme.neko-theme" if format_version == "workshop" else "theme.zip"
        with page.expect_response("**/api/theme-packages/preview") as result:
            page.locator("#theme-file").set_input_files({
                "name": filename, "mimeType": "application/octet-stream", "buffer": data.getvalue(),
            })
        assert result.value.ok, (
            result.value.status, result.value.text(), result.value.request.header_value("sec-fetch-site"),
        )
        expect(page.locator("#theme-preview-name")).to_have_text("Local test")
        assert result.value.json()["ignored_fields"] == 1
        expect(page.locator("#theme-preview-compatibility")).to_be_visible()
        assert page.request.get(api).json() == {"packages": [], "active": None}
        page.locator("#theme-install").click()
        label = "Local test" if format_version == "workshop" else "Local test · Neko"
        expect(page.locator("#theme-selection option").last).to_have_text(label)
        assert page.request.get(api + "/active.css").text() == ""
        page.locator("#theme-apply").click()
        expect(page.locator("#theme-status")).to_have_text("applied")
        assert "#112233" in page.request.get(api + "/active.css").text()
        if format_version == 2:
            chat = page.context.new_page()
            chat.goto(origin + "/theme-chat-preview")
            full_input = chat.get_by_placeholder("Full")
            compact_input = chat.get_by_placeholder("Compact")
            full_shell = chat.locator(".composer-input-shell")
            compact_shell = chat.locator(".compact-chat-surface-frame")
            expect(full_shell).to_have_css("background-color", "color(srgb 0.2 0.4 0.6)")
            expect(full_shell).to_have_css("border-top-color", "rgb(34, 68, 102)")
            expect(compact_shell).to_have_css("border-top-color", "color(srgb 0.133333 0.266667 0.4)")
            assert compact_shell.evaluate(
                "el => getComputedStyle(el, '::before').backgroundColor"
            ) == "color(srgb 0.2 0.4 0.6)"
            for field in (full_input, compact_input):
                expect(field).to_have_css("color", "rgb(17, 34, 51)")
                assert field.evaluate("el => getComputedStyle(el, '::placeholder').color") == "rgb(255, 255, 255)"
            chat.evaluate("document.documentElement.style.setProperty('--neko-chat-opacity-factor', '0')")
            assert compact_shell.evaluate("""el => {
                const ctx = document.createElement('canvas').getContext('2d');
                ctx.fillStyle = getComputedStyle(el).borderTopColor;
                ctx.fillRect(0, 0, 1, 1);
                return ctx.getImageData(0, 0, 1, 1).data[3];
            }""") == 0
            chat.evaluate("document.documentElement.dataset.theme = 'dark'")
            expect(full_input).to_have_css("color", "rgb(232, 234, 237)")
            expect(compact_input).to_have_css("color", "rgb(233, 244, 255)")
            chat.close()
        elif format_version == "workshop":
            chat = page.context.new_page()
            chat.goto(origin + "/theme-chat-preview")
            assert "linear-gradient(135deg" in chat.locator(".chat-body").evaluate(
                "el => getComputedStyle(el).backgroundImage"
            )
            assert "linear-gradient(135deg" in chat.locator(".message-list").evaluate(
                "el => getComputedStyle(el).backgroundImage"
            )
            expect(chat.locator(".composer-input-shell")).to_have_css("background-color", "color(srgb 0.2 0.4 0.6)")
            expect(chat.locator(".window-topbar")).to_have_css("background-color", "color(srgb 0.133333 0.266667 0.4)")
            for selector, radius in [(".chat-window", "20px"), (".message-list", "24px"), (".composer-input-shell", "12px")]:
                expect(chat.locator(selector)).to_have_css("border-top-left-radius", radius)
            bubble = chat.locator(".message-bubble")
            assert "rgb(17, 34, 51) 0px 0px 0px 2px inset" in bubble.evaluate("el => getComputedStyle(el).boxShadow")
            expect(bubble).to_have_css("border-top-width", "0px")
            for selector in ("#full-send", "#compact-send"):
                button = chat.locator(selector)
                expect(button).to_have_css("background-color", "rgb(34, 68, 102)")
                expect(button.locator("img")).to_be_hidden()
                assert button.evaluate("el => getComputedStyle(el, '::after').backgroundColor") == "rgb(255, 255, 255)"
            expect(chat.locator("#compact-tools")).to_have_css("background-color", "rgba(0, 0, 0, 0)")
            chat.evaluate("document.documentElement.dataset.theme = 'dark'")
            expect(chat.locator(".window-topbar")).to_have_css("background-color", "rgba(50, 50, 72, 0.35)")
            expect(chat.locator("#compact-send img")).to_have_css("display", "block")
            chat.close()
        page.locator("#theme-selection").select_option("")
        page.locator("#theme-apply").click()
        expect(page.locator("#theme-status")).to_have_text("applied")
        assert page.request.get(api + "/active.css").text() == ""
