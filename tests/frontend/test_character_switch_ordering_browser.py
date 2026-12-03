import re
from pathlib import Path

import pytest
from playwright.sync_api import Page


PROJECT_ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP_SCRIPT = PROJECT_ROOT / "static" / "app" / "app-interpage" / "bootstrap-resources-and-model-reload.js"
RELAY_SCRIPT = PROJECT_ROOT / "static" / "app" / "app-interpage" / "guide-message-relay.js"
CHARACTER_SCRIPT = PROJECT_ROOT / "static" / "app" / "app-character.js"
LIVE2D_INIT_SCRIPT = PROJECT_ROOT / "static" / "live2d" / "live2d-init.js"
INDEX_TEMPLATE = PROJECT_ROOT / "templates" / "index.html"


def _three_loader_script() -> str:
    return next(
        script
        for script in re.findall(r'<script type="module">(.*?)</script>', INDEX_TEMPLATE.read_text(encoding="utf-8"), re.S)
        if "window.__nekoLoadThreeModule = " in script
    )


def _open_same_origin_blank(page: Page, running_server: str) -> None:
    # A JSON route gives the page the app origin without loading the full home
    # runtime (tutorial/model/audio startup would add irrelevant async noise).
    page.goto(f"{running_server}/api/config/page_config", wait_until="domcontentloaded")
    page.set_content("<html><body></body></html>")


