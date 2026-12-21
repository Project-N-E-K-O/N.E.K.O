# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Backend screenshot + window title endpoints (/screenshot,
/screenshot/interactive, /get_window_title).

Split out of the former monolithic ``main_routers/system_router.py``.
"""

from ._shared import (
    _is_loopback_request,
    _is_remote_backend_deployment,
    _json_no_store_response,
    _set_no_store_headers,
    _validate_local_mutation_request,
    logger,
    router,
)
import os
import sys
import asyncio
import base64
import shutil
import subprocess
import tempfile
from fastapi import Request
from fastapi.responses import JSONResponse
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError
from utils import capture_bridge
from utils.desktop_capture import capture_desktop_screenshot
from utils.pyautogui_diagnostics import classify_pyautogui_import_error
from utils.screenshot_utils import (
    compress_screenshot,
    COMPRESS_TARGET_HEIGHT,
    COMPRESS_JPEG_QUALITY,
)


def _run_macos_interactive_screenshot(output_path: str) -> tuple[int, str]:
    cmd = shutil.which("screencapture")
    if not cmd:
        raise FileNotFoundError("screencapture not found")
    completed = subprocess.run(
        [cmd, "-i", "-s", "-x", output_path],
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode, (completed.stderr or "").strip()


def _image_path_to_jpeg_data_url(image_path: str) -> tuple[str, int]:
    with Image.open(image_path) as shot:
        if shot.mode in ("RGBA", "LA", "P"):
            shot = shot.convert("RGB")
        jpg_bytes = compress_screenshot(
            shot,
            target_h=COMPRESS_TARGET_HEIGHT,
            quality=COMPRESS_JPEG_QUALITY,
        )
    b64 = base64.b64encode(jpg_bytes).decode("utf-8")
    return f"data:image/jpeg;base64,{b64}", len(jpg_bytes)


def _is_interactive_screenshot_canceled(platform_name: str, returncode: int, stderr: str, file_size: int) -> bool:
    if file_size > 0:
        return False
    normalized_stderr = str(stderr or "").strip()
    if returncode == 0:
        return True
    if platform_name == "darwin":
        return returncode == 1
    return returncode == 1 and not normalized_stderr


def _format_backend_screenshot_error(exc: Exception) -> str:
    text = str(exc or "").strip()
    lower = text.lower()
    if sys.platform.startswith("linux") and "gnome-screenshot" in lower and not shutil.which("gnome-screenshot"):
        return "gnome-screenshot not installed; install it with: sudo apt install gnome-screenshot"
    if "pillow" in lower:
        try:
            Image.new("RGB", (1, 1))
            if "gnome-screenshot" in lower:
                return "gnome-screenshot not installed; install it with: sudo apt install gnome-screenshot"
        except Exception:
            pass
    return text or type(exc).__name__


class _InteractiveScreenshotOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selection_only: StrictBool = False
    copy_to_clipboard: StrictBool = True
    session_timeout_ms: int = Field(default=300000, ge=10000, le=300000, strict=True)
    lanlan_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=capture_bridge.MAX_CHARACTER_NAME_LEN,
        strict=True,
    )


_INTERACTIVE_SCREENSHOT_TRANSPORT_MARGIN_SECONDS = 5.0


async def _capture_windows_interactive_screenshot(request: Request) -> JSONResponse:
    raw_body = await request.body()
    if raw_body:
        try:
            options = _InteractiveScreenshotOptions.model_validate_json(raw_body)
        except ValidationError:
            return _json_no_store_response(
                {"success": False, "error": "validation_error"},
                status_code=422,
            )
    else:
        options = _InteractiveScreenshotOptions()

    target_character = options.lanlan_name
    has_region_client = (
        capture_bridge.has_region_capture_client()
        if target_character is None
        else capture_bridge.has_region_capture_client(target_character)
    )
    if not has_region_client:
        return _json_no_store_response(
            {"success": False, "error": "no_renderer"},
            status_code=503,
        )

    try:
        capture_payload = {
            "selection_only": options.selection_only,
            "copy_to_clipboard": options.copy_to_clipboard,
            "session_timeout_ms": options.session_timeout_ms,
        }
        if target_character is not None:
            capture_payload["lanlan_name"] = target_character
        result = await capture_bridge.request_capture_region(
            capture_payload,
            timeout=(
                options.session_timeout_ms / 1000.0
                + _INTERACTIVE_SCREENSHOT_TRANSPORT_MARGIN_SECONDS
            ),
        )
    except capture_bridge.CaptureBridgeError as exc:
        message = str(exc)
        if message in {"capture_busy", "interactive_capture_busy", "SCREENSHOT_BUSY"}:
            return _json_no_store_response(
                {"success": False, "error": "capture_busy"},
                status_code=409,
            )
        if "timeout" in message.lower():
            return _json_no_store_response(
                {"success": False, "error": "renderer_timeout"},
                status_code=504,
            )
        if message in {
            "no renderer available",
            "unavailable",
            "SCREEN_CAPTURE_UNAVAILABLE",
        }:
            return _json_no_store_response(
                {"success": False, "error": "no_renderer"},
                status_code=503,
            )
        return _json_no_store_response(
            {"success": False, "error": "bridge_error"},
            status_code=502,
        )

    if result.get("canceled") is True:
        return _json_no_store_response({"success": False, "canceled": True})
    image = result.get("image")
    if not isinstance(image, str) or not image:
        return _json_no_store_response(
            {"success": False, "error": "empty_image"},
            status_code=502,
        )
    return _json_no_store_response(
        {"success": True, "data": image, "interactive": True}
    )


@router.get('/get_window_title')
async def get_window_title_api():
    """
    Get the title of the currently active window (Windows only).
    """
    try:
        from utils.web_scraper import get_active_window_title
        title = get_active_window_title()
        if title:
            return JSONResponse({"success": True, "window_title": title})
        return JSONResponse({"success": False, "window_title": None})
    except Exception as e:
        logger.error(f"获取窗口标题失败: {e}")
        return JSONResponse({"success": False, "window_title": None})


@router.post('/screenshot')
async def backend_screenshot(request: Request):
    """
    One-shot backend screenshot fallback for explicit screenshot/proactive-vision
    requests. Continuous screen sharing must keep using the user-selected
    client-side capture path and must not poll this endpoint because system
    screenshot helpers can produce visible/audible feedback and cannot preserve a
    selected-window boundary.
    Security restriction: only requests from loopback addresses are allowed. Returns a JPEG base64 DataURL.
    """
    validation_error = _validate_local_mutation_request(
        request,
        error_defaults={"success": False},
    )
    if validation_error is not None:
        _set_no_store_headers(validation_error)
        return validation_error

    if not _is_loopback_request(request):
        return _json_no_store_response({"success": False, "error": "only available from localhost"}, status_code=403)

    if _is_remote_backend_deployment():
        return _json_no_store_response(
            {"success": False, "error": "backend is configured as remote (NEKO_ACTIVITY_TRACKER_REMOTE); local screenshot disabled"},
            status_code=501,
        )

    if not sys.platform.startswith("linux"):
        try:
            import pyautogui
        except Exception as exc:
            reason = classify_pyautogui_import_error(exc, platform_name=sys.platform)
            logger.error(
                "后端截图初始化失败: reason=%s, error_type=%s",
                reason,
                type(exc).__name__,
            )
            return _json_no_store_response(
                {
                    "success": False,
                    "error": "pyautogui unavailable",
                    "reason": reason,
                },
                status_code=501,
            )

    try:
        def _capture_rgb_screenshot():
            shot = capture_desktop_screenshot()
            if shot.mode in ('RGBA', 'LA', 'P'):
                shot = shot.convert('RGB')
            return shot

        shot = await asyncio.to_thread(_capture_rgb_screenshot)

        # macOS black-screen detection only: pyautogui returns all-black images without Screen Recording permission.
        # On Windows/Linux, all-black screenshots can be valid content and must not be blocked.
        if sys.platform == "darwin":
            # Low-resolution sampling: resize to 16x16 and inspect PIL extrema, avoiding a full NumPy array's memory cost.
            try:
                thumb = shot.resize((16, 16))
                extrema = thumb.getextrema()  # ((min_r, max_r), (min_g, max_g), (min_b, max_b))
                if all(mx <= 1 for _, mx in extrema):
                    logger.warning("后端截图检测到全黑图片，可能缺少 Screen Recording 权限")
                    return _json_no_store_response(
                        {"success": False, "error": "screenshot is blank (Screen Recording permission may be denied)"},
                        status_code=403,
                    )
            except Exception:
                logger.debug("macOS blank-screen detection failed, skipping check", exc_info=True)

        jpg_bytes = await asyncio.to_thread(
            compress_screenshot, shot, target_h=COMPRESS_TARGET_HEIGHT, quality=COMPRESS_JPEG_QUALITY,
        )
        b64 = base64.b64encode(jpg_bytes).decode('utf-8')
        data_url = f"data:image/jpeg;base64,{b64}"
        return _json_no_store_response({"success": True, "data": data_url, "size": len(jpg_bytes)})
    except Exception as e:
        error_message = _format_backend_screenshot_error(e)
        logger.error(f"后端截图失败: {error_message}")
        return _json_no_store_response({"success": False, "error": error_message}, status_code=500)


@router.post('/screenshot/interactive')
async def backend_interactive_screenshot(request: Request):
    """
    System-native interactive screenshot: preferred by the chat screenshot button.
    Current implementation:
      - macOS: `screencapture` system-level region selection
      - Windows: local full-desktop overlay region selection
    Returns a JPEG DataURL of the user's selection.
    Security restrictions:
      - only requests from loopback addresses are allowed;
      - any request carrying `Origin` or `Referer` (i.e. coming from a browser)
        must still pass the local-mutation CSRF/origin checks, preventing
        arbitrary pages from blind-POSTing localhost to pop up the native
        selection UI (a localhost CSRF);
      - pure server-side loopback calls without `Origin`/`Referer` may skip
        CSRF, reserved for curl / local scripts / tests.
    """
    if not _is_loopback_request(request):
        return _json_no_store_response({"success": False, "error": "only available from localhost"}, status_code=403)

    # Detect browser requests from original header presence, not normalized _get_request_origin output.
    # It normalizes `Origin: null` (sandboxed iframe / file:// / data:) and invalid Referer to empty strings,
    # allowing malicious pages to bypass CSRF checks by deliberately sending Origin: null from sandboxed iframes.
    if request.headers.get("origin") is not None or request.headers.get("referer") is not None:
        validation_error = _validate_local_mutation_request(
            request,
            error_defaults={"success": False},
        )
        if validation_error is not None:
            _set_no_store_headers(validation_error)
            return validation_error

    if _is_remote_backend_deployment():
        return _json_no_store_response(
            {"success": False, "error": "backend is configured as remote (NEKO_ACTIVITY_TRACKER_REMOTE); local interactive screenshot disabled"},
            status_code=501,
        )

    if sys.platform == "darwin":
        runner = _run_macos_interactive_screenshot
    elif sys.platform == "win32":
        return await _capture_windows_interactive_screenshot(request)
    else:
        return _json_no_store_response(
            {"success": False, "error": "interactive screenshot is only supported on macOS or Windows"},
            status_code=501,
        )

    fd, tmp_path = tempfile.mkstemp(prefix="neko-interactive-shot-", suffix=".png")
    os.close(fd)
    try:
        try:
            os.unlink(tmp_path)
        except FileNotFoundError:
            pass

        returncode, stderr = await asyncio.to_thread(runner, tmp_path)
        file_exists = os.path.exists(tmp_path)
        file_size = os.path.getsize(tmp_path) if file_exists else 0

        if _is_interactive_screenshot_canceled(sys.platform, returncode, stderr, file_size):
            logger.info("系统原生交互截图已取消(returncode=%s, stderr=%s)", returncode, stderr)
            return _json_no_store_response({"success": False, "canceled": True}, status_code=200)

        if file_size <= 0:
            error_message = str(stderr or "").strip() or f"interactive screenshot failed with returncode {returncode}"
            logger.warning(
                "系统原生交互截图失败且未生成文件(returncode=%s, stderr=%s)",
                returncode,
                stderr,
            )
            return _json_no_store_response(
                {"success": False, "canceled": False, "error": error_message},
                status_code=500,
            )

        data_url, jpg_size = await asyncio.to_thread(_image_path_to_jpeg_data_url, tmp_path)
        return _json_no_store_response({
            "success": True,
            "data": data_url,
            "size": jpg_size,
            "interactive": True,
        })
    except FileNotFoundError as e:
        logger.warning("系统原生交互截图不可用: %s", e)
        return _json_no_store_response({"success": False, "error": str(e)}, status_code=501)
    except SystemExit as e:
        # In environments like Nuitka, missing optional dependencies can raise SystemExit as a sentinel (a BaseException,
        # not Exception). Uncaught, it escapes an asyncio worker thread and crashes the whole backend
        # and Electron shell. Convert it to an ordinary 500 so the frontend can continue its fallback chain.
        logger.error("系统原生交互截图 runner 抛 SystemExit: %s", e)
        return _json_no_store_response(
            {"success": False, "error": f"interactive screenshot runner aborted: {e}"},
            status_code=500,
        )
    except Exception as e:
        logger.error(f"系统原生交互截图失败: {e}")
        return _json_no_store_response({"success": False, "error": str(e)}, status_code=500)
    finally:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            logger.debug("清理交互截图临时文件失败: %s", tmp_path, exc_info=True)
