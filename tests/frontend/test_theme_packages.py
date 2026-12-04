import hashlib
import io
import json
import re
import socket
import threading
import time
import zipfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

import uvicorn
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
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
        <link rel="stylesheet" href="/host.css">
        <link rel="stylesheet" href="/chat.css">
        <link id="neko-theme-package" rel="stylesheet" href="/api/theme-packages/active.css">
        <script defer src="/theme-packages.js"></script>
        </head><body>
        <div class="chat-window">
          <header class="window-topbar">Chat</header>
          <div class="chat-body">
            <div class="message-list">
            <div class="message-bubble message-bubble-user">Hello</div>
            <div id="react-chat-window-root"><div class="message-bubble message-bubble-tool">Tool message</div></div>
            <div class="message-bubble message-bubble-assistant"><div class="message-block-markdown">
              <h2>Heading</h2><blockquote>Quote</blockquote>
              <p><a href="#example">Link</a> <code>inline()</code></p>
              <div class="message-code-block">
                <div class="message-code-header"><span class="message-code-language">Python</span></div>
                <pre class="message-markdown-pre"><code>block()</code></pre>
              </div>
              <table><tr><th>Header</th><th><a href="#column">Header link</a></th></tr></table>
            </div></div>
            </div>
          </div>
          <div class="compact-chat-surface-frame" data-compact-chat-state="default">
            <div class="compact-chat-capsule-text">Compact preview</div>
          </div>
          <button class="composer-tool-btn composer-overflow-btn">More tools</button>
          <div class="composer-overflow-popover"><button class="composer-tool-btn">Translate</button></div>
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
        elif path == "/host.css":
            route.fulfill(path=ROOT / "static/css/index.css", content_type="text/css")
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
    tool_bubble = page.locator(".message-bubble-tool")
    expect(tool_bubble).to_have_css("color", "rgb(53, 37, 87)")
    native_tool_fill = tool_bubble.evaluate("el => getComputedStyle(el).backgroundImage")
    overflow_trigger = page.get_by_role("button", name="More tools")
    expect(overflow_trigger).to_have_css("color", "rgb(74, 100, 120)")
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
            "--nts-popover-bg": "#111",
            "--nts-popover-text": "#fff",
            "--nts-text-gradient": "linear-gradient(90deg, #f00, #00f)",
            "--nts-tool-bubble-bg": "#234567",
            "--nts-tool-bubble-text": "#fff",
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
        dark={
            "--nts-chat-bg": "#fff",
            "--nts-ai-bubble-bg": "#fff",
            "--nts-ai-bubble-text": "#161616",
            "--nts-tool-bubble-bg": "#eee",
            "--nts-tool-bubble-text": "#123456",
        },
    ).stylesheet()
    sender.evaluate("new BroadcastChannel('neko:theme-package').postMessage('selected')")
    expect(page.locator(".message-bubble-user")).to_have_css("color", "rgb(255, 255, 255)")
    expect(overflow_trigger).to_have_css("color", "rgb(74, 100, 120)")
    expect(page.get_by_role("button", name="Translate")).to_have_css("color", "rgb(255, 255, 255)")
    expect(tool_bubble).to_have_css("background", re.compile(r"rgb\(35, 69, 103\)"))
    expect(tool_bubble).to_have_css("color", "rgb(255, 255, 255)")
    expect(page.locator(".message-block-markdown")).to_have_css("-webkit-text-fill-color", "rgba(0, 0, 0, 0)")
    for label in (page.get_by_role("columnheader", name="Header", exact=True), page.get_by_text("Python")):
        assert label.evaluate("el => getComputedStyle(el).webkitTextFillColor === getComputedStyle(el).color")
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
    expect(tool_bubble).to_have_css("background", re.compile(r"rgb\(238, 238, 238\)"))
    expect(tool_bubble).to_have_css("color", "rgb(18, 52, 86)")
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
    expect(tool_bubble).to_have_css("background-image", native_tool_fill)
    expect(tool_bubble).to_have_css("color", "rgb(53, 37, 87)")
    page.evaluate("document.documentElement.style.removeProperty('--neko-chat-opacity-factor')")
    expect(page.locator(".chat-body")).to_have_css("background-color", native_fill)


