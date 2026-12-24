import builtins
from unittest.mock import patch
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from main_routers.system_router import screenshot as system_router_module
from main_routers.system_router import _shared as system_router_shared
from main_routers.shared_state import init_shared_state
from tests.support.desktop_contract import desktop_fields
from utils import capture_bridge


SCREENSHOT_ENDPOINT = "/api/screenshot"
INTERACTIVE_SCREENSHOT_ENDPOINT = "/api/screenshot/interactive"


@pytest.fixture(autouse=True)
def _reset_shared_state_after_test(monkeypatch):
    monkeypatch.setattr(system_router_shared, "AUTOSTART_CSRF_TOKEN", "test-csrf-token")
    capture_bridge._reset_for_tests()
    yield
    capture_bridge._reset_for_tests()
    init_shared_state(
        role_state={},
        steamworks=None,
        templates=None,
        config_manager=None,
    )


def _build_client(client_host="testclient"):
    init_shared_state(
        role_state={},
        steamworks=None,
        templates=None,
        config_manager=None,
    )
    app = FastAPI()
    app.include_router(system_router_module.router)
    return TestClient(app, client=(client_host, 50000))


def _local_headers():
    return {
        "Origin": "http://testserver",
        "X-CSRF-Token": "test-csrf-token",
    }


@pytest.mark.unit
def test_is_loopback_request_accepts_ipv4_mapped_ipv6_loopback():
    request = SimpleNamespace(client=SimpleNamespace(host="::ffff:127.0.0.1"))
    assert system_router_module._is_loopback_request(request) is True


@pytest.mark.unit
@pytest.mark.parametrize("env_name", ["NEKO_ACTIVITY_TRACKER_REMOTE", "ACTIVITY_TRACKER_REMOTE"])
@pytest.mark.parametrize("env_value", ["1", "true", "TRUE", "yes", "on"])
def test_is_remote_backend_deployment_truthy(monkeypatch, env_name, env_value):
    monkeypatch.delenv("NEKO_ACTIVITY_TRACKER_REMOTE", raising=False)
    monkeypatch.delenv("ACTIVITY_TRACKER_REMOTE", raising=False)
    monkeypatch.setenv(env_name, env_value)
    assert system_router_module._is_remote_backend_deployment() is True


@pytest.mark.unit
@pytest.mark.parametrize("env_value", ["", "0", "false", "no", "off", "anything-else"])
def test_is_remote_backend_deployment_falsy(monkeypatch, env_value):
    monkeypatch.delenv("NEKO_ACTIVITY_TRACKER_REMOTE", raising=False)
    monkeypatch.delenv("ACTIVITY_TRACKER_REMOTE", raising=False)
    if env_value:
        monkeypatch.setenv("NEKO_ACTIVITY_TRACKER_REMOTE", env_value)
    assert system_router_module._is_remote_backend_deployment() is False


