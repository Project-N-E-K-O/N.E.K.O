from __future__ import annotations

import asyncio
import base64
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from utils import screenshot_store

# 1x1 transparent PNG.
_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
_PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(_PNG_BYTES).decode("ascii")


class _ConfigManager:
    def __init__(self, live2d_dir: Path) -> None:
        self.live2d_dir = live2d_dir


def _age(path: Path, days: int) -> None:
    timestamp = (datetime.now(timezone.utc) - timedelta(days=days)).timestamp()
    os.utime(path, (timestamp, timestamp))


def test_save_writes_decoded_image_next_to_live2d(tmp_path: Path) -> None:
    manager = _ConfigManager(tmp_path / "models" / "live2d")

    saved = screenshot_store.save_data_url_image(_PNG_DATA_URL, config_manager=manager)

    assert saved.parent == tmp_path / "models" / "Pictures"
    assert saved.name.startswith(screenshot_store.SCREENSHOT_PREFIX)
    assert saved.suffix == ".png"
    assert saved.read_bytes() == _PNG_BYTES


def test_save_falls_back_to_home_pictures(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(screenshot_store.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(screenshot_store, "_app_name", lambda: "N.E.K.O")

    saved = screenshot_store.save_data_url_image(_PNG_DATA_URL)

    assert saved.parent == tmp_path / "N.E.K.O" / "Pictures"


def test_save_rejects_non_image_payload() -> None:
    with pytest.raises(ValueError):
        screenshot_store.save_data_url_image("data:text/plain;base64,aGVsbG8=")


def test_save_rejects_oversized_payload(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(screenshot_store, "MAX_IMAGE_BYTES", 8)
    manager = _ConfigManager(tmp_path / "live2d")

    with pytest.raises(ValueError):
        screenshot_store.save_data_url_image(_PNG_DATA_URL, config_manager=manager)


def test_purge_only_removes_expired_prefixed_files(tmp_path: Path) -> None:
    expired = tmp_path / f"{screenshot_store.SCREENSHOT_PREFIX}expired.png"
    fresh = tmp_path / f"{screenshot_store.SCREENSHOT_PREFIX}fresh.png"
    user_file = tmp_path / "holiday.png"
    for path in (expired, fresh, user_file):
        path.write_bytes(b"x")
    _age(expired, 8)
    _age(fresh, 1)
    _age(user_file, 30)

    removed = screenshot_store.purge_expired_screenshots(tmp_path, retention_days=7)

    assert removed == 1
    assert not expired.exists()
    assert fresh.exists()
    assert user_file.exists()


def test_purge_removes_expired_orphan_tmp_files_only(tmp_path: Path) -> None:
    expired_tmp = tmp_path / f".{screenshot_store.SCREENSHOT_PREFIX}20260101_000000_deadbeef.png.tmp"
    fresh_tmp = tmp_path / f".{screenshot_store.SCREENSHOT_PREFIX}20260108_000000_cafebabe.png.tmp"
    unrelated_tmp = tmp_path / ".other_capture.png.tmp"
    for path in (expired_tmp, fresh_tmp, unrelated_tmp):
        path.write_bytes(b"x")
    _age(expired_tmp, 8)
    _age(fresh_tmp, 1)
    _age(unrelated_tmp, 30)

    removed = screenshot_store.purge_expired_screenshots(tmp_path, retention_days=7)

    assert removed == 1
    assert not expired_tmp.exists()
    assert fresh_tmp.exists()
    assert unrelated_tmp.exists()


def test_existing_dirs_are_not_created(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(screenshot_store.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(screenshot_store, "_app_name", lambda: "N.E.K.O")

    assert screenshot_store.existing_screenshot_dirs() == []

    pictures = tmp_path / "N.E.K.O" / "Pictures"
    pictures.mkdir(parents=True)
    assert screenshot_store.existing_screenshot_dirs() == [pictures]


def test_existing_dirs_covers_fallback_when_preferred_is_unwritable(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setattr(screenshot_store.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(screenshot_store, "_app_name", lambda: "N.E.K.O")
    preferred = tmp_path / "models" / "Pictures"
    fallback = tmp_path / "N.E.K.O" / "Pictures"
    preferred.mkdir(parents=True)
    fallback.mkdir(parents=True)
    manager = _ConfigManager(tmp_path / "models" / "live2d")

    monkeypatch.setattr(
        screenshot_store,
        "_is_writable",
        lambda directory: Path(directory) == fallback,
    )

    assert screenshot_store.resolve_screenshot_dir(manager) == fallback
    # The janitor must still see both folders: captures written while the
    # preferred folder was unwritable live in the fallback.
    assert screenshot_store.existing_screenshot_dirs(manager) == [preferred, fallback]


def test_existing_dirs_skips_retained_source(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(screenshot_store.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(screenshot_store, "_app_name", lambda: "N.E.K.O")
    manager = _ConfigManager(tmp_path / "new" / "live2d")
    current = tmp_path / "new" / "Pictures"
    current.mkdir(parents=True)
    retained = tmp_path / "old"
    (retained / "Pictures").mkdir(parents=True)

    from utils.storage import migration as migration_module

    monkeypatch.setattr(
        migration_module,
        "load_storage_migration",
        lambda config_manager=None, **_kwargs: {"retained_source_root": str(retained)},
    )

    assert screenshot_store.existing_screenshot_dirs(manager) == [current]


def test_fallback_skips_retained_source_when_home_root_was_migrated(
    tmp_path: Path, monkeypatch,
) -> None:
    monkeypatch.setattr(screenshot_store.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(screenshot_store, "_app_name", lambda: "N.E.K.O")
    manager = _ConfigManager(tmp_path / "new" / "live2d")
    current = tmp_path / "new" / "Pictures"
    current.mkdir(parents=True)
    home_root = tmp_path / "N.E.K.O"
    (home_root / "Pictures").mkdir(parents=True)

    from utils.storage import migration as migration_module

    monkeypatch.setattr(
        migration_module,
        "load_storage_migration",
        lambda config_manager=None, **_kwargs: {"retained_source_root": str(home_root)},
    )

    assert screenshot_store.existing_screenshot_dirs(manager) == [current]

    # When the active preferred root is unwritable, resolve_screenshot_dir must
    # not fall back into the retained source root either.
    monkeypatch.setattr(screenshot_store, "_is_writable", lambda _directory: False)
    with pytest.raises(OSError):
        screenshot_store.resolve_screenshot_dir(manager)

    # If the user migrated back so the active root itself is home_root, keep it.
    migrated_back = _ConfigManager(home_root / "live2d")
    assert screenshot_store.existing_screenshot_dirs(migrated_back) == [home_root / "Pictures"]


def test_local_save_setting_defaults_off(monkeypatch) -> None:
    from utils import config_manager as config_module

    monkeypatch.setattr(
        config_module,
        "load_json_config",
        lambda filename, default=None: default,
    )

    assert screenshot_store.is_local_save_enabled() is False


def test_local_save_setting_reads_saved_value(monkeypatch) -> None:
    from utils import config_manager as config_module

    monkeypatch.setattr(
        config_module,
        "load_json_config",
        lambda filename, default=None: {"enabled": True},
    )

    assert screenshot_store.is_local_save_enabled() is True


def test_set_local_save_enabled_persists(monkeypatch) -> None:
    from utils import config_manager as config_module

    saved: dict = {}
    monkeypatch.setattr(
        config_module,
        "save_json_config",
        lambda filename, data: saved.update(data),
    )

    screenshot_store.set_local_save_enabled(True)

    assert saved == {"enabled": True}


def test_save_prunes_expired_captures(tmp_path: Path) -> None:
    manager = _ConfigManager(tmp_path / "live2d")
    pictures = tmp_path / "Pictures"
    pictures.mkdir()
    expired = pictures / f"{screenshot_store.SCREENSHOT_PREFIX}expired.png"
    expired.write_bytes(b"x")
    _age(expired, 8)

    screenshot_store.save_data_url_image(_PNG_DATA_URL, config_manager=manager)

    assert not expired.exists()


@pytest.mark.asyncio
async def test_router_offloads_setting_reads_to_worker_thread(tmp_path: Path, monkeypatch) -> None:
    from main_routers import screenshot_router

    offloaded: list[object] = []
    real_to_thread = asyncio.to_thread

    async def _recording_to_thread(func, /, *args, **kwargs):
        offloaded.append(func)
        return await real_to_thread(func, *args, **kwargs)

    enabled_state = {"value": True}
    janitor_calls: list[object] = []
    manager = _ConfigManager(tmp_path / "live2d")

    monkeypatch.setattr(screenshot_router.asyncio, "to_thread", _recording_to_thread)
    monkeypatch.setattr(screenshot_router, "_is_remote_backend_deployment", lambda: False)
    monkeypatch.setattr(screenshot_router, "_is_loopback_request", lambda _req: True)
    monkeypatch.setattr(screenshot_router, "_is_same_origin_browser", lambda _req: True)
    monkeypatch.setattr(screenshot_router, "is_local_save_enabled", lambda: enabled_state["value"])
    monkeypatch.setattr(screenshot_router, "get_config_manager", lambda: manager)
    monkeypatch.setattr(screenshot_router, "start_screenshot_janitor", lambda cm: janitor_calls.append(cm) or True)

    fake_request = object()

    avail = await screenshot_router.screenshot_available(fake_request)
    assert avail == {"available": True, "enabled": True}

    settings = await screenshot_router.get_screenshot_settings(fake_request)
    assert settings == {"success": True, "enabled": True}

    save_resp = await screenshot_router.save_screenshot(
        screenshot_router.SaveScreenshotRequest(data=_PNG_DATA_URL),
        fake_request,
    )
    assert save_resp["success"] is True
    assert Path(save_resp["path"]).is_file()
    assert janitor_calls == [manager]

    enabled_state["value"] = False
    disabled_resp = await screenshot_router.save_screenshot(
        screenshot_router.SaveScreenshotRequest(data=_PNG_DATA_URL),
        fake_request,
    )
    assert disabled_resp.status_code == 403
    assert json.loads(disabled_resp.body) == {"success": False, "error": "disabled"}

    assert offloaded.count(screenshot_router.is_local_save_enabled) == 4
    assert offloaded.count(screenshot_router.save_data_url_image) == 1


@pytest.mark.asyncio
async def test_router_available_skips_setting_read_when_unavailable(monkeypatch) -> None:
    from main_routers import screenshot_router

    def _unexpected_read() -> bool:
        raise AssertionError("unavailable probe must not read local screenshot settings")

    monkeypatch.setattr(screenshot_router, "_is_remote_backend_deployment", lambda: False)
    monkeypatch.setattr(screenshot_router, "_is_loopback_request", lambda _req: False)
    monkeypatch.setattr(screenshot_router, "_is_same_origin_browser", lambda _req: True)
    monkeypatch.setattr(screenshot_router, "is_local_save_enabled", _unexpected_read)

    result = await screenshot_router.screenshot_available(object())
    assert result == {"available": False, "enabled": False}


@pytest.mark.asyncio
async def test_router_rejects_declared_remote_backend_deployment(monkeypatch) -> None:
    from main_routers import screenshot_router

    def _unexpected_io(*_args, **_kwargs):
        raise AssertionError("declared remote backend must not read or write local screenshots")

    monkeypatch.setattr(screenshot_router, "_is_remote_backend_deployment", lambda: True)
    monkeypatch.setattr(screenshot_router, "_is_loopback_request", lambda _req: True)
    monkeypatch.setattr(screenshot_router, "_is_same_origin_browser", lambda _req: True)
    monkeypatch.setattr(screenshot_router, "is_local_save_enabled", _unexpected_io)
    monkeypatch.setattr(screenshot_router, "set_local_save_enabled", _unexpected_io)
    monkeypatch.setattr(screenshot_router, "save_data_url_image", _unexpected_io)

    fake_request = object()

    avail = await screenshot_router.screenshot_available(fake_request)
    assert avail == {"available": False, "enabled": False}

    get_resp = await screenshot_router.get_screenshot_settings(fake_request)
    assert get_resp.status_code == 403
    assert json.loads(get_resp.body) == {"success": False, "error": "local_access_required"}

    post_settings_resp = await screenshot_router.update_screenshot_settings(
        screenshot_router.ScreenshotSettingsRequest(enabled=True),
        fake_request,
    )
    assert post_settings_resp.status_code == 403
    assert json.loads(post_settings_resp.body) == {"success": False, "error": "local_access_required"}

    save_resp = await screenshot_router.save_screenshot(
        screenshot_router.SaveScreenshotRequest(data=_PNG_DATA_URL),
        fake_request,
    )
    assert save_resp.status_code == 403
    assert json.loads(save_resp.body) == {"success": False, "error": "local_access_required"}