@pytest.mark.parametrize(("background", "theme_opacity", "expected_alphas"), [
    ("#112233", None, (0, 255, 255)),
    ("#112233", "0.5", (128, 128, 128)),
    ("rgba(17, 34, 51, 0.4)", None, (0, 102, 204)),
])
def test_themed_backgrounds_use_effective_chat_opacity(page: Page, background, theme_opacity, expected_alphas):
    colors = {"--nts-chat-bg": background, "--nts-topbar-bg": background}
    if theme_opacity is not None:
        colors["--nts-chat-opacity"] = theme_opacity
    stylesheet = ThemePackage(info={}, images={}, light=colors, dark=colors).stylesheet()
    page.set_content("""
        <html>
          <div class="chat-window">
            <header class="window-topbar">Chat</header>
            <div class="chat-body"></div>
            <div class="compact-chat-surface-frame" data-compact-chat-state="default"></div>
          </div>
        </html>
    """)
    page.add_style_tag(path=ROOT / "frontend/react-neko-chat/src/styles.css")
    page.add_style_tag(content=stylesheet)
    page.add_script_tag(path=ROOT / "static/theme-manager.js")
    measure_alphas = """() => {
        const ctx = document.createElement('canvas').getContext('2d');
        return [
            ['.chat-body'], ['.window-topbar'], ['.compact-chat-surface-frame', '::before'],
        ].map(([selector, pseudo]) => {
            ctx.clearRect(0, 0, 1, 1);
            ctx.fillStyle = getComputedStyle(document.querySelector(selector), pseudo).backgroundColor;
            ctx.fillRect(0, 0, 1, 1);
            return ctx.getImageData(0, 0, 1, 1).data[3];
        });
    }"""
    for mode in ("light", "dark"):
        page.evaluate("mode => document.documentElement.dataset.theme = mode", mode)
        for value, expected_alpha in zip((0, 50, 100), expected_alphas, strict=True):
            page.evaluate("value => window.NekoUiOpacityPreferences.set('chat', value)", value)
            assert page.evaluate(measure_alphas) == [expected_alpha] * 3


@pytest.fixture
def theme_settings_app(tmp_path, monkeypatch):
    store = ThemePackageStore(tmp_path)
    monkeypatch.setattr(theme_packages_router, "_store", lambda: store)
    templates = Jinja2Templates(directory=str(ROOT))
    monkeypatch.setattr(theme_packages_router, "get_templates", lambda: templates)
    app = FastAPI()
    app.include_router(theme_packages_router.router)
    app.mount("/static/js", StaticFiles(directory=ROOT / "static/js"))
    app.mount("/static/css", StaticFiles(directory=ROOT / "static/css"))
    app.mount("/static/icons", StaticFiles(directory=ROOT / "static/icons"))

    @app.get("/static/{name}")
    def stub_script(name: str):
        return Response("", media_type="text/javascript")

    @app.get("/api/config/page_config")
    def page_config():
        return {"autostart_csrf_token": AUTOSTART_CSRF_TOKEN}

    return app, store


def _install_visible_test_theme(store: ThemePackageStore) -> str:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("manifest.json", json.dumps({
            "format_version": 1, "id": "liquid-glass-test", "name": "Liquid Glass Test",
            "version": "1.0.0", "author": "", "description": "",
        }))
        archive.writestr("theme.json", json.dumps({
            "vars": {"--nts-accent": "#112233"}, "dark_vars": {},
        }))
    package = data.getvalue()
    digest = hashlib.sha256(package).hexdigest()
    store.install(package, digest)
    return digest


@pytest.mark.parametrize("use_broadcast_channel", [True, False], ids=["broadcast", "storage"])
def test_theme_settings_sync_active_state_without_discarding_pending_changes(
    page: Page, context: BrowserContext, theme_settings_app, use_broadcast_channel,
):
    app, store = theme_settings_app
    digests = []
    for name in ("First", "Second"):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("manifest.json", json.dumps({
                "format_version": 1, "id": name.lower(), "name": name, "version": "1.0.0",
                "author": "", "description": "",
            }))
            archive.writestr("theme.json", json.dumps({"vars": {"--nts-accent": "#112233"}, "dark_vars": {}}))
        package = data.getvalue()
        digest = hashlib.sha256(package).hexdigest()
        store.install(package, digest)
        digests.append(digest)
    first, second = digests
    if not use_broadcast_channel:
        context.add_init_script("window.BroadcastChannel = undefined")

    with _serve_app(app) as origin:
        settings_url = origin + "/settings/theme-packages"
        page.goto(settings_url)
        peer = context.new_page()
        peer.goto(settings_url)
        selection = page.locator("#theme-selection")
        active_name = page.locator("#theme-active-name")
        effects = page.locator("#theme-effects")
        apply = page.locator("#theme-apply")
        expect(selection).to_be_enabled()
        peer.locator("#theme-selection").select_option(first)
        peer.locator("#theme-effects-label").click()
        peer.locator("#theme-apply").click()
        expect(active_name).to_have_text("First")
        expect(selection).to_have_value(first)
        expect(effects).to_be_checked()
        expect(apply).to_be_disabled()

        page.locator("#theme-effects-label").click()
        expect(effects).not_to_be_checked()
        held_requests = []
        page.route("**/api/theme-packages/preview", lambda route: held_requests.append(route))
        with page.expect_request("**/api/theme-packages/preview"):
            page.locator("#theme-file").set_input_files({
                "name": "second.zip", "mimeType": "application/zip", "buffer": package,
            })
        expect(page.locator("#theme-file")).to_be_disabled()
        page.evaluate("""broadcast => {
            const mark = () => { document.body.dataset.peerChanged = 'true'; };
            if (broadcast) {
                const observer = new BroadcastChannel('neko:theme-package');
                observer.addEventListener('message', () => { mark(); observer.close(); });
            } else {
                window.addEventListener('storage', event => {
                    if (event.key === 'neko:theme-package') mark();
                });
            }
        }""", use_broadcast_channel)
        peer.locator("#theme-selection").select_option(second)
        peer.locator("#theme-effects-label").click()
        peer.locator("#theme-apply").click()
        expect(page.locator("body")).to_have_attribute("data-peer-changed", "true")
        assert len(held_requests) == 1
        held_requests.pop().continue_()
        expect(active_name).to_have_text("Second")
        expect(page.locator("#theme-preview")).to_be_visible()
        expect(selection).to_have_value(first)
        expect(effects).not_to_be_checked()
        expect(page.locator("#theme-pending")).to_be_visible()
        expect(apply).to_be_enabled()

        apply.click()
        expect(peer.locator("#theme-active-name")).to_have_text("First")
        expect(peer.locator("#theme-selection")).to_have_value(first)
        expect(peer.locator("#theme-effects")).not_to_be_checked()
        expect(peer.locator("#theme-apply")).to_be_disabled()
        peer.close()