@pytest.mark.frontend
def test_same_millisecond_bc_switches_are_ordered_by_revision(
    mock_page: Page,
    running_server: str,
):
    _open_same_origin_blank(mock_page, running_server)
    mock_page.evaluate(
        """
        () => {
            window.appState = {};
            window.lanlan_config = { lanlan_name: 'A', model_type: 'live2d' };
            window.showStatusToast = () => {};
        }
        """
    )
    mock_page.add_script_tag(path=str(BOOTSTRAP_SCRIPT))
    mock_page.evaluate(
        """
        () => {
            const I = window.__appInterpageParts;
            I.isIcebreakerBridgeAction = () => false;
            I.shouldBypassYuiGuideMessageDedup = () => false;
            I.isYuiGuideLifecycleStartAction = () => false;
            I.isYuiGuideLifecycleScopedAction = () => false;
            I.isYuiGuideMessageForCurrentLifecycle = () => true;
            I.isYuiGuidePcOverlayRunEnded = () => false;
            I.clearYuiGuidePcOverlayBridgeState = () => {};
            I.isHighVolumeBroadcastChannelAction = () => false;
            I.drainPendingYuiGuideChatBridgeQueue = () => {};
            window.__switchCalls = [];
            window.handleCatgirlSwitch = (next, previous, options = {}) => {
                window.__switchCalls.push({
                    next,
                    previous,
                    revision: options.switchRevision || 0
                });
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(RELAY_SCRIPT))
    mock_page.evaluate("""() => {
        const I = window.__appInterpageParts;
        I.nekoBroadcastChannel.onmessage = I.handleNekoBroadcastMessage;
    }""")

    sender = mock_page.context.new_page()
    try:
        _open_same_origin_blank(sender, running_server)
        sender.evaluate(
            """
            () => {
                window.__switchOrderingSender = new BroadcastChannel('neko_page_channel');
                const channel = window.__switchOrderingSender;
                const timestamp = Date.now();
                channel.postMessage({
                    action: 'catgirl_switched', new_catgirl: 'B', old_catgirl: 'A',
                    switch_revision: 910, timestamp
                });
                channel.postMessage({
                    action: 'catgirl_switched', new_catgirl: 'C', old_catgirl: 'B',
                    switch_revision: 911, timestamp
                });
            }
            """
        )
        mock_page.wait_for_function("() => window.__switchCalls.length >= 2", timeout=3000)
        state = mock_page.evaluate("() => ({ calls: window.__switchCalls })")
        sender.evaluate("() => window.__switchOrderingSender?.close()")
    finally:
        sender.close()

    assert state["calls"] == [
        {"next": "B", "previous": "A", "revision": 910},
        {"next": "C", "previous": "B", "revision": 911},
    ]


@pytest.mark.frontend
def test_initial_page_revision_rejects_delayed_older_switch_in_real_browser(
    mock_page: Page,
    running_server: str,
):
    _open_same_origin_blank(mock_page, running_server)
    mock_page.evaluate(
        """
        () => {
            window.appState = { incomingAudioEpoch: 0 };
            window.lanlan_config = {
                lanlan_name: 'C', model_type: 'live2d', switch_revision: 921
            };
            window.invalidatePendingMusicSearch = () => {};
            window.connectWebSocket = () => {};
            window.showStatusToast = () => {};
            window.clearAudioQueue = async () => {};
            window.__avatarBegins = 0;
            window.appChatAvatarState = {
                beginCharacterSwitch() { window.__avatarBegins += 1; },
                commitCharacterSwitch() {},
                rollbackCharacterSwitch() {}
            };
        }
        """
    )
    mock_page.add_script_tag(path=str(CHARACTER_SCRIPT))

    state = mock_page.evaluate(
        """
        async () => {
            await window.handleCatgirlSwitch('B', 'A', { switchRevision: 920 });
            return {
                name: window.lanlan_config.lanlan_name,
                pageRevision: window.lanlan_config.switch_revision,
                stateRevision: window.appState._latestCatgirlSwitchRevision,
                begins: window.__avatarBegins
            };
        }
        """
    )

    assert state == {
        "name": "C",
        "pageRevision": 921,
        "stateRevision": 921,
        "begins": 0,
    }


@pytest.mark.frontend
def test_deferred_live2d_boot_subscribes_to_later_page_config(page: Page):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route(
        "http://neko.test/live2d-init.js",
        lambda route: route.fulfill(content_type="text/javascript", path=LIVE2D_INIT_SCRIPT),
    )
    page.route(
        "http://neko.test/index.js",
        lambda route: route.fulfill(content_type="text/javascript", body="""
            const boot = window.testLive2DBoot = { state: document.readyState, starts: [] };
            window.startInitialLive2DModel = ready => boot.starts.push(ready);
            window.pageConfigReady = new Promise(resolve => { boot.resolve = resolve; });
        """),
    )
    page.route(
        "http://neko.test/",
        lambda route: route.fulfill(content_type="text/html", body="""
            <!doctype html>
            <script>window.Live2DManager = class {};</script>
            <script defer src="/live2d-init.js"></script>
            <script defer src="/index.js"></script>
        """),
    )

    page.goto("http://neko.test/", wait_until="domcontentloaded")
    result = page.evaluate("""async () => {
        const boot = window.testLive2DBoot;
        boot.resolve(true);
        await window.pageConfigReady;
        return { state: boot.state, starts: boot.starts };
    }""")

    assert errors == []
    assert result == {"state": "interactive", "starts": [True]}


@pytest.mark.frontend
@pytest.mark.parametrize("initial_model", ["live2d", "pngtuber"])
def test_cold_2d_start_loads_three_only_when_switching_to_vrm(page: Page, initial_model: str):
    three_loader = _three_loader_script()
    three_requests = []

    def serve_three(route):
        three_requests.append(route.request.url)
        route.fulfill(content_type="text/javascript", body="export const REVISION = 'test';")

    page.route("**/three.js", serve_three)
    page.route(
        "**/api/characters",
        lambda route: route.fulfill(json={"猫娘": {"B": {"model_type": "vrm", "vrm": "/user_vrm/B.vrm"}}}),
    )
    page.route(
        "http://neko.test/",
        lambda route: route.fulfill(
            content_type="text/html",
            body=f"""
                <!doctype html>
                <script type="importmap">{{"imports": {{"three": "/three.js"}}}}</script>
                <script>
                    window.appState = {{}};
                    window.lanlan_config = {{ lanlan_name: 'A', model_type: '{initial_model}' }};
                    window.showStatusToast = message => {{ window.lastToast = message; }};
                    window.invalidatePendingMusicSearch = () => {{}};
                    window.addEventListener('three-ready', () => {{
                        window.VRMCore = {{}};
                        window.VRMManager = class {{
                            async initThreeJS() {{}}
                            async loadModel(url) {{
                                this.currentModel = {{ url, vrm: {{}} }};
                            }}
                        }};
                        window.dispatchEvent(new Event('vrm-modules-ready'));
                    }}, {{ once: true }});
                </script>
                <script type="module">{three_loader}</script>
            """,
        )
    )

    page.goto("http://neko.test/", wait_until="load")
    page.add_script_tag(path=str(CHARACTER_SCRIPT))
    assert page.evaluate("typeof window.__nekoLoadThreeModule") == "function"
    assert three_requests == []

    assert page.evaluate("window.handleCatgirlSwitch('B', 'A')") is True, page.evaluate("window.lastToast")
    assert three_requests == ["http://neko.test/three.js"]
    assert page.evaluate("window.vrmManager.currentModel.url") == "/user_vrm/B.vrm"


@pytest.mark.frontend
@pytest.mark.parametrize(("entry", "target"), [("switch", "mmd"), ("reload", "mmd"), ("reload", "vrm")])
def test_cold_2d_host_loads_three_for_mmd_switch_or_3d_reload(page: Page, entry: str, target: str):
    requests = []
    model_path = "/user_mmd/B.pmx" if target == "mmd" else "/user_vrm/B.vrm"
    manager = "MMDManager" if target == "mmd" else "VRMManager"
    init_script = PROJECT_ROOT / "static" / target / f"{target}-init.js"

    def serve_three(route):
        requests.append(route.request.url)
        route.fulfill(content_type="text/javascript", body="export const REVISION = 'test';")

    def serve_runtime(route):
        body = ""
        if f"/{target}-manager.js?" in route.request.url:
            body = f"""
                window.{manager} = class {{
                    async init() {{}}
                    async initThreeJS() {{}}
                    async waitForRenderFrame() {{}}
                    async loadModel(url) {{
                        if (!window.THREE) throw new Error('Three.js has not loaded');
                        this.currentModel = {{ url, mesh: {{}}, vrm: {{}} }};
                    }}
                }};
            """
        route.fulfill(content_type="text/javascript", body=body)

    page.route("**/three.js", serve_three)
    page.route("**/static/**", serve_runtime)
    page.route("**/api/**", lambda route: route.fulfill(json={}))
    page.route("**/api/characters", lambda route: route.fulfill(json={"猫娘": {
        "B": {"model_type": "live3d", "live3d_sub_type": target, target: model_path},
    }}))
    page.route("http://neko.test/", lambda route: route.fulfill(content_type="text/html", body=f"""
        <!doctype html>
        <script type="importmap">{{"imports": {{"three": "/three.js"}}}}</script>
        <script>
            window.appState = {{}};
            window.lanlan_config = {{ lanlan_name: 'A', model_type: 'live2d' }};
            window.showStatusToast = message => {{ window.lastToast = message; }};
            window.invalidatePendingMusicSearch = () => {{}};
        </script>
        <script type="module">{_three_loader_script()}</script>
        <div id="live2d-container"></div><div id="vrm-container"></div><div id="mmd-container"></div>
    """))

    page.goto("http://neko.test/", wait_until="load")
    page.add_script_tag(path=str(init_script))
    page.add_script_tag(path=str(CHARACTER_SCRIPT if entry == "switch" else BOOTSTRAP_SCRIPT))
    assert requests == []

    if entry == "switch":
        assert page.evaluate("window.handleCatgirlSwitch('B', 'A')") is True, page.evaluate("window.lastToast")
    else:
        assert page.evaluate("""async config => {
            await window.__appInterpageParts.handleModelReload('A', {
                temporaryConfig: config, throwOnError: true,
            });
            return window._lastModelReloadResult;
        }""", {"model_type": "live3d", "live3d_sub_type": target, "model_path": model_path}) is True

    assert requests == ["http://neko.test/three.js"]
    assert page.evaluate(f"window.{target}Manager.currentModel.url") == model_path


@pytest.mark.frontend
def test_reload_removes_overlay_of_an_existing_standalone_mmd_role(page: Page, running_server: str):
    _open_same_origin_blank(page, running_server)
    page.set_content("""
        <div id="live2d-container"></div><div id="vrm-container"></div>
        <div id="mmd-container"><button id="mmd-floating-buttons">MMD</button></div>
    """)
    page.evaluate("""() => {
        window.appState = {};
        window.lanlan_config = { lanlan_name: 'A', model_type: 'mmd' };
        window.mmdManager = {
            _uiUpdateLoopId: 1,
            pauseRendering() {},
            cleanupFloatingButtons() {
                this._uiUpdateLoopId = null;
                document.querySelector('#mmd-floating-buttons').remove();
            },
        };
        window.loadPNGTuberAvatar = async () => {};
    }""")
    page.add_script_tag(path=str(BOOTSTRAP_SCRIPT))
    assert page.evaluate("""async () => {
        await window.__appInterpageParts.handleModelReload('A', {
            temporaryConfig: { model_type: 'pngtuber', model_path: '/idle.png' },
            suppressToast: true,
            throwOnError: true,
        });
        return window._lastModelReloadResult;
    }""") is True
    assert page.locator("#mmd-floating-buttons").count() == 0
    assert page.evaluate("window.mmdManager._uiUpdateLoopId") is None


@pytest.mark.frontend
@pytest.mark.parametrize(("reload_succeeded", "change_role", "expected_calls"), [
    (False, False, 1), (True, False, 0), (False, True, 0),
])
def test_vrm_boot_waits_for_an_inflight_reload_and_recovers_only_after_failure(
    page: Page, reload_succeeded: bool, change_role: bool, expected_calls: int,
):
    page.set_content("<div id='vrm-container'></div>")
    page.evaluate("""() => {
        window.vrmModuleLoaded = true;
        window.lanlan_config = { lanlan_name: 'A', model_type: 'vrm' };
        window._modelReloadInFlight = true;
        window._modelReloadPromise = new Promise(resolve => { window.finishReload = resolve; });
    }""")
    page.add_script_tag(path=str(PROJECT_ROOT / "static" / "vrm" / "vrm-init.js"))
    result = page.evaluate("""async ({succeeded, changeRole}) => {
        let calls = 0;
        window.initVRMModel = async () => { calls += 1; };
        window.dispatchEvent(new Event('vrm-modules-ready'));
        const before = calls;
        if (changeRole) window.lanlan_config.lanlan_name = 'B';
        window._modelReloadInFlight = false;
        window.finishReload(succeeded);
        await new Promise(resolve => setTimeout(resolve, 0));
        return { before, after: calls };
    }""", {"succeeded": reload_succeeded, "changeRole": change_role})
    assert result == {"before": 0, "after": expected_calls}
