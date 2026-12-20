from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx2 as httpx
import pytest
from fastapi import HTTPException

from main_routers.cookies_login_router import (
    _get_xhh_qr_code,
    _poll_xhh_qr_login,
    validate_platform_fields,
)
from utils import cookies_login
from utils.cookies_login import PlatformLoginManager, _read_encryption_key, _write_encryption_key
from utils.cookies_login import validate_cookies


def test_xhh_credential_tab_is_present():
    template = Path("templates/cookies_login.html").read_text(encoding="utf-8")

    assert "switchTab('xhh', this)" in template
    assert 'data-i18n="cookiesLogin.xhh"' in template
    assert "static_asset_version | default('0')" in template


def test_qqmusic_credential_tab_and_required_fields_are_present():
    template = Path("templates/cookies_login.html").read_text(encoding="utf-8")
    script = Path("static/js/cookies_login.js").read_text(encoding="utf-8")

    assert "switchTab('qqmusic', this)" in template
    assert "'qqmusic': {" in script
    assert "key: 'uin'" in script
    assert "key: 'qqmusic_key'" in script

    for locale_path in Path("static/locales").glob("*.json"):
        cookies_login = json.loads(locale_path.read_text(encoding="utf-8"))["cookiesLogin"]
        assert cookies_login["qqmusic"].strip(), locale_path
        assert cookies_login["instructions"]["qqmusic"].strip(), locale_path
        assert cookies_login["fields"]["qqmusicUin"]["label"] == "uin", locale_path
        assert cookies_login["fields"]["qqmusicKey"]["label"] == "qqmusic_key", locale_path

    validate_platform_fields("qqmusic", {"uin": "o123", "qqmusic_key": "secret"})
    with pytest.raises(HTTPException, match="qqmusic_key"):
        validate_platform_fields("qqmusic", {"uin": "o123"})


def test_xhh_local_save_failure_message_is_localized():
    for locale_path in Path("static/locales").glob("*.json"):
        locale = json.loads(locale_path.read_text(encoding="utf-8"))
        message = locale["cookiesLogin"]["qrLogin"]["localSaveFailed"]
        assert isinstance(message, str) and message.strip(), locale_path


def _response_with_cookies(cookies: dict[str, str]) -> httpx.Response:
    response = httpx.Response(200, request=httpx.Request("GET", "https://example.test"))
    for key, value in cookies.items():
        response.cookies.set(key, value)
    return response


def test_xhh_manual_credentials_require_core_fields():
    validate_platform_fields(
        "xhh", {"user_heybox_id": "123", "user_pkey": "secret"}
    )
    assert validate_cookies(
        "xhh", {"user_heybox_id": "123", "user_pkey": "secret"}
    )

    with pytest.raises(HTTPException, match="user_pkey"):
        validate_platform_fields("xhh", {"user_heybox_id": "123"})
    assert not validate_cookies("xhh", {"user_heybox_id": "123"})


def test_xhh_request_params_use_login_manager_entrypoint():
    params = PlatformLoginManager().build_request_params(
        "xhh",
        "/account/qr_state/",
        extra={"qr": "1"},
    )

    assert params["qr"] == "1"
    assert params["hkey"]
    assert params["nonce"]


def test_xhh_encryption_key_uses_raw_key_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(cookies_login, "CONFIG_DIR", tmp_path)
    key_file = cookies_login.get_cookie_key_file("xhh")
    key = b"test-fernet-key"

    _write_encryption_key("xhh", key_file, key)

    assert key_file == tmp_path / "xhh_key.key"
    assert _read_encryption_key("xhh", key_file) == key
    assert key_file.read_bytes() == key
    assert not (tmp_path / "xhh_key.json").exists()