@pytest.mark.parametrize("use_broadcast_channel", [True, False], ids=["broadcast", "storage"])
def test_liquid_glass_settings_sync_windows_and_persist(
    page: Page, context: BrowserContext, theme_settings_app, use_broadcast_channel,
):
    app, store = theme_settings_app
    _install_visible_test_theme(store)
    if not use_broadcast_channel:
        context.add_init_script("window.BroadcastChannel = undefined")
    with _serve_app(app) as origin:
        page.goto(origin + "/settings/theme-packages")
        peer = context.new_page()
        peer.goto(origin + "/settings/theme-packages")
        toggle = page.locator("#theme-liquid-glass")
        peer_toggle = peer.locator("#theme-liquid-glass")
        expect(toggle).to_be_checked()
        expect(peer_toggle).to_be_checked()
        try:
            with page.expect_response(
                lambda response: response.url.endswith('/api/theme-packages/webgl')
                and response.request.method == 'PUT',
            ) as saved:
                page.locator("#theme-liquid-glass-label").click()
            assert saved.value.status == 204
            expect(toggle).not_to_be_checked()
            expect(peer_toggle).not_to_be_checked()
            assert page.request.get(origin + "/api/theme-packages/webgl").json() == {
                "webgl_enabled": False, "webgl_configured": True,
            }
            with peer.expect_response(
                lambda response: response.url.endswith('/api/theme-packages/webgl')
                and response.request.method == 'PUT',
            ) as saved:
                peer.locator("#theme-liquid-glass-label").click()
            assert saved.value.status == 204
            expect(toggle).to_be_checked()
            expect(peer_toggle).to_be_checked()
            assert page.request.get(origin + "/api/theme-packages/webgl").json() == {
                "webgl_enabled": True, "webgl_configured": True,
            }
            with page.expect_response(
                lambda response: response.url.endswith('/api/theme-packages/webgl')
                and response.request.method == 'PUT',
            ):
                page.locator("#theme-liquid-glass-label").click()
            page.reload()
            expect(toggle).not_to_be_checked()
        finally:
            peer.close()
            page.close()


def test_liquid_glass_serializes_rapid_toggles_and_persists_latest(
    page: Page, theme_settings_app,
):
    app, store = theme_settings_app
    _install_visible_test_theme(store)
    held = []
    put_count = 0

    def hold_first_put(route):
        nonlocal put_count
        if route.request.method == "PUT":
            put_count += 1
            if put_count == 1:
                held.append(route)
                return
        route.continue_()

    page.route("**/api/theme-packages/webgl", hold_first_put)
    with _serve_app(app) as origin:
        try:
            page.goto(origin + "/settings/theme-packages")
            toggle = page.locator("#theme-liquid-glass")
            expect(toggle).to_be_checked()
            with page.expect_request(
                lambda request: request.url.endswith('/api/theme-packages/webgl')
                and request.method == 'PUT',
            ):
                page.locator("#theme-liquid-glass-label").click()
            page.wait_for_timeout(100)
            assert held
            page.locator("#theme-liquid-glass-label").click()
            page.locator("#theme-liquid-glass-label").click()
            expect(toggle).not_to_be_checked()
            held[0].continue_()
            page.wait_for_timeout(500)
            assert put_count == 2
            assert page.request.get(origin + "/api/theme-packages/webgl").json() == {
                "webgl_enabled": False, "webgl_configured": True,
            }
        finally:
            page.close()


def test_liquid_glass_migrates_existing_local_opt_out(page: Page, context: BrowserContext, theme_settings_app):
    app, store = theme_settings_app
    _install_visible_test_theme(store)
    context.add_init_script("localStorage.setItem('neko.liquidGlass.webgl', '0')")
    with _serve_app(app) as origin:
        try:
            with page.expect_response(
                lambda response: response.url.split('?', 1)[0].endswith('/api/theme-packages/webgl')
                and response.request.method == 'PUT',
            ) as saved:
                page.goto(origin + "/settings/theme-packages")
            assert saved.value.status == 204
            assert 'only_if_unconfigured=1' in saved.value.url
            expect(page.locator("#theme-liquid-glass")).not_to_be_checked()
            assert page.request.get(origin + "/api/theme-packages/webgl").json() == {
                "webgl_enabled": False, "webgl_configured": True,
            }
            page.reload()
            expect(page.locator("#theme-liquid-glass")).not_to_be_checked()
        finally:
            page.close()


