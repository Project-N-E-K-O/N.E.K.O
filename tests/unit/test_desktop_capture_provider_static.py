import json
import re
import shutil
from pathlib import Path

import pytest

from tests.node_harness import run_node_stdin
from tests.support.websocket_source_harness import read_websocket_source
from tests.static_app_parts import read_path_or_parts

from tests.support.shell_template import expand_init_domains


ROOT = Path(__file__).resolve().parents[2]
LOCALES = ("en", "ja", "ko", "zh-CN", "zh-TW", "ru", "pt", "es")


def read_text(relative_path: str) -> str:
    return read_path_or_parts(ROOT / relative_path)


def test_templates_install_desktop_capture_provider_before_consumers() -> None:
    index_html = expand_init_domains(read_text("templates/index.html"))
    chat_html = expand_init_domains(read_text("templates/chat.html"))

    provider_script = 'data-init-domain="desktop-capture-provider"'
    assert index_html.index(provider_script) < index_html.index(
        "/static/avatar/avatar-ui-popup.js"
    )
    assert chat_html.index(provider_script) < chat_html.index(
        'data-init-domain="app-screen"'
    )
    assert index_html.index(provider_script) < index_html.index(
        'data-init-domain="websocket"'
    )
    assert chat_html.index(provider_script) < chat_html.index(
        'data-init-domain="websocket"'
    )


def test_avatar_screen_source_manager_delegates_to_shared_filtered_renderer() -> None:
    node_executable = shutil.which("node")
    if node_executable is None:
        pytest.skip("Node.js is required for the avatar screen-source contract")

    avatar_source = json.dumps(read_text("static/avatar/avatar-ui-popup.js"))
    node_harness = f"""
global.window = {{
  screen: {{ availWidth: 1920, availHeight: 1080 }},
  addEventListener() {{}},
}};
const popup = {{
  id: 'avatar-popup',
  isConnected: true,
  style: {{ display: 'flex', opacity: '1' }},
  innerHTML: '',
  appendChild() {{}},
}};
global.document = {{
  head: {{ appendChild() {{}} }},
  getElementById(id) {{ return id === popup.id ? popup : null; }},
  createElement() {{ return {{ style: {{}}, dataset: {{}}, classList: {{ add() {{}}, contains() {{ return false; }} }}, appendChild() {{}}, addEventListener() {{}} }}; }},
}};
eval({avatar_source});

(async () => {{
  const manager = {{}};
  window.AvatarPopupMixin.apply(manager, 'test', {{}});
  let sharedCalls = 0;
  window.renderFloatingScreenSourceList = async (candidate) => {{
    sharedCalls += 1;
    return candidate === popup;
  }};
  const result = await manager.renderScreenSourceList(popup);
  console.log(JSON.stringify({{ sharedCalls, result }}));
}})();
"""

    completed = run_node_stdin(
        node_executable,
        node_harness,
        capture_output=True,
        check=True,
        timeout=10,
    )
    result = json.loads(completed.stdout)
    assert result == {"sharedCalls": 1, "result": True}

    for relative_path in (
        "static/vrm/vrm-ui-buttons.js",
        "static/mmd/mmd-ui-buttons.js",
        "static/pngtuber-core.js",
    ):
        assert "this.renderScreenSourceList(popup)" in read_text(relative_path)


def test_provider_prefers_tauri_and_preserves_electron_fallback() -> None:
    provider = read_text("static/app/desktop-capture-provider.js")

    assert "window.tauriDesktopCapturer" in provider
    assert "window.electronDesktopCapturer" in provider
    assert provider.index(
        "if (window.tauriDesktopCapturer)"
    ) < provider.index(
        "if (window.electronDesktopCapturer)"
    )