@pytest.mark.unit
def test_backend_screenshot_blocked_when_backend_marked_remote(monkeypatch):
    monkeypatch.setenv("NEKO_ACTIVITY_TRACKER_REMOTE", "1")

    with _build_client("127.0.0.1") as client:
        response = client.post(SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == 501
    payload = response.json()
    assert payload["success"] is False
    assert "remote" in payload["error"].lower()
    assert response.headers["Cache-Control"] == "no-store, no-cache, must-revalidate, max-age=0"


@pytest.mark.unit
def test_interactive_screenshot_blocked_when_backend_marked_remote(monkeypatch):
    monkeypatch.setattr(system_router_module.sys, "platform", "darwin")
    monkeypatch.setenv("ACTIVITY_TRACKER_REMOTE", "true")

    def _should_not_run(_path):
        raise AssertionError("interactive screenshot must not run when backend is remote")

    monkeypatch.setattr(
        system_router_module,
        "_run_macos_interactive_screenshot",
        _should_not_run,
    )

    with _build_client("127.0.0.1") as client:
        response = client.post(INTERACTIVE_SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == 501
    payload = response.json()
    assert payload["success"] is False
    assert "remote" in payload["error"].lower()


@pytest.mark.unit
def test_backend_screenshot_rejects_missing_csrf_headers():
    with _build_client() as client:
        response = client.post(SCREENSHOT_ENDPOINT)

    assert response.status_code == 403
    payload = response.json()
    assert payload["success"] is False
    assert payload["error_code"] == "csrf_validation_failed"
    assert response.headers["Cache-Control"] == "no-store, no-cache, must-revalidate, max-age=0"


@pytest.mark.unit
def test_backend_screenshot_returns_safe_macos_pyobjc_reason(monkeypatch):
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "darwin")

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "pyautogui":
            raise AssertionError("You must first install pyobjc-core and pyobjc")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    with _build_client() as client:
        response = client.post(SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == 501
    payload = response.json()
    assert payload["success"] is False
    assert payload["error"] == "pyautogui unavailable"
    assert payload["reason"] == "AGENT_PYAUTOGUI_MACOS_PYOBJC_MISSING"
    assert "pyobjc-core and pyobjc" not in str(payload)


@pytest.mark.unit
def test_backend_screenshot_does_not_expose_raw_import_details(monkeypatch):
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    # Linux deliberately skips the PyAutoGUI import preflight; exercise the
    # non-Linux privacy contract regardless of the CI host platform.
    monkeypatch.setattr(system_router_module.sys, "platform", "darwin")

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "pyautogui":
            raise RuntimeError("dlopen(/Users/alice/private/libbackend.dylib) failed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    with _build_client() as client:
        response = client.post(SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == 501
    payload = response.json()
    assert payload == {
        "success": False,
        "error": "pyautogui unavailable",
        "reason": "AGENT_PYAUTOGUI_IMPORT_FAILED",
    }
    assert "/Users/alice" not in response.text


@pytest.mark.unit
def test_backend_screenshot_on_linux_does_not_require_pyautogui(monkeypatch):
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "linux")
    monkeypatch.setattr(
        system_router_module,
        "capture_desktop_screenshot",
        lambda: Image.new("RGB", (32, 32), (20, 40, 60)),
    )

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "pyautogui":
            raise RuntimeError("X11 DISPLAY unavailable")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    with _build_client() as client:
        response = client.post(SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == 200
    assert response.json()["success"] is True
    assert response.json()["data"].startswith("data:image/jpeg;base64,")
    assert {"success", "data"} <= desktop_fields(SCREENSHOT_ENDPOINT, "response") <= response.json().keys()


@pytest.mark.unit
def test_interactive_screenshot_rejects_non_loopback_requests():
    with _build_client() as client, patch.object(
        system_router_module,
        "_is_loopback_request",
        return_value=False,
    ):
        response = client.post(INTERACTIVE_SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == 403
    assert response.json()["error"] == "only available from localhost"


@pytest.mark.unit
def test_interactive_screenshot_skips_csrf_when_no_origin_or_referer(monkeypatch):
    """Pure server-side loopback calls (without Origin/Referer) need no CSRF header."""
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        system_router_module,
        "_run_macos_interactive_screenshot",
        lambda _path: (1, ""),
    )

    with _build_client() as client:
        # No Origin / Referer / CSRF — should pass CSRF gate and reach the runner.
        response = client.post(INTERACTIVE_SCREENSHOT_ENDPOINT)

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is False
    assert payload["canceled"] is True


@pytest.mark.unit
def test_interactive_screenshot_requires_csrf_when_origin_present(monkeypatch):
    """Browser requests with Origin must pass CSRF/origin validation to prevent localhost CSRF."""
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "darwin")

    def _should_not_run(_path):
        raise AssertionError("interactive screenshot must not run when CSRF check fails")

    monkeypatch.setattr(
        system_router_module,
        "_run_macos_interactive_screenshot",
        _should_not_run,
    )

    with _build_client() as client:
        # Simulate a cross-site page: Origin is supplied automatically by the browser, but there is no CSRF token and origin is not allowlisted.
        response = client.post(
            INTERACTIVE_SCREENSHOT_ENDPOINT,
            headers={"Origin": "https://evil.example"},
        )

    assert response.status_code == 403
    payload = response.json()
    assert payload["success"] is False
    assert payload["error_code"] == "csrf_validation_failed"


@pytest.mark.unit
@pytest.mark.parametrize(
    "header_name, header_value",
    [
        ("Origin", "null"),       # sandboxed iframe / file:// / data:
        ("Origin", "ftp://x"),    # A non-http(s) scheme normalizes to empty
        ("Referer", "null"),
    ],
)
def test_interactive_screenshot_blocks_browser_requests_with_unparseable_origin(
    monkeypatch, header_name, header_value
):
    """Browser requests normalizing to empty, such as `Origin: null`, must still undergo CSRF validation without bypassing it."""
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "darwin")

    def _should_not_run(_path):
        raise AssertionError(
            "interactive screenshot must not run when Origin/Referer header is "
            "present but unparseable — that's a sandboxed iframe / file:// CSRF vector"
        )

    monkeypatch.setattr(
        system_router_module,
        "_run_macos_interactive_screenshot",
        _should_not_run,
    )

    with _build_client() as client:
        response = client.post(
            INTERACTIVE_SCREENSHOT_ENDPOINT,
            headers={header_name: header_value},
        )

    assert response.status_code == 403
    payload = response.json()
    assert payload["success"] is False
    assert payload["error_code"] == "csrf_validation_failed"


@pytest.mark.unit
def test_interactive_screenshot_passes_with_valid_csrf_and_origin(monkeypatch):
    """A valid local frontend with Origin + CSRF token must pass validation and enter the runner."""
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        system_router_module,
        "_run_macos_interactive_screenshot",
        lambda _path: (1, ""),
    )

    with _build_client() as client:
        response = client.post(
            INTERACTIVE_SCREENSHOT_ENDPOINT,
            headers=_local_headers(),
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is False
    assert payload["canceled"] is True


@pytest.mark.unit
@pytest.mark.parametrize("platform_name", ["linux", "win32"])
def test_interactive_screenshot_returns_unsupported_on_non_macos(monkeypatch, platform_name):
    """Win32 / Linux no longer have backend interactive paths; return 501 consistently so the frontend uses Electron fallback."""
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", platform_name)

    with _build_client() as client:
        response = client.post(INTERACTIVE_SCREENSHOT_ENDPOINT, headers=_local_headers())

    if platform_name == "linux":
        assert response.status_code == 501
        assert "only supported on macOS or Windows" in response.json()["error"]
    else:
        assert response.status_code == 503
        assert response.json()["error"] == "no_renderer"


@pytest.mark.unit
def test_windows_interactive_screenshot_uses_region_bridge_defaults_for_empty_body(monkeypatch):
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "win32")
    monkeypatch.setattr(system_router_module.capture_bridge, "has_region_capture_client", lambda: True)

    async def _capture(payload, *, timeout):
        assert payload == {
            "selection_only": False,
            "copy_to_clipboard": True,
            "session_timeout_ms": 300000,
        }
        assert timeout == 305.0
        return {"success": True, "image": "data:image/png;base64,AAAA"}

    monkeypatch.setattr(system_router_module.capture_bridge, "request_capture_region", _capture)

    with _build_client() as client:
        response = client.post(INTERACTIVE_SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "data": "data:image/png;base64,AAAA",
        "interactive": True,
    }


@pytest.mark.unit
def test_windows_interactive_screenshot_forwards_selection_options_and_cancel(monkeypatch):
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "win32")
    selected_character: list[str | None] = []

    def _has_region_capture_client(character_name=None):
        selected_character.append(character_name)
        return True

    monkeypatch.setattr(
        system_router_module.capture_bridge,
        "has_region_capture_client",
        _has_region_capture_client,
    )

    async def _capture(payload, *, timeout):
        assert payload == {
            "selection_only": True,
            "copy_to_clipboard": False,
            "session_timeout_ms": 45000,
            "lanlan_name": "requesting",
        }
        assert timeout == 50.0
        return {"success": False, "canceled": True}

    monkeypatch.setattr(system_router_module.capture_bridge, "request_capture_region", _capture)

    with _build_client() as client:
        response = client.post(
            INTERACTIVE_SCREENSHOT_ENDPOINT,
            headers=_local_headers(),
            json={
                "selection_only": True,
                "copy_to_clipboard": False,
                "session_timeout_ms": 45000,
                "lanlan_name": "requesting",
            },
        )

    assert response.status_code == 200
    assert response.json() == {"success": False, "canceled": True}
    assert selected_character == ["requesting"]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("bridge_message", "expected_status", "expected_error"),
    [
        ("capture_busy", 409, "capture_busy"),
        ("SCREENSHOT_BUSY", 409, "capture_busy"),
        ("renderer response timeout", 504, "renderer_timeout"),
        ("SCREENSHOT_OVERLAY_SESSION_TIMEOUT", 504, "renderer_timeout"),
        ("no renderer available", 503, "no_renderer"),
        ("SCREEN_CAPTURE_UNAVAILABLE", 503, "no_renderer"),
    ],
)
def test_windows_interactive_screenshot_maps_bridge_failures(
    monkeypatch, bridge_message, expected_status, expected_error
):
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "win32")
    monkeypatch.setattr(system_router_module.capture_bridge, "has_region_capture_client", lambda: True)

    async def _capture(_payload, *, timeout):
        raise capture_bridge.CaptureBridgeError(bridge_message)

    monkeypatch.setattr(system_router_module.capture_bridge, "request_capture_region", _capture)

    with _build_client() as client:
        response = client.post(INTERACTIVE_SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == expected_status
    assert response.json()["error"] == expected_error


@pytest.mark.unit
@pytest.mark.parametrize(
    "payload",
    [
        {"selection_only": "yes"},
        {"copy_to_clipboard": 1},
        {"session_timeout_ms": 9999},
        {"session_timeout_ms": 300001},
        {"unknown": True},
    ],
)
def test_windows_interactive_screenshot_rejects_invalid_options(monkeypatch, payload):
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "win32")

    with _build_client() as client:
        response = client.post(INTERACTIVE_SCREENSHOT_ENDPOINT, headers=_local_headers(), json=payload)

    assert response.status_code == 422
    assert response.json()["error"] == "validation_error"