def test_liquid_glass_settings_ignores_get_older_than_sse(page: Page, theme_settings_app):
    app, store = theme_settings_app
    _install_visible_test_theme(store)
    store.set_webgl_enabled(False)
    page.add_init_script("window.electronShell = {openExternal: async () => {}};")
    pending_gets = []

    def hold_get(route):
        if route.request.method == "GET":
            pending_gets.append(route)
        else:
            route.continue_()

    page.route("**/api/theme-packages/webgl", hold_get)
    with _serve_app(app) as origin:
        try:
            with page.expect_request(
                lambda request: request.url.endswith('/api/theme-packages/webgl')
                and request.method == 'GET',
            ):
                page.goto(origin + "/settings/theme-packages", wait_until="domcontentloaded")
            page.wait_for_timeout(100)
            assert pending_gets
            page.evaluate("""() => {
                window.__webglSeen = [];
                const source = new EventSource('/api/theme-packages/changes');
                source.addEventListener('webgl', event => {
                    window.__webglSeen.push(JSON.parse(event.data));
                    source.close();
                });
            }""")
            page.wait_for_function("window.__webglSeen.length === 1")
            expect(page.locator("#theme-liquid-glass")).not_to_be_checked()
            pending_gets[0].fulfill(
                status=200, content_type="application/json",
                body='{"webgl_enabled": true, "webgl_configured": true}',
            )
            page.wait_for_timeout(100)
            expect(page.locator("#theme-liquid-glass")).not_to_be_checked()
        finally:
            page.close()


def test_liquid_glass_sse_syncs_isolated_chat_partitions_and_restart(page: Page, theme_settings_chat_app):
    app, store = theme_settings_chat_app
    _install_visible_test_theme(store)
    listen = """() => {
        window.__liquidGlassEvents = [];
        window.__liquidGlassSource = new EventSource('/api/theme-packages/changes');
        window.__liquidGlassSource.addEventListener('webgl', event => {
            window.__liquidGlassEvents.push(JSON.parse(event.data));
        });
    }"""
    with _serve_app(app) as origin, ExitStack() as cleanup:
        cleanup.callback(page.close)
        page.goto(origin + "/settings/theme-packages")
        isolated = page.context.browser.new_context()
        cleanup.callback(isolated.close)
        chat = isolated.new_page()
        chat.goto(origin + "/chat_full")
        chat.evaluate(listen)
        chat.wait_for_function("window.__liquidGlassEvents.length === 1")
        assert chat.evaluate("window.__liquidGlassEvents[0]") == {
            "webgl_enabled": True, "webgl_configured": False,
        }
        assert chat.evaluate("localStorage.getItem('neko.liquidGlass.webgl')") is None

        page.locator("#theme-liquid-glass-label").click()
        chat.wait_for_function(
            "window.__liquidGlassEvents.at(-1)?.webgl_enabled === false",
        )
        assert page.request.get(origin + "/api/theme-packages/webgl").json() == {
            "webgl_enabled": False, "webgl_configured": True,
        }
        # BroadcastChannel/localStorage did not cross into this isolated context.
        assert chat.evaluate("localStorage.getItem('neko.liquidGlass.webgl')") is None
        isolated.close()

        restarted = page.context.browser.new_context()
        cleanup.callback(restarted.close)
        fresh_chat = restarted.new_page()
        fresh_chat.goto(origin + "/chat_full")
        fresh_chat.evaluate(listen)
        fresh_chat.wait_for_function("window.__liquidGlassEvents.length === 1")
        assert fresh_chat.evaluate("window.__liquidGlassEvents[0]") == {
            "webgl_enabled": False, "webgl_configured": True,
        }
        page.locator("#theme-liquid-glass-label").click()
        fresh_chat.wait_for_function(
            "window.__liquidGlassEvents.at(-1)?.webgl_enabled === true",
        )