def test_provider_timeout_executes_electron_bridge_without_changing_its_contract() -> None:
    node_executable = shutil.which("node")
    if node_executable is None:
        pytest.skip("Node.js is required for the desktop capture provider contract")

    helper = json.dumps(str(ROOT / "tests/helpers/flat-domain-source.cjs"))
    node_harness = f"""
global.window = {{}};
const source = require({helper}).flatDomainScript('static/app/desktop-capture-provider.js');
require('node:vm').runInThisContext(source);

(async () => {{
  const electronProvider = {{
    shell: 'electron',
    captureSourceAsDataUrl(sourceId, options) {{
      return Promise.resolve({{
        success: true,
        dataUrl: 'data:image/jpeg;base64,electron',
        sourceId,
        shell: this.shell,
        options
      }});
    }}
  }};
  window.electronDesktopCapturer = electronProvider;

  if (window.getDesktopCaptureProvider() !== electronProvider) {{
    throw new Error('Electron fallback provider was not selected');
  }}

  const result = await window.captureDesktopSourceWithTimeout(
    window.getDesktopCaptureProvider(),
    'captureSourceAsDataUrl',
    'screen:electron',
    {{ quality: 80 }}
  );
  if (!result.success
      || result.sourceId !== 'screen:electron'
      || result.shell !== 'electron'
      || result.options.quality !== 80) {{
    throw new Error('Electron capture call contract changed');
  }}

  let getSourcesArgs = null;
  const sourceOptions = {{
    types: ['window', 'screen'],
    thumbnailSize: {{ width: 160, height: 100 }}
  }};
  const sources = await window.invokeDesktopCaptureWithTimeout(
    {{
      getSources(options) {{
        getSourcesArgs = Array.from(arguments);
        return Promise.resolve([{{ id: 'screen:1', options }}]);
      }}
    }},
    'getSources',
    [sourceOptions],
    50
  );
  if (getSourcesArgs.length !== 1
      || getSourcesArgs[0] !== sourceOptions
      || sources[0].options !== sourceOptions) {{
    throw new Error('Generic timeout changed the getSources(options) contract');
  }}

  const tauriProvider = {{ captureSourceAsDataUrl() {{ return Promise.resolve(null); }} }};
  window.tauriDesktopCapturer = tauriProvider;
  if (window.getDesktopCaptureProvider() !== tauriProvider) {{
    throw new Error('Tauri provider was not preferred');
  }}
  delete window.tauriDesktopCapturer;
  if (window.getDesktopCaptureProvider() !== electronProvider) {{
    throw new Error('Electron fallback was not restored');
  }}

  let timeoutCode = null;
  try {{
    await window.captureDesktopSourceWithTimeout(
      {{ captureSourceAsDataUrl() {{ return new Promise(() => {{}}); }} }},
      'captureSourceAsDataUrl',
      'screen:hung',
      undefined,
      5
    );
  }} catch (error) {{
    timeoutCode = error && error.code;
  }}
  if (timeoutCode !== 'DESKTOP_CAPTURE_TIMEOUT') {{
    throw new Error('Hung capture was not bounded by the shared timeout');
  }}
}})().catch((error) => {{
  console.error(error);
  process.exitCode = 1;
}});
"""
    result = run_node_stdin(
        node_executable,
        node_harness,
        capture_output=True,
        check=False,
        timeout=10,
    )
    if result.returncode != 0:
        raise AssertionError(
            "Desktop capture provider contract failed:\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )


def test_native_frame_capture_is_used_by_stream_and_screenshot_paths() -> None:
    screen = read_text("static/app/app-screen.js")
    buttons = read_text("static/app/app-buttons.js")
    proactive = read_path_or_parts(ROOT / "static/app/app-proactive.js")
    websocket = read_websocket_source()
    avatar_popup = read_text("static/avatar/avatar-ui-popup.js")

    assert "nativeFrameCapture" in screen
    assert "startNativeScreenStreaming" in screen
    assert "ensureModelVisibleForScreenSharing" in screen
    assert "desktopProvider.captureSourceAsDataUrl" in buttons
    assert "desktopProvider.captureSourceAsDataUrl" in proactive
    assert "resolveDesktopCaptureProvider()" in websocket
    assert "window.electronDesktopCapturer" not in websocket

    for consumer in (screen, buttons, proactive, avatar_popup):
        assert "window.tauriDesktopCapturer" not in consumer
        assert "window.electronDesktopCapturer" not in consumer

    for consumer in (screen, buttons, proactive, websocket):
        assert "window.captureDesktopSourceWithTimeout(" in consumer
        assert "await desktopProvider.captureSourceAsDataUrl(" not in consumer
        assert "await dc.captureSourceAsDataUrl(" not in consumer


def test_native_frame_stream_lifecycle_preserves_source_and_cancels_stale_frames() -> None:
    screen = read_text("static/app/app-screen.js")
    native_stream = screen[
        screen.index("async function startNativeScreenStreaming"):
        screen.index("// ======================== getMobileCameraStream")
    ]
    select_source = screen[
        screen.index("async function selectScreenSource"):
        screen.index("// ======================== updateScreenSourceListSelection")
    ]

    assert "activeNativeCaptureSourceId = sourceId" in native_stream
    assert native_stream.count("if (!isCurrentNativeCapture()) return false;") >= 3
    assert "var captureSocket = S.socket" in native_stream
    assert "captureSocket === S.socket" in native_stream
    assert "captureSocket.send(JSON.stringify(" in native_stream
    assert native_stream.count("await stopScreenSharing(true);") >= 4
    assert "normalizeNativeCaptureDataUrlForStream(result.dataUrl)" in native_stream
    # The native frame keeps the source it was captured from and is masked
    # (#3474) before the message is built and sent.
    masked_build = re.search(
        r"await buildMaskedStreamDataMessage\(\s*streamDataUrl, inputType, sourceId,", native_stream
    )
    assert masked_build
    assert masked_build.start() < native_stream.index("captureSocket.send(JSON.stringify(nativeMessage))")
    normalize_index = native_stream.index(
        "normalizeNativeCaptureDataUrlForStream(result.dataUrl)"
    )
    current_after_normalize_index = native_stream.index(
        "if (!isCurrentNativeCapture()) return false;",
        normalize_index,
    )
    socket_after_normalize_index = native_stream.index(
        "if (!isCaptureSocketOpen()) {",
        current_after_normalize_index,
    )
    send_index = native_stream.index(
        "captureSocket.send(JSON.stringify(",
        socket_after_normalize_index,
    )
    assert normalize_index < current_after_normalize_index < socket_after_normalize_index < send_index
    assert "window.captureDesktopSourceWithTimeout(" in native_stream
    assert "'captureSourceAsDataUrl'" in native_stream
    assert "data:image/jpeg;base64," in screen
    assert "(S.screenCaptureStream || activeNativeCaptureSourceId)" in screen
    # Whitespace-insensitive: a native start, a switch restart or any start in
    # flight also counts as sharing, so switching sources restarts it.
    assert "var isScreenSharingRunning = isScreenShareRunning();" in select_source
    running = screen.split("function isScreenShareRunning()", 1)[1][:400]
    assert "var nativeRunning = activeNativeCaptureSourceId !== null" in running
    assert "&& !isScreenSharingStartPending();" in running
    assert "return nativeRunning" in running
    assert "!isStopControlDisabled()" in running
    assert "sourceSwitchRestart !== null" in running
    assert re.search(
        r"var isScreenSharingActive = isScreenSharingRunning\s*\|\|"
        r"\s*isScreenSharingStartPending\(\);",
        select_source,
    )


def test_screening_callers_pick_pause_or_teardown_explicitly() -> None:
    # window.stopScreening keeps its original meaning (pause the frame sender).
    # Real teardowns (session end, backend error, goodbye) call
    # window.teardownScreenSharing, which also cancels a source-switch restart
    # and any start in flight. Pausing callers must not tear down, or the new
    # source never resumes.
    screen = read_text("static/app/app-screen.js")
    audio = read_text("static/app/app-audio-capture.js")
    settings = read_text("static/app/app-settings.js")
    buttons = read_text("static/app/app-buttons.js")
    websocket = read_websocket_source()
    assert "window.stopScreening = pauseScreenFrameSender;" in screen
    pause = screen.split("function pauseScreenFrameSender()", 1)[1][:600]
    # A start still in flight (native first frame) must survive the pause.
    assert "if (isScreenSharingStartPending()) {" in pause
    assert "window.teardownScreenSharing = teardownScreenSharing;" in screen
    teardown = screen.split("function teardownScreenSharing()", 1)[1][:1200]
    assert "cancelPendingScreenSharingStart();" in teardown
    assert "sourceSwitchRestart = null;" in teardown
    # isRecording may still be on during stopRecording: only clear indicators.
    assert "clearScreenSharingIndicators()" in teardown
    assert "finishScreenSharingStopped" not in teardown

    mic_switch = audio.split("const shouldRestartScreening", 1)[1][:1500]
    assert "window.stopScreening();" in mic_switch
    assert "window.teardownScreenSharing(" not in mic_switch

    stop_recording = audio.split("function stopRecording(", 1)[1][:3000]
    assert "window.teardownScreenSharing();" in stop_recording
    assert "window.stopScreening(" not in stop_recording
    assert "window.teardownScreenSharing();" in buttons
    assert "window.stopScreening(" not in buttons
    assert websocket.count("window.teardownScreenSharing();") == 3
    assert "window.stopScreening(" not in websocket

    privacy = settings.split("function stopVisionAfterPrivacyEnabled()", 1)[1][:1500]
    assert "window.stopScreening();" in privacy
    assert "window.teardownScreenSharing(" not in privacy
    # A manual start still waiting on its permission request is manual
    # sharing too: privacy mode must leave its stream alone.
    assert re.search(r"window\.isScreenSharingStartPending\(\)\)\s*return;", privacy)


def test_capture_consumers_handle_late_bridges_and_native_failures() -> None:
    websocket = read_websocket_source()
    proactive = read_path_or_parts(ROOT / "static/app/app-proactive.js")
    screen = read_text("static/app/app-screen.js")

    assert "reannounceCaptureBridgeWhenReady(_thisSocket, 0)" in websocket
    assert "socket !== S.socket" in websocket
    assert "CAPTURE_BRIDGE_REANNOUNCE_MAX_ATTEMPTS" in websocket
    assert "catch (directError)" in proactive
    assert "原生捕获失败，尝试后端兜底" in proactive
    assert "var proactiveVisionFrameInFlight = false;" in proactive
    assert "if (proactiveVisionFrameInFlight) return;" in proactive
    assert "proactiveVisionFrameInFlight = false;" in proactive
    assert screen.count("!isNativeFrameProvider(desktopProvider)") >= 2
    assert (
        "opts.allowPrompt && !isNativeFrameProvider(desktopProvider)"
    ) in screen
    assert "resetScreenSharingControls();" in screen
    reset_controls = screen.split("function resetScreenSharingControls()", 1)[1][:500]
    assert "stop: { disabled: true }" in reset_controls


def test_capture_failure_copy_exists_in_all_supported_locales() -> None:
    for locale in LOCALES:
        payload = json.loads(read_text(f"static/locales/{locale}.json"))
        screen_source = payload["app"]["screenSource"]

        assert screen_source["notAvailable"]
        assert screen_source["captureFailed"]


def test_avatar_source_picker_passes_screen_index_to_selection() -> None:
    # The settings row names a screen from its index; without it the row
    # falls back to the generic "Screens" label.
    avatar_popup = read_text("static/avatar/avatar-ui-popup.js")
    assert (
        "window.selectScreenSource(\n"
        "                                    source.id,\n"
        "                                    source.name,\n"
        "                                    displayName,\n"
        "                                    source.id.startsWith('screen:') ? index : null\n"
        "                                );"
    ) in avatar_popup