@pytest.mark.unit
def test_linux_screenshot_error_reports_missing_gnome_screenshot_not_pillow(monkeypatch):
    monkeypatch.setattr(system_router_module.sys, "platform", "linux")
    monkeypatch.setattr(system_router_module.shutil, "which", lambda name: None)

    error = system_router_module._format_backend_screenshot_error(
        RuntimeError(
            "To take screenshots, you must install Pillow version 9.2.0 or greater "
            "and gnome-screenshot by running `sudo apt install gnome-screenshot`"
        )
    )

    assert error == "gnome-screenshot not installed; install it with: sudo apt install gnome-screenshot"


@pytest.mark.unit
def test_interactive_screenshot_returns_canceled_when_user_aborts(monkeypatch):
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        system_router_module,
        "_run_macos_interactive_screenshot",
        lambda _path: (1, ""),
    )

    with _build_client() as client:
        response = client.post(INTERACTIVE_SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is False
    assert payload["canceled"] is True


@pytest.mark.unit
def test_interactive_screenshot_treats_macos_cancel_with_stderr_as_canceled(monkeypatch):
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        system_router_module,
        "_run_macos_interactive_screenshot",
        lambda _path: (1, "User canceled."),
    )

    with _build_client() as client:
        response = client.post(INTERACTIVE_SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is False
    assert payload["canceled"] is True


@pytest.mark.unit
def test_interactive_screenshot_returns_failure_for_runtime_errors(monkeypatch):
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "darwin")
    monkeypatch.setattr(
        system_router_module,
        "_run_macos_interactive_screenshot",
        lambda _path: (2, "boom"),
    )

    with _build_client() as client:
        response = client.post(INTERACTIVE_SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == 500
    payload = response.json()
    assert payload["success"] is False
    assert payload["canceled"] is False
    assert payload["error"] == "boom"


@pytest.mark.unit
def test_interactive_screenshot_swallows_systemexit_from_runner(monkeypatch):
    """Intercept runner SystemExit in scenarios such as Nuitka (for example, missing tk-inter plugin) and convert it to 500,
    or it can escape the asyncio worker thread and kill the backend process."""
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "darwin")

    def _runner_raises_systemexit(_path):
        raise SystemExit("Nuitka: Need to use '--enable-plugin=tk-inter'")

    monkeypatch.setattr(
        system_router_module,
        "_run_macos_interactive_screenshot",
        _runner_raises_systemexit,
    )

    with _build_client() as client:
        response = client.post(INTERACTIVE_SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == 500
    payload = response.json()
    assert payload["success"] is False
    assert "aborted" in payload["error"].lower()


@pytest.mark.unit
def test_interactive_screenshot_returns_cropped_image_data(monkeypatch):
    monkeypatch.setattr(system_router_module, "_is_loopback_request", lambda _request: True)
    monkeypatch.setattr(system_router_module.sys, "platform", "darwin")

    def _fake_run(output_path: str):
        Image.new("RGB", (64, 48), (32, 128, 224)).save(output_path, format="PNG")
        return 0, ""

    monkeypatch.setattr(
        system_router_module,
        "_run_macos_interactive_screenshot",
        _fake_run,
    )

    with _build_client() as client:
        response = client.post(INTERACTIVE_SCREENSHOT_ENDPOINT, headers=_local_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    assert payload["interactive"] is True
    assert payload["size"] > 0
    assert payload["data"].startswith("data:image/jpeg;base64,")
    assert response.headers["Cache-Control"] == "no-store, no-cache, must-revalidate, max-age=0"