@pytest.fixture
def theme_settings_chat_app(theme_settings_app):
    app, _ = theme_settings_app

    @app.get("/chat-styles.css")
    def chat_styles():
        return FileResponse(ROOT / "frontend/react-neko-chat/src/styles.css", media_type="text/css")

    @app.get("/theme-chat-preview")
    @app.get("/chat_full")
    def chat_preview():
        template_source = (ROOT / "templates/chat.html").read_text(encoding="utf-8")
        desktop_topbar = "\n".join(re.findall(
            r'[^\n]*body\.neko-electron-runtime #react-chat-window-shell[^\n]* \.window-topbar \{[^}]+\}',
            template_source,
        ))
        assert desktop_topbar.count(".window-topbar") == 2
        placeholder_rule = re.search(r'(?m)^\s*\.composer-input::placeholder \{[^}]+\}', template_source)
        assert placeholder_rule
        return Response(f"""
            <!doctype html><link rel="stylesheet" href="/chat-styles.css">
            <link id="neko-theme-package" rel="stylesheet" href="/api/theme-packages/active.css">
            <script defer src="/static/js/theme-packages.js"></script>
            <style>{desktop_topbar}{placeholder_rule.group(0)}</style>
            <body class="neko-electron-runtime">
            <div id="react-chat-window-shell" data-chat-surface-mode="full">
              <div class="chat-window"><header class="window-topbar"></header>
                <div class="chat-body"><div class="message-list-shell"><div class="message-list">
                  <div class="message-bubble message-bubble-assistant">Theme bubble</div>
                  <div class="message-bubble message-bubble-user">User bubble</div>
                  <div class="message-code-block"><pre class="message-markdown-pre">Code</pre></div>
                  <div class="message-block-status tone-warning">Status</div>
                  <div class="proactive-recommendation proactive-recommendation-card">Recommendation</div>
                </div></div></div>
                <button class="send-button-circle" id="full-send" type="submit"><img src="/static/icons/send_new_icon.png" alt=""></button>
              </div>
            </div>
            <div class="composer-input-shell"><textarea class="composer-input" placeholder="Full"></textarea></div>
            <button class="composer-tool-btn composer-overflow-btn">Tools</button>
            <div class="composer-overflow-popover">Menu</div>
            <div class="compact-chat-surface-frame" data-compact-chat-state="input" data-compact-tool-toggle-visible="true">
              <textarea class="composer-input" placeholder="Compact"></textarea>
              <button class="send-button-circle" id="compact-send" type="submit"><img alt=""></button>
              <button class="send-button-circle" id="compact-tools" type="button"><img alt=""></button>
            </div>
            <div class="compact-export-history-scroll">Compact history</div>
        """, media_type="text/html")

    return theme_settings_app


@pytest.mark.parametrize("composer_bg", ["#222", None], ids=["themed-composer", "native-full-composer"])
def test_workshop_import_pairs_input_foreground_with_its_surface(page: Page, theme_settings_chat_app, composer_bg):
    app, store = theme_settings_chat_app
    light = {"surface": "#112233", "text": "#fff"}
    if composer_bg is not None:
        light["chrome"] = {"surfaces": {"composer": {"bg": composer_bg}}}
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("theme.json", json.dumps({
            "schema_version": 1, "name": "Workshop input contrast", "light": light, "dark": {},
        }))
    package = data.getvalue()
    digest = hashlib.sha256(package).hexdigest()
    store.install(package, digest)
    store.set_active_package(digest)

    with _serve_app(app) as origin:
        page.goto(origin + "/theme-chat-preview")
        expect(page.get_by_placeholder("Compact")).to_have_css("color", "rgb(255, 255, 255)")
        if composer_bg is None:
            expect(page.get_by_placeholder("Full")).to_have_css("color", "rgb(31, 35, 41)")
            expect(page.locator(".composer-input-shell")).to_have_css("background-color", "rgba(255, 255, 255, 0.91)")
            compact_fill = "color(srgb 0.0666667 0.133333 0.2)"
        else:
            expect(page.get_by_placeholder("Full")).to_have_css("color", "rgb(255, 255, 255)")
            compact_fill = "color(srgb 0.133333 0.133333 0.133333)"
            expect(page.locator(".composer-input-shell")).to_have_css("background-color", compact_fill)
        assert page.locator(".compact-chat-surface-frame").evaluate(
            "el => getComputedStyle(el, '::before').backgroundColor"
        ) == compact_fill