def test_xhh_encrypted_credentials_round_trip_with_raw_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    cookie_file = tmp_path / "xhh_cookies.json"
    key_file = tmp_path / "xhh_key.key"
    monkeypatch.setattr(cookies_login, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(
        cookies_login,
        "COOKIE_FILES",
        {"xhh": cookie_file},
    )
    credentials = {"user_heybox_id": "123", "user_pkey": "secret"}

    assert cookies_login.save_cookies_to_file("xhh", credentials)
    assert key_file.exists()
    assert not (tmp_path / "xhh_key.json").exists()
    assert cookies_login.load_cookies_from_file("xhh") == credentials


@pytest.mark.asyncio
async def test_get_xhh_qr_code_extracts_state_and_renders_image():
    payload = {
        "status": "ok",
        "result": {
            "qr_url": "https://www.xiaoheihe.cn/qr?state=abc&os_type=web",
            "expire": 120,
        },
    }
    with patch(
        "main_routers.cookies_login_router._request_xhh_qr",
        new=AsyncMock(return_value=(_response_with_cookies({}), payload)),
    ):
        result = await _get_xhh_qr_code()

    assert result["success"] is True
    assert result["data"]["qrcode_key"] == "state=abc&os_type=web"
    assert result["data"]["timeout"] == 120
    assert result["data"]["qrcode_image"].startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_poll_xhh_qr_reports_waiting_state():
    payload = {"status": "ok", "result": {"error": "pending", "error_msg": "等待扫码"}}
    with patch(
        "main_routers.cookies_login_router._request_xhh_qr",
        new=AsyncMock(return_value=(_response_with_cookies({}), payload)),
    ):
        result = await _poll_xhh_qr_login("state=abc")

    assert result == {
        "success": False,
        "data": {"code": "pending", "status": "waiting", "message": "等待扫码"},
    }


@pytest.mark.asyncio
async def test_poll_xhh_qr_rejects_top_level_error_before_waiting_state():
    payload = {"status": "error", "msg": "服务暂不可用"}
    with patch(
        "main_routers.cookies_login_router._request_xhh_qr",
        new=AsyncMock(return_value=(_response_with_cookies({}), payload)),
    ):
        with pytest.raises(HTTPException) as exc_info:
            await _poll_xhh_qr_login("state=abc")

    assert exc_info.value.status_code == 502
    assert exc_info.value.detail == "服务暂不可用"


@pytest.mark.asyncio
async def test_poll_xhh_qr_saves_and_returns_credentials():
    response = _response_with_cookies(
        {"user_heybox_id": "123", "user_pkey": "secret"}
    )
    payload = {"status": "ok", "result": {"error": "ok", "nickname": "盒友"}}
    with patch(
        "main_routers.cookies_login_router._request_xhh_qr",
        new=AsyncMock(return_value=(response, payload)),
    ), patch(
        "main_routers.cookies_login_router.save_cookies_to_file",
        return_value=True,
    ) as save_mock:
        result = await _poll_xhh_qr_login("state=abc")

    assert result["success"] is True
    assert result["data"]["status"] == "success"
    assert result["data"]["local_save_failed"] is False
    save_mock.assert_called_once_with(
        "xhh",
        {
            "user_heybox_id": "123",
            "user_pkey": "secret",
        },
    )


@pytest.mark.asyncio
async def test_poll_xhh_qr_returns_credentials_when_local_save_fails():
    response = _response_with_cookies(
        {"user_heybox_id": "123", "user_pkey": "secret"}
    )
    payload = {"status": "ok", "result": {"error": "ok", "nickname": "盒友"}}
    with patch(
        "main_routers.cookies_login_router._request_xhh_qr",
        new=AsyncMock(return_value=(response, payload)),
    ), patch(
        "main_routers.cookies_login_router.save_cookies_to_file",
        return_value=False,
    ), patch("main_routers.cookies_login_router.logger.warning") as warning_mock:
        result = await _poll_xhh_qr_login("state=abc")

    assert result["success"] is True
    assert result["data"]["local_save_failed"] is True
    warning_mock.assert_called_once_with("⚠️ 小黑盒登录凭证自动保存失败 (不影响登录)")
    assert result["data"]["cookies"] == {
        "user_heybox_id": "123",
        "user_pkey": "secret",
    }


@pytest.mark.asyncio
async def test_poll_xhh_qr_logs_once_when_local_save_raises():
    response = _response_with_cookies(
        {"user_heybox_id": "123", "user_pkey": "secret"}
    )
    payload = {"status": "ok", "result": {"error": "ok", "nickname": "盒友"}}
    with patch(
        "main_routers.cookies_login_router._request_xhh_qr",
        new=AsyncMock(return_value=(response, payload)),
    ), patch(
        "main_routers.cookies_login_router.save_cookies_to_file",
        side_effect=OSError("disk full"),
    ), patch("main_routers.cookies_login_router.logger.warning") as warning_mock:
        result = await _poll_xhh_qr_login("state=abc")

    assert result["success"] is True
    assert result["data"]["local_save_failed"] is True
    warning_mock.assert_called_once_with(
        "⚠️ 小黑盒登录凭证自动保存异常 (不影响登录): OSError"
    )


def test_encrypted_cookie_and_key_writes_are_atomic_and_keep_0o600(tmp_path, monkeypatch):
    """F0527: failed encrypted save or key write preserves existing bytes and sets 0o600 on POSIX."""
    import os
    import stat
    import sys

    monkeypatch.setattr(cookies_login, "CONFIG_DIR", tmp_path)
    cookie_file = tmp_path / "xhh_cookies.json"
    monkeypatch.setitem(cookies_login.COOKIE_FILES, "xhh", cookie_file)

    assert cookies_login._save_cookies_to_file_uncached(
        "xhh", {"user_heybox_id": "111", "user_pkey": "old-secret"}, encrypt=True
    ) is True
    key_file = cookies_login.get_cookie_key_file("xhh")
    original_cipher = cookie_file.read_bytes()
    original_key = key_file.read_bytes()

    if sys.platform != "win32":
        assert stat.S_IMODE(cookie_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600

    # Inject os.replace failure during encrypted cookie save -> old ciphertext stays intact.
    def fail_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr("utils.file_utils.os.replace", fail_replace)
    assert cookies_login._save_cookies_to_file_uncached(
        "xhh", {"user_heybox_id": "222", "user_pkey": "new-secret"}, encrypt=True
    ) is False
    assert cookie_file.read_bytes() == original_cipher
    assert list(tmp_path.glob("*.tmp")) == []

    # Inject os.replace failure during key write -> old key bytes stay intact.
    with pytest.raises(OSError, match="disk full"):
        _write_encryption_key("xhh", key_file, b"new-key-bytes")
    assert key_file.read_bytes() == original_key
    assert list(tmp_path.glob("*.tmp")) == []
    assert os.path.exists(cookie_file)