@pytest.mark.parametrize(("format_version", "fail_list_at"), [
    (1, None), (1, "initial"), (1, "after_install"), (2, None), ("workshop", None),
])
def test_host_settings_preview_install_apply_and_reset(
    page: Page, theme_settings_chat_app, format_version, fail_list_at,
):
    app, _ = theme_settings_chat_app
    fail_read = fail_list_at == "initial"
    installs = 0

    @app.middleware("http")
    async def maybe_fail_list(request: Request, call_next):
        nonlocal fail_read, installs
        if fail_read and request.method == "GET" and request.url.path == "/api/theme-packages":
            fail_read = False
            return JSONResponse({"error": "failed"}, status_code=503)
        response = await call_next(request)
        if request.method == "POST" and request.url.path == "/api/theme-packages/install":
            installs += 1
            fail_read = fail_list_at == "after_install" and response.status_code == 200
        return response

    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        if format_version != "workshop":
            archive.writestr("manifest.json", json.dumps({
                "format_version": format_version, "id": "local-test", "name": "Local test",
                "author": "Neko", "version": "1.0.0", "description": "",
            }))
        if format_version == 1:
            archive.writestr("theme.json", json.dumps({
                "vars": {"--nts-accent": "#112233", "--nts-future-veil": "1"},
                "dark_vars": {"--nts-accent": "#dd7700"},
            }))
        elif format_version == 2:
            archive.writestr("assets/neko/ui/chat.json", json.dumps({"light": {
                "background": "#112233", "glow_color": "#fff", "corner_style": "continuous", "top_fade": "0",
                "future": "ignored",
            }}))
            archive.writestr("assets/neko/ui/composer.json", json.dumps({
                "light": {"background": "#336699", "border": "#224466", "text": "#112233", "placeholder": "#fff"},
                "dark": {"placeholder": "#ffeebb"},
            }))
            for component, fields in {
                "send": {"background": "#37b79c", "text": "#113355"},
                "user-bubble": {"background": "#d88962"},
                "tool-button": {"background": "#224466", "hover": "#336699", "text": "#ffffff"},
                "code": {"background": "#224466", "text": "#ffffff"},
                "status": {"background": "#336699", "text": "#ffffff"},
                "panel": {"border": "#224466", "border_width": "2px"},
                "popover": {"background": "#224466", "text": "#ffffff", "border": "#336699", "radius": "15px"},
                "recommendation": {"background": "#224466", "text": "#ffffff", "border": "#336699", "radius": "15px"},
                "glass": {
                    "filter": "blur(8px) saturate(150%)", "glow_pulse": "0.5", "glow_period": "3s",
                    "corner_glow": "0.5", "edge_gradient": "0.5", "sheen": "0.5", "inner_glow": "0.5",
                    "lens": "0.5", "thickness": "0.5", "dispersion": "0.5",
                    "panel_blur": "blur(4px)", "bubble_filter": "blur(6px)", "sweep": "0.5",
                    "noise": "0.5", "specular": "0.5", "ambient": "0.5", "caustic": "0.5",
                },
            }.items():
                archive.writestr(f"assets/neko/ui/{component}.json", json.dumps({"light": fields}))
        else:
            gradient = {"angle": 135, "stops": [["#112233", 0], ["#445566", 1]]}
            archive.writestr("theme.json", json.dumps({
                "schema_version": 1, "name": "Local test",
                "dark": {"surface": "#ddd", "text": "#112233"},
                "light": {
                    "surface": "#112233", "text": "#fff", "gradients": {"surface": gradient, "panel": gradient},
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

    with _serve_app(app) as origin, ExitStack() as cleanup:
        api = origin + "/api/theme-packages"
        page.goto(origin + "/settings/theme-packages")
        for path in ("/static/i18n-i18next.js", "/static/js/theme-packages-settings.js"):
            script = page.locator(f'script[src^="{path}"]')
            expect(script).to_have_attribute("src", re.compile(r"\?v=[^&]+$"))
        retry = page.locator("#theme-retry")
        if fail_list_at == "initial":
            expect(retry).to_be_visible()
            expect(page.locator("#theme-selection")).to_be_disabled()
            expect(page.locator("#theme-apply")).to_be_disabled()
            retry.click()
        expect(page.locator("#theme-selection")).to_be_enabled()
        expect(page.locator("#theme-apply")).to_be_disabled()
        expect(page.locator("#theme-controls")).to_be_hidden()
        expect(page.locator("#theme-active-name")).to_have_text("default")
        expect(retry).to_be_hidden()
        filename = "theme.neko-theme" if format_version == "workshop" else "theme.zip"
        package_file = {"name": filename, "mimeType": "application/octet-stream", "buffer": data.getvalue()}
        file_input = page.locator("#theme-file")
        with page.expect_response("**/api/theme-packages/preview") as result:
            file_input.set_input_files(package_file)
        assert result.value.ok, (
            result.value.status, result.value.text(), result.value.request.header_value("sec-fetch-site"),
        )
        expect(page.locator("#theme-preview-name")).to_have_text("Local test")
        assert result.value.json()["ignored_fields"] == 1
        expect(page.locator("#theme-preview-compatibility")).to_be_visible()
        assert page.request.get(api).json() == {"packages": [], "active": None, "effects_enabled": False}
        preview_defaults = {}
        if format_version == 1:
            assert result.value.json()["preview"] == [{"--nts-accent": "#112233"}, {"--nts-accent": "#dd7700"}]
            for mode in ("light", "dark"):
                sample = page.locator(f"#theme-preview-{mode}")
                send = sample.locator(".sample-send")
                expect(send.locator("img")).to_be_visible()
                preview_defaults[mode] = sample.evaluate("""el => {
                    const send = el.querySelector('.sample-send');
                    const bubble = el.querySelector('.sample-message');
                    return [getComputedStyle(send).backgroundColor, send.querySelector('img').src,
                        getComputedStyle(bubble).backgroundImage.replace(/^(none, )+/, '')];
                }""")
        if format_version == 2:
            light_sample = page.locator("#theme-preview-light")
            assert light_sample.evaluate("el => el.style.getPropertyValue('--nts-chat-bg')") == "#112233"
            send = light_sample.locator(".sample-send")
            expect(send).to_have_css("background-color", "rgb(55, 183, 156)")
            expect(send.locator("img")).to_be_hidden()
            assert send.evaluate("el => getComputedStyle(el, '::after').backgroundColor") == "rgb(17, 51, 85)"
            expect(light_sample.locator(".sample-message")).to_have_css("background-color", "rgb(216, 137, 98)")
            expect(page.locator("#theme-preview-dark")).to_be_hidden()
            install = page.locator("#theme-install")
            install.hover()
            expect(install).to_have_css("background-color", "rgb(6, 107, 157)")
            expect(install).to_have_css("color", "rgb(255, 255, 255)")
            page.evaluate("document.documentElement.dataset.theme = 'dark'")
            expect(install).to_have_css("background-color", "rgb(161, 219, 247)")
            expect(install).to_have_css("color", "rgb(16, 46, 64)")
            page.evaluate("delete document.documentElement.dataset.theme")
            page.locator("#theme-cancel").click()
            expect(page.locator("#theme-preview")).to_be_hidden()
            expect(file_input).to_be_focused()
            assert page.request.get(api).json()["packages"] == []
            file_input.set_input_files(package_file)
        page.locator("#theme-install").click()
        if fail_list_at == "after_install":
            expect(retry).to_be_visible()
            expect(page.locator("#theme-preview")).to_be_hidden()
            expect(page.locator("#theme-selection option")).to_have_count(1)
            expect(page.locator("#theme-selection")).to_be_disabled()
            expect(page.locator("#theme-import-status")).to_have_text("installed")
            expect(page.locator("#theme-status")).to_have_text("failed")
            assert installs == 1
            assert page.request.get(api).json()["active"] is None
            retry.click()
            expect(retry).to_be_hidden()
            expect(page.locator("#theme-status")).to_be_empty()
            expect(page.locator("#theme-selection")).to_have_value(result.value.json()["sha256"])
            assert installs == 1
        label = "Local test" if format_version == "workshop" else "Local test · Neko"
        expect(page.locator("#theme-selection option").last).to_have_text(label)
        expect(page.locator("#theme-pending")).to_be_visible()
        expect(page.locator("#theme-active-name")).to_have_text("default")
        assert page.request.get(api + "/active.css").text() == ""
        page.locator("#theme-apply").click()
        expect(page.locator("#theme-status")).to_have_text("applied")
        expect(page.locator("#theme-active-name")).to_have_text(label)
        expect(page.locator("#theme-pending")).to_be_hidden()
        expect(page.locator("#theme-apply")).to_be_disabled()
        assert "#112233" in page.request.get(api + "/active.css").text()
        assert "--nts-glass-filter" not in page.request.get(api + "/active.css").text()
        if format_version == 2:
            isolated_context = page.context.browser.new_context()
            cleanup.callback(isolated_context.close)
            chat = isolated_context.new_page()
            chat.add_init_script("window.nekoChatWindow = {}")
            chat.goto(origin + "/chat_full")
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
            code = chat.locator(".message-code-block")
            status = chat.locator(".message-block-status")
            panel = chat.locator(".message-list")
            tool = chat.get_by_role("button", name="Tools")
            popover = chat.locator(".composer-overflow-popover")
            recommendation = chat.locator(".proactive-recommendation-card")
            box = panel.bounding_box()
            for element in (code, tool, popover, recommendation):
                expect(element).to_have_css("background-color", "rgb(34, 68, 102)")
            for element in (status, tool, popover, recommendation, code.locator("pre")):
                expect(element).to_have_css("color", "rgb(255, 255, 255)")
            expect(status).to_have_css("background-color", "rgb(51, 102, 153)")
            expect(popover).to_have_css("border-top-left-radius", "15px")
            expect(recommendation).to_have_css("border-top-color", "rgb(51, 102, 153)")
            tool.hover()
            expect(tool).to_have_css("background-color", "rgb(51, 102, 153)")
            assert "rgb(34, 68, 102) 0px 0px 0px 2px inset" in panel.evaluate("el => getComputedStyle(el).boxShadow")
            assert "radial-gradient" in panel.evaluate("el => getComputedStyle(el).backgroundImage")
            assert "0.24" in panel.evaluate("el => getComputedStyle(el).boxShadow")
            assert "rgba" not in chat.locator(".compact-export-history-scroll").evaluate(
                "el => getComputedStyle(el).maskImage"
            )
            if chat.evaluate("CSS.supports('corner-shape', 'squircle')"):
                expect(panel).to_have_css("corner-shape", "superellipse(2)")
            assert "rgb(34, 68, 102) 0px 0px 0px 2px inset" in compact_shell.evaluate(
                "el => getComputedStyle(el, '::after').boxShadow"
            )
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
            for field in (full_input, compact_input):
                assert field.evaluate("el => getComputedStyle(el, '::placeholder').color") == "rgb(255, 238, 187)"
            expect(status).to_have_css("color", "rgb(232, 180, 74)")
            expect(popover).to_have_css("border-top-left-radius", "12px")
            expect(panel).to_have_css("box-shadow", "none")
            assert panel.bounding_box() == box
            chat.evaluate("delete document.documentElement.dataset.theme")
            page.locator("#theme-effects").check()
            page.locator("#theme-apply").click()
            expect(page.locator("#theme-status")).to_have_text("applied")
            assert page.request.get(api).json()["effects_enabled"] is True
            assert "--nts-glass-filter:blur(8px) saturate(150%)" in page.request.get(api + "/active.css").text()
            expect(chat.locator(".chat-body")).to_have_css("backdrop-filter", "blur(8px) saturate(1.5)")
            expect(panel).to_have_css("backdrop-filter", "blur(4px)")
            expect(chat.locator(".message-bubble-assistant")).to_have_css("backdrop-filter", "blur(6px)")
            assert "data:image/svg+xml" in chat.locator(".chat-body").evaluate(
                "el => getComputedStyle(el, '::before').backgroundImage"
            )
            assert chat.locator(".chat-body").evaluate(
                "el => getComputedStyle(el, '::before').animationName"
            ) == "neko-package-glass"
            assert compact_shell.evaluate("el => getComputedStyle(el, '::after').animationName") == "neko-package-glass"
            size, position, repeat = compact_shell.evaluate("""el => {
                const style = getComputedStyle(el, '::after');
                return [style.backgroundSize, style.backgroundPosition, style.backgroundRepeat].map(v => v.split(', '));
            }""")
            assert len(size) == len(position) == len(repeat) == 11
            assert size[5:] == ["auto"] * 6
            assert position[5:] == ["50% 50%"] * 6
            assert repeat[5:] == ["no-repeat"] * 6
            panel.dispatch_event("scroll")
            expect(panel).to_have_css("backdrop-filter", "none")
            expect(panel).to_have_css("backdrop-filter", "blur(4px)")
            hit = chat.locator(".chat-body").bounding_box()
            chat.mouse.move(hit["x"] + hit["width"] * .4, hit["y"] + hit["height"] * .4)
            expect(chat.locator(".chat-body")).to_have_css("--chat-theme-pointer-x", re.compile(r"^\d+"))
            assert panel.evaluate("el => getComputedStyle(el.parentElement, '::before').animationName") == "neko-package-glow"
            chat.emulate_media(reduced_motion="reduce")
            assert panel.evaluate("el => getComputedStyle(el.parentElement, '::before').animationName") == "none"
            assert chat.locator(".chat-body").evaluate(
                "el => getComputedStyle(el, '::before').animationName"
            ) == "none"
            page.reload()
            expect(page.locator("#theme-effects")).to_be_checked()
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
            expect(chat.get_by_placeholder("Full")).to_have_css("color", "rgb(17, 34, 51)")
            expect(chat.get_by_placeholder("Compact")).to_have_css("color", "rgb(17, 34, 51)")
            assert chat.locator(".compact-chat-surface-frame").evaluate(
                "el => getComputedStyle(el, '::before').backgroundColor"
            ) == "color(srgb 0.2 0.4 0.6)"
            expect(chat.locator(".window-topbar")).to_have_css("background-color", "color(srgb 0.133333 0.266667 0.4)")
            for selector, radius in [(".chat-window", "20px"), (".message-list", "24px"), (".composer-input-shell", "12px")]:
                expect(chat.locator(selector)).to_have_css("border-top-left-radius", radius)
            bubble = chat.locator(".message-bubble-assistant")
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
            expect(chat.get_by_placeholder("Full")).to_have_css("color", "rgb(232, 234, 237)")
            expect(chat.get_by_placeholder("Compact")).to_have_css("color", "rgb(17, 34, 51)")
            expect(chat.locator("#compact-send img")).to_have_css("display", "block")
            chat.close()
        elif format_version == 1:
            chat = page.context.new_page()
            cleanup.callback(chat.close)
            chat.goto(origin + "/theme-chat-preview")
            for mode, expected in preview_defaults.items():
                chat.evaluate("mode => document.documentElement.dataset.theme = mode", mode)
                expect(chat.locator("#full-send img")).to_be_visible()
                assert chat.evaluate("""() => {
                    const send = document.getElementById('full-send');
                    const bubble = document.querySelector('.message-bubble-user');
                    return [getComputedStyle(send).backgroundColor, send.querySelector('img').src,
                        getComputedStyle(bubble).backgroundImage.replace(/^(none, )+/, '')];
                }""") == expected
        page.locator("#theme-selection").select_option("")
        page.locator("#theme-apply").click()
        expect(page.locator("#theme-status")).to_have_text("applied")
        assert page.request.get(api + "/active.css").text() == ""
        if format_version == 2:
            expect(panel).to_have_css("box-shadow", "none")
            expect(popover).to_have_css("border-top-left-radius", "12px")
            assert full_input.evaluate(
                "el => getComputedStyle(el, '::placeholder').color"
            ) == "rgba(102, 117, 141, 0.5)"
            expect(chat.locator(".chat-body")).to_have_css("backdrop-filter", "none")
            assert panel.bounding_box() == box
            chat.close()
