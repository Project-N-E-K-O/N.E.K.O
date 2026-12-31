import asyncio
import copy
import importlib
import sys
import json
import re
import shutil
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi.responses import JSONResponse

from main_routers.shared_state import init_shared_state


def _make_role_state_for_test(session_managers: dict) -> dict:
    """See tests/unit/test_character_memory_regression.py for rationale."""
    from app.main_server import RoleState, _SyncMessageQueue
    return {
        name: RoleState(
            sync_message_queue=_SyncMessageQueue(),
            websocket_lock=asyncio.Lock(),
            session_manager=session_manager,
        )
        for name, session_manager in session_managers.items()
    }


@pytest.mark.unit
@pytest.mark.asyncio
async def test_detail_rechecks_snapshot_if_import_finishes_during_enrichment(monkeypatch):
    module = importlib.import_module("main_routers.cloudsave_router")
    busy = module.Counter({"A": 1})
    monkeypatch.setattr(module, "_character_downloads", busy)
    monkeypatch.setattr(module, "get_config_manager", lambda: None)
    monkeypatch.setattr(module, "_build_steam_autocloud_payload", lambda _: {})
    monkeypatch.setattr(module, "build_cloudsave_character_detail", lambda *_: {
        "item": {"relation_state": "matched" if busy["A"] else "diverged"},
    })

    async def finish_rollback(payload):
        busy.clear()
        return payload

    monkeypatch.setattr(module, "_enrich_cloudsave_payload_with_workshop_status", finish_rollback)
    detail = await module.get_cloudsave_character_detail("A")
    assert not detail.get("download_in_progress")
    assert detail["item"]["relation_state"] == "diverged"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["detail", "workshop", "steam"])
async def test_committed_download_survives_optional_status_failures(monkeypatch, failure):
    module = importlib.import_module("main_routers.cloudsave_router")
    result = {"detail": {"item": {"character_name": "A"}}, "backup_path": "backup"}
    monkeypatch.setattr(module, "get_config_manager", lambda: None)
    monkeypatch.setattr(module, "is_cloudsave_provider_available", lambda _: True)
    monkeypatch.setattr(module, "_download_cloudsave_character", AsyncMock(return_value=result))

    refreshed = {"item": {"character_name": "A", "refreshed": True}}
    enriched = {"item": {**refreshed["item"], "workshop": True}}
    detail = Mock(return_value=refreshed)
    workshop = AsyncMock(return_value=enriched)
    steam = Mock(return_value={"available": True})
    failing = {"detail": detail, "workshop": workshop, "steam": steam}[failure]
    failing.side_effect = RuntimeError("status unavailable")
    monkeypatch.setattr(module, "build_cloudsave_character_detail", detail)
    monkeypatch.setattr(module, "_enrich_cloudsave_payload_with_workshop_status", workshop)
    monkeypatch.setattr(module, "_build_steam_autocloud_payload", steam)

    response = await module.post_cloudsave_character_download("A", _DummyRequest({}))
    detail.assert_called_once_with(None, "A")
    if failure == "detail":
        workshop.assert_not_awaited()
    else:
        workshop.assert_awaited_once_with(refreshed)
    steam.assert_called_once_with(None)
    assert response["success"] and response["character_name"] == "A"
    assert response["detail"] == {"detail": result["detail"], "workshop": refreshed, "steam": enriched}[failure]
    assert response["steam_autocloud"] == ({} if failure == "steam" else steam.return_value)
    assert response["backup_path"] == "backup"
    assert not module._character_downloads["A"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_concurrent_downloads_serialize_before_async_apply_fence():
    """A second event-loop task must not enter the async cross-process fence."""
    with TemporaryDirectory() as td:
        cm = _setup_force_test_env(Path(td))
        first_started = threading.Event()
        release_first = threading.Event()
        fence_entries = 0
        import_calls = 0
        enrichment_started = asyncio.Event()
        finish_enrichment = asyncio.Event()

        async def enrich(payload):
            if payload.get("finished") and not enrichment_started.is_set():
                enrichment_started.set()
                await finish_enrichment.wait()
            return payload

        @asynccontextmanager
        async def tracked_fence(*_args, **_kwargs):
            nonlocal fence_entries
            fence_entries += 1
            yield

        def do_import(*_args, **_kwargs):
            nonlocal import_calls
            import_calls += 1
            if import_calls == 1:
                first_started.set()
                assert release_first.wait(3)
            return {"detail": {"finished": True}, "backup_path": ""}

        with patch("utils.config_manager._config_manager", cm):
            module = importlib.import_module("main_routers.cloudsave_router")
            with patch.object(
                module, "is_cloudsave_provider_available", return_value=True,
            ), patch.object(
                module, "_local_character_identity", AsyncMock(return_value=(False, None, 0)),
            ), patch.object(
                module, "async_cloud_apply_fence", new=tracked_fence,
            ), patch.object(
                module, "import_cloudsave_character_unit", side_effect=do_import,
            ), patch.object(
                module,
                "_complete_cloudsave_character_download",
                AsyncMock(return_value=None),
            ), patch.object(
                module,
                "_enrich_cloudsave_payload_with_workshop_status",
                enrich,
            ), patch.object(
                module, "build_cloudsave_character_detail", side_effect=lambda *_: {},
            ), patch.object(
                module, "_build_steam_autocloud_payload", return_value={},
            ):
                first = asyncio.create_task(
                    module.post_cloudsave_character_download(
                        "A", _DummyRequest({}),
                    )
                )
                assert await asyncio.to_thread(first_started.wait, 3)
                # Only A is being restored. B may still submit and wait for the same lock.
                assert (await module.get_cloudsave_character_detail("A"))["download_in_progress"]
                assert not (await module.get_cloudsave_character_detail("B")).get("download_in_progress")
                second = asyncio.create_task(
                    module.post_cloudsave_character_download(
                        "B", _DummyRequest({}),
                    )
                )
                try:
                    await asyncio.sleep(0)
                    assert fence_entries == 1
                    assert (await module.get_cloudsave_character_detail("B"))["download_in_progress"]
                    # Cancelling another waiter for B must not clear its pending status.
                    waiter = asyncio.create_task(module.post_cloudsave_character_download("B", _DummyRequest({})))
                    await asyncio.sleep(0)
                    waiter.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await waiter
                    assert (await module.get_cloudsave_character_detail("B"))["download_in_progress"]
                    release_first.set()
                    await asyncio.wait_for(enrichment_started.wait(), timeout=3)
                    # A is committed. The remaining Workshop lookup is read-only.
                    assert not first.done()
                    assert not (await module.get_cloudsave_character_detail("A")).get("download_in_progress")
                finally:
                    release_first.set()
                    finish_enrichment.set()
                    await asyncio.gather(first, second)

        assert not module._character_downloads
        assert fence_entries == 2
from utils.config_manager import ConfigManager, get_character_uid
from utils.cloudsave_runtime import (
    MaintenanceModeError,
    bootstrap_local_cloudsave_environment,
    export_local_cloudsave_snapshot,
)
from utils.file_utils import atomic_write_json


@pytest.fixture(autouse=True)
def _fresh_cloudsave_router_module():
    sys.modules.pop("main_routers.cloudsave_router", None)
    yield
    sys.modules.pop("main_routers.cloudsave_router", None)


@pytest.fixture(autouse=True)
def _fresh_character_config_lock(monkeypatch):
    # Downloads acquire the character-configuration mutation lock; give each case a fresh lock so module-level locks cannot bind to this event loop
    # and cause "bound to a different event loop" when later test files contend on their separate loops.
    from utils import character_memory

    monkeypatch.setattr(character_memory, "character_config_mutation_lock", asyncio.Lock())


def _make_config_manager(tmp_root: Path):
    with patch.object(ConfigManager, "_get_documents_directory", return_value=tmp_root), patch.object(
        ConfigManager,
        "get_legacy_app_root_candidates",
        return_value=[],
    ), patch.object(
        ConfigManager,
        "_get_standard_data_directory_candidates",
        return_value=[tmp_root],
    ):
        config_manager = ConfigManager("N.E.K.O")
    config_manager.get_legacy_app_root_candidates = lambda: []
    config_manager._get_standard_data_directory_candidates = lambda: [tmp_root]
    return config_manager


def _write_runtime_state(cm, *, character_name="小满"):
    from utils.config_manager import ensure_catgirl_character_id, set_reserved

    characters = cm.get_default_characters()
    characters["猫娘"] = {
        character_name: characters["猫娘"][next(iter(characters["猫娘"]))]
    }
    characters["当前猫娘"] = character_name
    set_reserved(characters["猫娘"][character_name], "avatar", "model_type", "live2d")
    set_reserved(characters["猫娘"][character_name], "avatar", "asset_source", "steam_workshop")
    set_reserved(characters["猫娘"][character_name], "avatar", "asset_source_id", "123456")
    set_reserved(characters["猫娘"][character_name], "avatar", "live2d", "model_path", "example/example.model3.json")
    # Fixtures simulate normal saves, persisting stable identity first to avoid random comparisons caused by read-time migration.
    ensure_catgirl_character_id(characters["猫娘"][character_name])
    cm.save_characters(characters, bypass_write_fence=True)

    character_memory_dir = Path(cm.memory_dir) / character_name
    character_memory_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        character_memory_dir / "recent.json",
        [{"role": "user", "content": "你好"}],
        ensure_ascii=False,
        indent=2,
    )

    workshop_model_dir = Path(cm.workshop_dir) / "123456" / "example"
    workshop_model_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(workshop_model_dir / "example.model3.json", {"Version": 3}, ensure_ascii=False, indent=2)


class _DummyRequest:
    def __init__(self, payload=None, *, json_exception=None):
        self.payload = {} if payload is None else payload
        self._json_exception = json_exception

    async def json(self):
        if self._json_exception is not None:
            raise self._json_exception
        return self.payload


def _assert_localized_error_payload(payload: dict, expected_key: str):
    assert payload["message_key"] == expected_key
    assert isinstance(payload.get("message_params"), dict)
    assert not re.search(r"[\u4e00-\u9fff]", payload.get("message", ""))


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_exposes_summary_and_character_detail():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)
        _write_runtime_state(cm, character_name="小满")
        export_local_cloudsave_snapshot(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            summary = await cloudsave_router_module.get_cloudsave_summary()
            assert summary["success"] is True
            assert summary["items"][0]["character_name"] == "小满"
            assert summary["items"][0]["relation_state"] == "matched"

            detail = await cloudsave_router_module.get_cloudsave_character_detail("小满")
            assert detail["success"] is True
            assert detail["item"]["character_name"] == "小满"

            missing = await cloudsave_router_module.get_cloudsave_character_detail("不存在角色")
            assert missing.status_code == 404


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_summary_marks_workshop_item_as_needing_resubscribe():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)
        _write_runtime_state(cm, character_name="小满")
        export_local_cloudsave_snapshot(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
            with patch.object(
                cloudsave_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(return_value={"success": True, "items": [], "total": 0}),
            ), patch.object(
                cloudsave_router_module,
                "get_workshop_item_details",
                AsyncMock(
                    return_value={
                        "success": True,
                        "item": {
                            "publishedFileId": "123456",
                            "title": "示例工坊物品",
                            "authorName": "Demo Author",
                            "state": {
                                "subscribed": False,
                                "installed": False,
                            },
                        },
                    }
                ),
            ):
                summary = await cloudsave_router_module.get_cloudsave_summary()

        item = summary["items"][0]
        assert item["local_workshop_status"] == "available_needs_resubscribe"
        assert item["cloud_workshop_status"] == "available_needs_resubscribe"
        assert item["local_workshop_title"] == "示例工坊物品"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_summary_marks_workshop_item_as_unavailable():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)
        _write_runtime_state(cm, character_name="小满")
        export_local_cloudsave_snapshot(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
            with patch.object(
                cloudsave_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(return_value={"success": True, "items": [], "total": 0}),
            ), patch.object(
                cloudsave_router_module,
                "get_workshop_item_details",
                AsyncMock(
                    return_value=JSONResponse(
                        {"success": False, "error": "获取物品详情失败，未找到物品"},
                        status_code=404,
                    )
                ),
            ):
                summary = await cloudsave_router_module.get_cloudsave_summary()

        item = summary["items"][0]
        assert item["local_workshop_status"] == "unavailable"
        assert item["cloud_workshop_status"] == "unavailable"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_summary_marks_workshop_item_as_steam_unavailable():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)
        _write_runtime_state(cm, character_name="小满")
        export_local_cloudsave_snapshot(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
            with patch.object(
                cloudsave_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(
                    return_value=JSONResponse(
                        {"success": False, "message": "Steamworks未初始化"},
                        status_code=503,
                    )
                ),
            ):
                summary = await cloudsave_router_module.get_cloudsave_summary()

        item = summary["items"][0]
        assert item["local_workshop_status"] == "steam_unavailable"
        assert item["cloud_workshop_status"] == "steam_unavailable"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_summary_enriches_workshop_origin_status_for_local_manual_model():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        from utils.config_manager import set_reserved

        characters = cm.get_default_characters()
        characters["猫娘"] = {
            "水水": characters["猫娘"][next(iter(characters["猫娘"]))]
        }
        characters["当前猫娘"] = "水水"
        set_reserved(characters["猫娘"]["水水"], "avatar", "model_type", "live2d")
        set_reserved(characters["猫娘"]["水水"], "avatar", "asset_source", "local")
        set_reserved(characters["猫娘"]["水水"], "avatar", "asset_source_id", "")
        set_reserved(characters["猫娘"]["水水"], "avatar", "live2d", "model_path", "猫娘-YUI-洛丽塔-导出03/猫娘-YUI-洛丽塔-导出03.model3.json")
        set_reserved(characters["猫娘"]["水水"], "character_origin", "source", "steam_workshop")
        set_reserved(characters["猫娘"]["水水"], "character_origin", "source_id", "3671939765")
        set_reserved(characters["猫娘"]["水水"], "character_origin", "display_name", "Blue cat")
        set_reserved(
            characters["猫娘"]["水水"],
            "character_origin",
            "model_ref",
            "Blue cat/Blue cat.model3.json",
        )
        cm.save_characters(characters, bypass_write_fence=True)

        local_model_dir = Path(cm.live2d_dir) / "猫娘-YUI-洛丽塔-导出03"
        local_model_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(
            local_model_dir / "猫娘-YUI-洛丽塔-导出03.model3.json",
            {"Version": 3},
            ensure_ascii=False,
            indent=2,
        )

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
            with patch.object(
                cloudsave_router_module,
                "get_subscribed_workshop_items",
                AsyncMock(return_value={"success": True, "items": [], "total": 0}),
            ), patch.object(
                cloudsave_router_module,
                "get_workshop_item_details",
                AsyncMock(
                    return_value={
                        "success": True,
                        "item": {
                            "publishedFileId": "3671939765",
                            "title": "水水",
                            "authorName": "Demo Author",
                            "state": {
                                "subscribed": False,
                                "installed": False,
                            },
                        },
                    }
                ),
            ):
                summary = await cloudsave_router_module.get_cloudsave_summary()

        item = summary["items"][0]
        assert item["local_asset_source"] == "local_imported"
        assert item["local_origin_source"] == "steam_workshop"
        assert item["local_origin_source_id"] == "3671939765"
        assert item["local_origin_workshop_status"] == "available_needs_resubscribe"
        assert item["local_origin_workshop_title"] == "水水"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_upload_download_and_blocking_paths():
    with TemporaryDirectory() as td:
        source_cm = _make_config_manager(Path(td) / "source")
        target_cm = _make_config_manager(Path(td) / "target")
        bootstrap_local_cloudsave_environment(source_cm)
        bootstrap_local_cloudsave_environment(target_cm)
        _write_runtime_state(source_cm, character_name="云端角色")
        _write_runtime_state(target_cm, character_name="本地角色")

        from utils.cloudsave_runtime import export_cloudsave_character_unit

        export_cloudsave_character_unit(source_cm, "云端角色")
        shutil.copytree(source_cm.cloudsave_dir, target_cm.cloudsave_dir, dirs_exist_ok=True)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", target_cm):
            init_shared_state(
                role_state=_make_role_state_for_test({
                    "云端角色": SimpleNamespace(is_active=True, websocket=None),
                }),
                steamworks=None,
                templates=None,
                config_manager=target_cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            blocked = await cloudsave_router_module.post_cloudsave_character_download(
                "云端角色",
                _DummyRequest({"overwrite": False, "backup_before_overwrite": True}),
            )
            blocked_payload = json.loads(blocked.body)
            assert blocked.status_code == 409
            assert blocked_payload["code"] == "ACTIVE_SESSION_BLOCKED"
            _assert_localized_error_payload(blocked_payload, "cloudsave.error.activeSessionBlocked")

            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=target_cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            upload = await cloudsave_router_module.post_cloudsave_character_upload(
                "本地角色",
                _DummyRequest({"overwrite": False}),
            )
            assert upload["success"] is True
            assert upload["detail"]["item"]["character_name"] == "本地角色"
            assert upload["detail"]["item"]["relation_state"] == "matched"

            with patch.object(cloudsave_router_module, "_reload_after_character_download", AsyncMock(return_value=(True, ""))):
                download = await cloudsave_router_module.post_cloudsave_character_download(
                    "云端角色",
                    _DummyRequest({"overwrite": False, "backup_before_overwrite": True}),
                )

            assert download["success"] is True
            assert download["detail"]["item"]["character_name"] == "云端角色"
            assert download["detail"]["item"]["relation_state"] == "matched"
            assert "云端角色" in (target_cm.load_characters().get("猫娘") or {})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_handles_not_found_and_release_failures():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)
        _write_runtime_state(cm, character_name="本地角色")

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            upload_missing = await cloudsave_router_module.post_cloudsave_character_upload(
                "不存在角色",
                _DummyRequest({"overwrite": False}),
            )
            upload_missing_payload = json.loads(upload_missing.body)
            assert upload_missing.status_code == 404
            assert upload_missing_payload["code"] == "LOCAL_CHARACTER_NOT_FOUND"

            download_missing = await cloudsave_router_module.post_cloudsave_character_download(
                "云端不存在角色",
                _DummyRequest({"overwrite": False, "backup_before_overwrite": True}),
            )
            download_missing_payload = json.loads(download_missing.body)
            assert download_missing.status_code == 404
            assert download_missing_payload["code"] == "CLOUD_CHARACTER_NOT_FOUND"

            async def fail_release(name, **_kwargs):
                detail = await cloudsave_router_module.get_cloudsave_character_detail(name)
                assert detail["download_in_progress"]
                return False

            with patch.object(cloudsave_router_module, "release_memory_server_character", new=fail_release):
                release_failed = await cloudsave_router_module.post_cloudsave_character_download(
                    "本地角色",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True}),
                )
            assert not cloudsave_router_module._character_downloads
            release_failed_payload = json.loads(release_failed.body)
            assert release_failed.status_code == 503
            assert release_failed_payload["code"] == "MEMORY_SERVER_RELEASE_FAILED"
            _assert_localized_error_payload(release_failed_payload, "cloudsave.error.memoryServerReleaseFailed")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_upload_rejects_invalid_overwrite_and_invalid_json():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)
        _write_runtime_state(cm, character_name="小满")

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            invalid_parameter = await cloudsave_router_module.post_cloudsave_character_upload(
                "小满",
                _DummyRequest({"overwrite": "false"}),
            )
            invalid_parameter_payload = json.loads(invalid_parameter.body)
            assert invalid_parameter.status_code == 400
            assert invalid_parameter_payload["code"] == "INVALID_PARAMETER"
            _assert_localized_error_payload(invalid_parameter_payload, "cloudsave.error.invalidBooleanParameter")
            assert invalid_parameter_payload["message_params"] == {"parameter": "overwrite"}

            invalid_json = await cloudsave_router_module.post_cloudsave_character_upload(
                "小满",
                _DummyRequest(json_exception=ValueError("bad json")),
            )
            invalid_json_payload = json.loads(invalid_json.body)
            assert invalid_json.status_code == 400
            assert invalid_json_payload["code"] == "INVALID_JSON_BODY"
            _assert_localized_error_payload(invalid_json_payload, "cloudsave.error.invalidJsonBody")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_download_rejects_invalid_flags_and_invalid_json():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)
        _write_runtime_state(cm, character_name="小满")

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            invalid_overwrite = await cloudsave_router_module.post_cloudsave_character_download(
                "小满",
                _DummyRequest({"overwrite": "false", "backup_before_overwrite": True}),
            )
            invalid_overwrite_payload = json.loads(invalid_overwrite.body)
            assert invalid_overwrite.status_code == 400
            assert invalid_overwrite_payload["code"] == "INVALID_PARAMETER"
            _assert_localized_error_payload(invalid_overwrite_payload, "cloudsave.error.invalidBooleanParameter")
            assert invalid_overwrite_payload["message_params"] == {"parameter": "overwrite"}

            invalid_backup = await cloudsave_router_module.post_cloudsave_character_download(
                "小满",
                _DummyRequest({"overwrite": False, "backup_before_overwrite": "0"}),
            )
            invalid_backup_payload = json.loads(invalid_backup.body)
            assert invalid_backup.status_code == 400
            assert invalid_backup_payload["code"] == "INVALID_PARAMETER"
            _assert_localized_error_payload(invalid_backup_payload, "cloudsave.error.invalidBooleanParameter")
            assert invalid_backup_payload["message_params"] == {"parameter": "backup_before_overwrite"}

            for bad_force in ("true", 1, None):
                invalid_force = await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True, "force": bad_force}),
                )
                invalid_force_payload = json.loads(invalid_force.body)
                assert invalid_force.status_code == 400
                assert invalid_force_payload["code"] == "INVALID_PARAMETER"
                _assert_localized_error_payload(invalid_force_payload, "cloudsave.error.invalidBooleanParameter")
                assert invalid_force_payload["message_params"] == {"parameter": "force"}

            invalid_json = await cloudsave_router_module.post_cloudsave_character_download(
                "小满",
                _DummyRequest(json_exception=ValueError("bad json")),
            )
            invalid_json_payload = json.loads(invalid_json.body)
            assert invalid_json.status_code == 400
            assert invalid_json_payload["code"] == "INVALID_JSON_BODY"
            _assert_localized_error_payload(invalid_json_payload, "cloudsave.error.invalidJsonBody")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_download_without_overwrite_returns_conflict_before_release():
    with TemporaryDirectory() as td:
        source_cm = _make_config_manager(Path(td) / "source")
        target_cm = _make_config_manager(Path(td) / "target")
        bootstrap_local_cloudsave_environment(source_cm)
        bootstrap_local_cloudsave_environment(target_cm)
        _write_runtime_state(source_cm, character_name="共享角色")
        _write_runtime_state(target_cm, character_name="共享角色")

        from utils.cloudsave_runtime import export_cloudsave_character_unit

        export_cloudsave_character_unit(source_cm, "共享角色")
        shutil.copytree(source_cm.cloudsave_dir, target_cm.cloudsave_dir, dirs_exist_ok=True)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", target_cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=target_cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            with patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=True),
            ) as release_mock, patch.object(
                cloudsave_router_module,
                "import_cloudsave_character_unit",
            ) as import_mock:
                blocked = await cloudsave_router_module.post_cloudsave_character_download(
                    "共享角色",
                    _DummyRequest({"overwrite": False, "backup_before_overwrite": True}),
                )

        blocked_payload = json.loads(blocked.body)
        assert blocked.status_code == 409
        assert blocked_payload["code"] == "LOCAL_CHARACTER_EXISTS"
        assert not cloudsave_router_module._character_downloads
        release_mock.assert_not_awaited()
        import_mock.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_upload_overwrite_succeeds_for_diverged_character():
    with TemporaryDirectory() as td:
        source_cm = _make_config_manager(Path(td) / "source")
        target_cm = _make_config_manager(Path(td) / "target")
        bootstrap_local_cloudsave_environment(source_cm)
        bootstrap_local_cloudsave_environment(target_cm)

        _write_runtime_state(source_cm, character_name="共享角色")
        source_characters = source_cm.load_characters()
        source_characters["猫娘"]["共享角色"]["喜欢的食物"] = "鱼干"
        source_cm.save_characters(source_characters, bypass_write_fence=True)

        _write_runtime_state(target_cm, character_name="共享角色")
        target_characters = target_cm.load_characters()
        target_characters["猫娘"]["共享角色"]["喜欢的食物"] = "罐头"
        target_cm.save_characters(target_characters, bypass_write_fence=True)

        from utils.cloudsave_runtime import build_cloudsave_summary, export_cloudsave_character_unit

        export_cloudsave_character_unit(source_cm, "共享角色")
        shutil.copytree(source_cm.cloudsave_dir, target_cm.cloudsave_dir, dirs_exist_ok=True)

        pre_summary = build_cloudsave_summary(target_cm)
        assert pre_summary["items"][0]["relation_state"] == "diverged"

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", target_cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=target_cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
            upload = await cloudsave_router_module.post_cloudsave_character_upload(
                "共享角色",
                _DummyRequest({"overwrite": True}),
            )

        assert upload["success"] is True
        assert upload["detail"]["item"]["relation_state"] == "matched"

        cloud_profile = json.loads((target_cm.cloudsave_dir / "characters" / "共享角色" / "profile.json").read_text(encoding="utf-8"))
        assert cloud_profile["喜欢的食物"] == "罐头"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_download_overwrite_succeeds_for_diverged_character():
    with TemporaryDirectory() as td:
        source_cm = _make_config_manager(Path(td) / "source")
        target_cm = _make_config_manager(Path(td) / "target")
        bootstrap_local_cloudsave_environment(source_cm)
        bootstrap_local_cloudsave_environment(target_cm)

        _write_runtime_state(source_cm, character_name="共享角色")
        source_characters = source_cm.load_characters()
        source_characters["猫娘"]["共享角色"]["喜欢的食物"] = "鱼干"
        source_cm.save_characters(source_characters, bypass_write_fence=True)
        atomic_write_json(
            Path(source_cm.memory_dir) / "共享角色" / "recent.json",
            [{"role": "assistant", "content": "来自云端"}],
            ensure_ascii=False,
            indent=2,
        )

        _write_runtime_state(target_cm, character_name="共享角色")
        target_characters = target_cm.load_characters()
        target_characters["猫娘"]["共享角色"]["喜欢的食物"] = "罐头"
        target_cm.save_characters(target_characters, bypass_write_fence=True)

        from utils.cloudsave_runtime import build_cloudsave_summary, export_cloudsave_character_unit

        export_cloudsave_character_unit(source_cm, "共享角色")
        shutil.copytree(source_cm.cloudsave_dir, target_cm.cloudsave_dir, dirs_exist_ok=True)

        pre_summary = build_cloudsave_summary(target_cm)
        assert pre_summary["items"][0]["relation_state"] == "diverged"

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", target_cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=target_cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
            with patch.object(cloudsave_router_module, "_reload_after_character_download", AsyncMock(return_value=(True, ""))), \
                 patch.object(cloudsave_router_module, "release_memory_server_character", AsyncMock(return_value=True)):
                download = await cloudsave_router_module.post_cloudsave_character_download(
                    "共享角色",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True}),
                )

        assert download["success"] is True
        assert download["detail"]["item"]["relation_state"] == "matched"
        assert target_cm.load_characters()["猫娘"]["共享角色"]["喜欢的食物"] == "鱼干"
        restored_recent = json.loads((Path(target_cm.memory_dir) / "共享角色" / "recent.json").read_text(encoding="utf-8"))
        assert restored_recent[0]["content"] == "来自云端"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_blocks_mutations_when_provider_is_unavailable():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)
        _write_runtime_state(cm, character_name="小满")
        cm.cloudsave_provider_available = False

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            upload = await cloudsave_router_module.post_cloudsave_character_upload(
                "小满",
                _DummyRequest({"overwrite": False}),
            )
            upload_payload = json.loads(upload.body)
            assert upload.status_code == 503
            assert upload_payload["code"] == "CLOUDSAVE_PROVIDER_UNAVAILABLE"
            _assert_localized_error_payload(upload_payload, "cloudsave.error.providerUnavailable")

            download = await cloudsave_router_module.post_cloudsave_character_download(
                "小满",
                _DummyRequest({"overwrite": False, "backup_before_overwrite": True}),
            )
            download_payload = json.loads(download.body)
            assert download.status_code == 503
            assert download_payload["code"] == "CLOUDSAVE_PROVIDER_UNAVAILABLE"
            _assert_localized_error_payload(download_payload, "cloudsave.error.providerUnavailable")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_preserves_maintenance_mode_conflicts():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)
        _write_runtime_state(cm, character_name="小满")

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            with patch.object(
                cloudsave_router_module,
                "export_cloudsave_character_unit",
                side_effect=MaintenanceModeError("maintenance", operation="export", target="小满"),
            ):
                upload = await cloudsave_router_module.post_cloudsave_character_upload(
                    "小满",
                    _DummyRequest({"overwrite": False}),
                )
            upload_payload = json.loads(upload.body)
            assert upload.status_code == 409
            assert upload_payload["code"] == "CLOUDSAVE_WRITE_FENCE_ACTIVE"

            with patch.object(
                cloudsave_router_module,
                "import_cloudsave_character_unit",
                side_effect=MaintenanceModeError("maintenance", operation="import", target="小满"),
            ), patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=True),
            ):
                download = await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True}),
                )
            download_payload = json.loads(download.body)
            assert download.status_code == 409
            assert download_payload["code"] == "CLOUDSAVE_WRITE_FENCE_ACTIVE"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_download_reload_failure_rolls_back():
    with TemporaryDirectory() as td:
        source_cm = _make_config_manager(Path(td) / "source")
        target_cm = _make_config_manager(Path(td) / "target")
        bootstrap_local_cloudsave_environment(source_cm)
        bootstrap_local_cloudsave_environment(target_cm)
        _write_runtime_state(source_cm, character_name="小满")
        source_characters = source_cm.load_characters()
        source_characters["猫娘"]["小满"]["喜欢的食物"] = "鱼干"
        source_cm.save_characters(source_characters, bypass_write_fence=True)
        atomic_write_json(
            Path(source_cm.memory_dir) / "小满" / "recent.json",
            [{"role": "assistant", "content": "云端版本"}],
            ensure_ascii=False,
            indent=2,
        )

        from utils.cloudsave_runtime import export_cloudsave_character_unit

        export_cloudsave_character_unit(source_cm, "小满", overwrite=True)

        _write_runtime_state(target_cm, character_name="小满")
        target_characters = target_cm.load_characters()
        target_characters["猫娘"]["小满"]["喜欢的食物"] = "本地旧版本"
        target_cm.save_characters(target_characters, bypass_write_fence=True)
        atomic_write_json(
            Path(target_cm.memory_dir) / "小满" / "recent.json",
            [{"role": "assistant", "content": "本地版本"}],
            ensure_ascii=False,
            indent=2,
        )
        original_characters = target_cm.load_characters()
        target_recent = Path(target_cm.memory_dir) / "小满" / "recent.json"
        original_recent = target_recent.read_text(encoding="utf-8")
        from utils import recent_file
        admitted_generation = recent_file.capture_recent_generation(target_recent)
        shutil.copytree(source_cm.cloudsave_dir, target_cm.cloudsave_dir, dirs_exist_ok=True)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", target_cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=target_cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            snapshots = []

            async def fail_reload(name, *_):
                snapshots.append(await cloudsave_router_module.get_cloudsave_character_detail(name))
                return False, "forced reload failure"

            with patch.object(cloudsave_router_module, "_reload_after_character_download", fail_reload), \
                 patch.object(cloudsave_router_module, "release_memory_server_character", AsyncMock(return_value=True)), \
                 patch.object(cloudsave_router_module, "notify_memory_server_reload", AsyncMock(return_value=True)):
                failed = await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True}),
                )

            failed_payload = json.loads(failed.body)
            assert failed.status_code == 500
            assert failed_payload["code"] == "LOCAL_RELOAD_FAILED_ROLLED_BACK"
            _assert_localized_error_payload(failed_payload, "cloudsave.error.localReloadFailedRolledBack")
            assert failed_payload["rolled_back"] is True
            assert snapshots[0]["item"]["relation_state"] == "matched"
            assert snapshots[0]["download_in_progress"] is True
            restored = await cloudsave_router_module.get_cloudsave_character_detail("小满")
            assert restored["item"]["relation_state"] == "diverged"
            assert not restored.get("download_in_progress")
            assert target_cm.load_characters() == original_characters
            assert target_recent.read_text(encoding="utf-8") == original_recent
            assert recent_file.capture_recent_generation(target_recent) == admitted_generation


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_router_download_rollback_reports_notify_reload_false():
    with TemporaryDirectory() as td:
        source_cm = _make_config_manager(Path(td) / "source")
        target_cm = _make_config_manager(Path(td) / "target")
        bootstrap_local_cloudsave_environment(source_cm)
        bootstrap_local_cloudsave_environment(target_cm)
        _write_runtime_state(source_cm, character_name="小满")
        source_characters = source_cm.load_characters()
        source_characters["猫娘"]["小满"]["喜欢的食物"] = "鱼干"
        source_cm.save_characters(source_characters, bypass_write_fence=True)

        from utils.cloudsave_runtime import export_cloudsave_character_unit

        export_cloudsave_character_unit(source_cm, "小满", overwrite=True)

        _write_runtime_state(target_cm, character_name="小满")
        target_characters = target_cm.load_characters()
        target_characters["猫娘"]["小满"]["喜欢的食物"] = "本地旧版本"
        target_cm.save_characters(target_characters, bypass_write_fence=True)
        shutil.copytree(source_cm.cloudsave_dir, target_cm.cloudsave_dir, dirs_exist_ok=True)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", target_cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=target_cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            with patch.object(
                cloudsave_router_module,
                "_reload_after_character_download",
                AsyncMock(return_value=(False, "forced reload failure")),
            ), patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=True),
            ), patch.object(
                cloudsave_router_module,
                "notify_memory_server_reload",
                AsyncMock(return_value=False),
            ):
                failed = await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True}),
                )

        failed_payload = json.loads(failed.body)
        assert failed.status_code == 500
        assert failed_payload["code"] == "LOCAL_RELOAD_FAILED_ROLLED_BACK"
        assert failed_payload["rolled_back"] is False
        assert failed_payload["rollback_error"] == "notify_memory_server_reload returned False"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_restore_failure_still_rolls_back_recent_registry():
    cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
    result = {
        "backup_path": "backup-path",
        "_recent_import_transaction": {"held_locks": []},
    }
    with patch.object(
        cloudsave_router_module,
        "_reload_after_character_download",
        AsyncMock(return_value=(False, "forced reload failure")),
    ), patch.object(
        cloudsave_router_module,
        "restore_cloudsave_operation_backup",
        side_effect=OSError("disk restore failed"),
    ), patch.object(
        cloudsave_router_module,
        "rollback_cloudsave_character_import_registry",
    ) as rollback_registry, patch.object(
        cloudsave_router_module,
        "finalize_cloudsave_character_import",
    ) as finalize_import:
        response = await cloudsave_router_module._complete_cloudsave_character_download(
            object(), "小满", result,
        )

    payload = json.loads(response.body)
    assert response.status_code == 500
    assert payload["rollback_error"] == "disk restore failed"
    assert payload["rolled_back"] is False
    rollback_registry.assert_called_once_with(result)
    finalize_import.assert_called_once_with(result)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_directly_cancelled_download_completion_rolls_back_before_release():
    cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
    reload_started = asyncio.Event()
    config_manager = object()
    result = {
        "backup_path": "backup-path",
        "_recent_import_transaction": {"held_locks": []},
    }

    async def _blocked_reload(_name, _release_claim_token=None):
        reload_started.set()
        await asyncio.Event().wait()

    async def _noop_init():
        return None

    with patch.object(
        cloudsave_router_module,
        "_reload_after_character_download",
        side_effect=_blocked_reload,
    ), patch.object(
        cloudsave_router_module,
        "restore_cloudsave_operation_backup",
    ) as restore_backup, patch.object(
        cloudsave_router_module,
        "rollback_cloudsave_character_import_registry",
    ) as rollback_registry, patch.object(
        cloudsave_router_module,
        "get_initialize_character_data",
        return_value=_noop_init,
    ), patch.object(
        cloudsave_router_module,
        "notify_memory_server_reload",
        AsyncMock(return_value=True),
    ), patch.object(
        cloudsave_router_module,
        "finalize_cloudsave_character_import",
    ) as finalize_import:
        task = asyncio.create_task(
            cloudsave_router_module._complete_cloudsave_character_download(
                config_manager, "小满", result,
            )
        )
        await asyncio.wait_for(reload_started.wait(), timeout=3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    restore_backup.assert_called_once_with(
        config_manager, "backup-path", recent_locks_held=True,
    )
    rollback_registry.assert_called_once_with(result)
    finalize_import.assert_called_once_with(result)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_download_does_not_report_rollback_when_no_backup_was_attempted():
    with TemporaryDirectory() as td:
        cm = _make_config_manager(Path(td))
        bootstrap_local_cloudsave_environment(cm)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )

            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            with patch.object(
                cloudsave_router_module,
                "import_cloudsave_character_unit",
                return_value={
                    "detail": {"item": {"character_name": "云端角色"}},
                    "backup_path": "",
                },
            ), patch.object(
                cloudsave_router_module,
                "_reload_after_character_download",
                AsyncMock(return_value=(False, "forced reload failure")),
            ), patch.object(
                cloudsave_router_module,
                "restore_cloudsave_operation_backup",
            ) as restore_backup_mock:
                failed = await cloudsave_router_module.post_cloudsave_character_download(
                    "云端角色",
                    _DummyRequest({"overwrite": False, "backup_before_overwrite": True}),
                )

        failed_payload = json.loads(failed.body)
        assert failed.status_code == 500
        assert failed_payload["code"] == "LOCAL_RELOAD_FAILED_ROLLED_BACK"
        assert failed_payload["rolled_back"] is False
        assert failed_payload["rollback_error"] == ""
        restore_backup_mock.assert_not_called()


# ======================================================================
# Force-terminate session tests
# ======================================================================


def _make_active_session_mgr():
    """Create a mock LLMSessionManager with is_active=True."""
    mgr = AsyncMock()
    mgr.is_active = True
    mgr.is_starting = False
    mgr.websocket = AsyncMock()

    async def disconnect():
        mgr.is_active = False

    mgr.disconnected_by_server.side_effect = disconnect
    return mgr


def _setup_force_test_env(tmp_root, *, active_mgr=None):
    """Common setup for force-terminate tests: bootstrap + shared_state init."""
    cm = _make_config_manager(tmp_root)
    bootstrap_local_cloudsave_environment(cm)

    async def _noop_init():
        return None

    async def _noop_any(*args, **kwargs):
        return None

    role_state = _make_role_state_for_test(
        {"小满": active_mgr} if active_mgr else {}
    )

    with patch("utils.config_manager._config_manager", cm):
        init_shared_state(
            role_state=role_state,
            steamworks=None,
            templates=None,
            config_manager=cm,
            initialize_character_data=_noop_init,
            switch_current_catgirl_fast=_noop_any,
            init_one_catgirl=_noop_any,
            remove_one_catgirl=_noop_any,
        )

    return cm


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_active_session_no_force():
    """Active session + no force → 409 + can_force: true."""
    with TemporaryDirectory() as td:
        mgr = _make_active_session_mgr()
        cm = _setup_force_test_env(Path(td), active_mgr=mgr)

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            resp = await cloudsave_router_module.post_cloudsave_character_download(
                "小满",
                _DummyRequest({"overwrite": True, "backup_before_overwrite": True}),
            )

        payload = json.loads(resp.body)
        assert resp.status_code == 409
        assert payload["code"] == "ACTIVE_SESSION_BLOCKED"
        _assert_localized_error_payload(payload, "cloudsave.error.activeSessionBlocked")
        assert payload["can_force"] is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_active_session_force_bool_coercion():
    """force='true' (string) → returns 400 INVALID_PARAMETER (strict bool check) without terminating session."""
    with TemporaryDirectory() as td:
        mgr = _make_active_session_mgr()
        cm = _setup_force_test_env(Path(td), active_mgr=mgr)

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            resp = await cloudsave_router_module.post_cloudsave_character_download(
                "小满",
                _DummyRequest({"overwrite": True, "backup_before_overwrite": True, "force": "true"}),
            )

        payload = json.loads(resp.body)
        assert resp.status_code == 400
        assert payload["code"] == "INVALID_PARAMETER"
        _assert_localized_error_payload(payload, "cloudsave.error.invalidBooleanParameter")
        assert payload["message_params"] == {"parameter": "force"}
        mgr.end_session.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_active_session_force_terminate_ok():
    """force=true + terminate success + memory release success → download proceeds → 200."""
    with TemporaryDirectory() as td:
        mgr = _make_active_session_mgr()
        cm = _setup_force_test_env(Path(td), active_mgr=mgr)
        _write_runtime_state(cm, character_name="小满")
        export_local_cloudsave_snapshot(cm)

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            with patch.object(
                cloudsave_router_module,
                "import_cloudsave_character_unit",
                return_value={
                    "detail": {"item": {"character_name": "小满"}},
                    "backup_path": "",
                },
            ), patch.object(
                cloudsave_router_module,
                "_reload_after_character_download",
                AsyncMock(return_value=(True, "")),
            ), patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=True),
            ):
                resp = await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True, "force": True}),
                )

        # Successful download returns a plain dict, not JSONResponse
        assert isinstance(resp, dict)
        assert resp["success"] is True
        mgr.disconnected_by_server.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_active_session_force_terminate_fail():
    """force=true + terminate fails → 503 SESSION_TERMINATE_FAILED."""
    with TemporaryDirectory() as td:
        mgr = _make_active_session_mgr()
        mgr.disconnected_by_server = AsyncMock(side_effect=RuntimeError("websocket error"))
        cm = _setup_force_test_env(Path(td), active_mgr=mgr)

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            with patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=True),
            ) as release_mock:
                resp = await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True, "force": True}),
                )

        payload = json.loads(resp.body)
        assert resp.status_code == 503
        assert payload["code"] == "SESSION_TERMINATE_FAILED"
        _assert_localized_error_payload(payload, "cloudsave.error.sessionTerminateFailed")
        assert payload["message_params"] == {"message": "websocket error"}
        release_mock.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_active_session_force_memory_release_fail():
    """force=true + terminate ok + memory release fails → 503 MEMORY_SERVER_RELEASE_FAILED."""
    with TemporaryDirectory() as td:
        mgr = _make_active_session_mgr()
        cm = _setup_force_test_env(Path(td), active_mgr=mgr)

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            with patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=False),
            ), patch.object(
                cloudsave_router_module,
                "import_cloudsave_character_unit",
            ) as import_mock:
                resp = await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True, "force": True}),
                )

        payload = json.loads(resp.body)
        assert resp.status_code == 503
        assert payload["code"] == "MEMORY_SERVER_RELEASE_FAILED"
        _assert_localized_error_payload(payload, "cloudsave.error.memoryServerReleaseFailed")
        import_mock.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_import_failure_resumes_released_character():
    """An overwrite that aborts after release must reopen derived-task admission."""
    with TemporaryDirectory() as td:
        cm = _setup_force_test_env(Path(td))
        _write_runtime_state(cm, character_name="小满")

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module(
                "main_routers.cloudsave_router"
            )
            reload_memory = AsyncMock(return_value=True)
            with patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=True),
            ) as release_memory, patch.object(
                cloudsave_router_module,
                "import_cloudsave_character_unit",
                side_effect=OSError("corrupt cloud unit"),
            ), patch.object(
                cloudsave_router_module,
                "notify_memory_server_reload",
                reload_memory,
            ):
                response = await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True}),
                )

        assert response.status_code == 500
        claim_token = release_memory.await_args.kwargs[
            "derived_task_claim_token"
        ]
        reload_memory.assert_awaited_once_with(
            reason="云存档下载中止，恢复角色派生任务: 小满",
            release_derived_task_claims={"小满": (claim_token,)},
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_reload_explicitly_resumes_a_reused_character_name():
    """A recreated name must discard admission claims owned by its old identity."""
    cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

    async def _initialize():
        return None

    session_manager = SimpleNamespace(get=lambda _name: None)
    reload_memory = AsyncMock(return_value=True)
    with patch.object(
        cloudsave_router_module,
        "get_initialize_character_data",
        return_value=_initialize,
    ), patch.object(
        cloudsave_router_module,
        "notify_memory_server_reload",
        reload_memory,
    ), patch.object(
        cloudsave_router_module,
        "get_session_manager",
        return_value=session_manager,
    ):
        result = await cloudsave_router_module._reload_after_character_download(
            "复用名",
        )

    assert result == (True, "")
    reload_memory.assert_awaited_once_with(
        reason="云存档下载角色: 复用名",
        resume_derived_task_names=("复用名",),
        release_derived_task_claims=None,
    )


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("retry", [False, True])
async def test_download_cancellation_during_release_withdraws_exact_claim(retry):
    """Cancellation during release waits for its result, compensates, then propagates."""
    with TemporaryDirectory() as td:
        cm = _setup_force_test_env(Path(td))
        _write_runtime_state(cm, character_name="小满")
        release_started = asyncio.Event()
        finish_release = asyncio.Event()

        async def _release(_name, **_kwargs):
            release_started.set()
            await finish_release.wait()
            return True

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module(
                "main_routers.cloudsave_router"
            )
            reload_memory = AsyncMock(side_effect=[False, True] if retry else [True])
            with patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                side_effect=_release,
            ) as release_memory, patch.object(
                cloudsave_router_module,
                "notify_memory_server_reload",
                reload_memory,
            ):
                operation = asyncio.create_task(
                    cloudsave_router_module.post_cloudsave_character_download(
                        "小满",
                        _DummyRequest({"overwrite": True}),
                    )
                )
                await release_started.wait()
                operation.cancel()
                finish_release.set()
                with pytest.raises(asyncio.CancelledError):
                    await operation
                if retry:
                    task, = cloudsave_router_module._claim_recovery_tasks
                    await asyncio.wait_for(task, 3)
                    assert not cloudsave_router_module._claim_recovery_tasks

        claim_token = release_memory.await_args.kwargs[
            "derived_task_claim_token"
        ]
        assert reload_memory.await_count == (2 if retry else 1)
        assert all(call == reload_memory.await_args for call in reload_memory.await_args_list)
        reload_memory.assert_awaited_with(
            reason=(
                "云存档下载前释放 SQLite 句柄: 小满"
                "（release 失败或取消补偿）"
            ),
            release_derived_task_claims={"小满": (claim_token,)},
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_no_active_session_force_ignored():
    """No active session + force=true → still releases local memory handle before overwrite."""
    with TemporaryDirectory() as td:
        cm = _setup_force_test_env(Path(td))
        _write_runtime_state(cm, character_name="小满")
        export_local_cloudsave_snapshot(cm)

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            with patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=True),
            ) as release_mock, patch.object(
                cloudsave_router_module,
                "import_cloudsave_character_unit",
                return_value={
                    "detail": {"item": {"character_name": "小满"}},
                    "backup_path": "",
                },
            ), patch.object(
                cloudsave_router_module,
                "_reload_after_character_download",
                AsyncMock(return_value=(True, "")),
            ):
                resp = await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True, "force": True}),
                )

        assert isinstance(resp, dict)
        assert resp["success"] is True
        release_mock.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_no_active_session_force_true_aborts_when_release_fails():
    """No active session + overwrite=True + force=True must fail closed if handle release fails."""
    with TemporaryDirectory() as td:
        cm = _setup_force_test_env(Path(td))
        _write_runtime_state(cm, character_name="小满")
        export_local_cloudsave_snapshot(cm)

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            with patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=False),
            ) as release_mock, patch.object(
                cloudsave_router_module,
                "notify_memory_server_reload",
                AsyncMock(return_value=True),
            ), patch.object(
                cloudsave_router_module,
                "import_cloudsave_character_unit",
            ) as import_mock:
                resp = await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True, "force": True}),
                )

        payload = json.loads(resp.body)
        assert resp.status_code == 503
        assert payload["code"] == "MEMORY_SERVER_RELEASE_FAILED"
        release_mock.assert_awaited_once()
        import_mock.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_after_force_triggers_disconnect():
    """force=true should trigger the active session disconnect before download."""
    with TemporaryDirectory() as td:
        mgr = _make_active_session_mgr()
        cm = _setup_force_test_env(Path(td), active_mgr=mgr)
        _write_runtime_state(cm, character_name="小满")
        export_local_cloudsave_snapshot(cm)

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            with patch.object(
                cloudsave_router_module,
                "import_cloudsave_character_unit",
                return_value={
                    "detail": {"item": {"character_name": "小满"}},
                    "backup_path": "",
                },
            ), patch.object(
                cloudsave_router_module,
                "_reload_after_character_download",
                AsyncMock(return_value=(True, "")),
            ), patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=True),
            ):
                await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True, "force": True}),
                )

        mgr.disconnected_by_server.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_after_force_memory_released():
    """Force terminate should call release_memory_server_character."""
    with TemporaryDirectory() as td:
        mgr = _make_active_session_mgr()
        cm = _setup_force_test_env(Path(td), active_mgr=mgr)
        _write_runtime_state(cm, character_name="小满")
        export_local_cloudsave_snapshot(cm)

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")

            with patch.object(
                cloudsave_router_module,
                "import_cloudsave_character_unit",
                return_value={
                    "detail": {"item": {"character_name": "小满"}},
                    "backup_path": "",
                },
            ), patch.object(
                cloudsave_router_module,
                "_reload_after_character_download",
                AsyncMock(return_value=(True, "")),
            ), patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=True),
            ) as release_mock:
                await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True, "backup_before_overwrite": True, "force": True}),
                )

        release_mock.assert_awaited_once()
        call_args = release_mock.call_args
        assert call_args[0][0] == "小满"
        assert "强制" in call_args[1]["reason"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_worker_wait_keeps_event_loop_responsive():
    cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
    started = threading.Event()
    release = threading.Event()

    def _worker():
        started.set()
        assert release.wait(3)
        return "done"

    operation = asyncio.create_task(
        cloudsave_router_module._await_thread_call_to_completion(_worker),
    )
    assert await asyncio.to_thread(started.wait, 3)
    asyncio.get_running_loop().call_later(0.02, release.set)

    result, cancelled = await asyncio.wait_for(operation, 1)

    assert result == "done"
    assert cancelled is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_worker_wait_recovers_result_after_cancellation():
    cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
    started = threading.Event()
    release = threading.Event()

    def _worker():
        started.set()
        assert release.wait(3)
        return {"_recent_import_transaction": {"held_locks": []}}

    operation = asyncio.create_task(
        cloudsave_router_module._await_thread_call_to_completion(_worker),
    )
    assert await asyncio.to_thread(started.wait, 3)
    operation.cancel()
    release.set()

    result, cancelled = await asyncio.wait_for(operation, 1)

    assert result["_recent_import_transaction"] == {"held_locks": []}
    assert cancelled is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cancelled_upload_finishes_worker_before_propagating_cancel():
    cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    event_loop_thread = threading.get_ident()

    def _export(*args, **kwargs):
        assert threading.get_ident() != event_loop_thread
        started.set()
        assert release.wait(3)
        finished.set()
        return {"detail": {}}

    with patch.object(
        cloudsave_router_module,
        "get_config_manager",
        return_value=SimpleNamespace(cloudsave_dir="cancelled-upload"),
    ), patch.object(
        cloudsave_router_module,
        "is_cloudsave_provider_available",
        return_value=True,
    ), patch.object(
        cloudsave_router_module,
        "export_cloudsave_character_unit",
        side_effect=_export,
    ):
        operation = asyncio.create_task(
            cloudsave_router_module.post_cloudsave_character_upload(
                "小满",
                _DummyRequest({"overwrite": True}),
            ),
        )
        assert await asyncio.to_thread(started.wait, 3)
        operation.cancel()
        await asyncio.sleep(0)
        assert not operation.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await operation

    assert finished.is_set()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_download_keeps_cloud_fence_through_reload_and_lock_finalize():
    from utils.cloudsave_runtime import (
        MaintenanceModeError,
        ROOT_MODE_BOOTSTRAP_IMPORTING,
        assert_cloudsave_writable,
        get_root_mode,
    )

    with TemporaryDirectory() as td:
        cm = _setup_force_test_env(Path(td))
        _write_runtime_state(cm, character_name="小满")
        export_local_cloudsave_snapshot(cm)
        observed_modes = []

        async def _reload(name, _release_claim_token=None):
            observed_modes.append(("reload", get_root_mode(cm)))
            with pytest.raises(MaintenanceModeError):
                assert_cloudsave_writable(
                    cm, operation="save", target="memory/小满/recent.json",
                )
            return True, ""

        def _finalize(result):
            observed_modes.append(("finalize", get_root_mode(cm)))

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
            with patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=True),
            ), patch.object(
                cloudsave_router_module,
                "import_cloudsave_character_unit",
                return_value={"detail": {}, "backup_path": ""},
            ) as import_mock, patch.object(
                cloudsave_router_module,
                "_reload_after_character_download",
                side_effect=_reload,
            ), patch.object(
                cloudsave_router_module,
                "finalize_cloudsave_character_import",
                side_effect=_finalize,
            ):
                response = await cloudsave_router_module.post_cloudsave_character_download(
                    "小满",
                    _DummyRequest({"overwrite": True, "force": True}),
                )

        assert response["success"] is True
        assert observed_modes == [
            ("reload", ROOT_MODE_BOOTSTRAP_IMPORTING),
            ("finalize", ROOT_MODE_BOOTSTRAP_IMPORTING),
        ]
        assert get_root_mode(cm) != ROOT_MODE_BOOTSTRAP_IMPORTING
        assert import_mock.call_args.kwargs["use_cloud_apply_fence"] is False


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cancelled_download_finishes_reload_before_propagating_cancel():
    from utils.cloudsave_runtime import ROOT_MODE_BOOTSTRAP_IMPORTING, get_root_mode

    with TemporaryDirectory() as td:
        cm = _setup_force_test_env(Path(td))
        _write_runtime_state(cm, character_name="小满")
        export_local_cloudsave_snapshot(cm)
        worker_started = threading.Event()
        worker_release = threading.Event()
        reload_mock = AsyncMock(return_value=(True, ""))
        finalized_modes = []

        def _import(*args, **kwargs):
            worker_started.set()
            assert worker_release.wait(3)
            return {"detail": {}, "backup_path": ""}

        def _finalize(result):
            finalized_modes.append(get_root_mode(cm))

        with patch("utils.config_manager._config_manager", cm):
            cloudsave_router_module = importlib.import_module("main_routers.cloudsave_router")
            with patch.object(
                cloudsave_router_module,
                "release_memory_server_character",
                AsyncMock(return_value=True),
            ), patch.object(
                cloudsave_router_module,
                "import_cloudsave_character_unit",
                side_effect=_import,
            ), patch.object(
                cloudsave_router_module,
                "_reload_after_character_download",
                reload_mock,
            ), patch.object(
                cloudsave_router_module,
                "finalize_cloudsave_character_import",
                side_effect=_finalize,
            ):
                operation = asyncio.create_task(
                    cloudsave_router_module.post_cloudsave_character_download(
                        "小满",
                        _DummyRequest({"overwrite": True, "force": True}),
                    ),
                )
                assert await asyncio.to_thread(worker_started.wait, 3)
                operation.cancel()
                worker_release.set()
                with pytest.raises(asyncio.CancelledError):
                    await operation

        reload_mock.assert_awaited_once()
        assert reload_mock.await_args.args[0] == "小满"
        assert isinstance(reload_mock.await_args.args[1], str)
        assert reload_mock.await_args.args[1]
        assert finalized_modes == [ROOT_MODE_BOOTSTRAP_IMPORTING]
        assert get_root_mode(cm) != ROOT_MODE_BOOTSTRAP_IMPORTING


@asynccontextmanager
async def _visit_download_env(monkeypatch, target_name="本地角色"):
    """Target config (tmp) holding one local character, with a cloud character exported to its cloud folder.

    The persona retirement is replaced (``retire_state["fail"]`` decides) so a
    retried retirement never resolves the real runtime directory.
    """
    from main_routers.visit_router import character_hooks
    from utils import character_memory

    monkeypatch.setattr(character_memory, "character_config_mutation_lock", asyncio.Lock())
    retire_state = {"fail": True, "calls": []}

    async def fake_retire_persona(uid):
        retire_state["calls"].append(uid)
        if retire_state["fail"]:
            raise OSError("persona locked")
        return True

    monkeypatch.setattr(character_hooks, "retire_persona", fake_retire_persona)
    with TemporaryDirectory() as td:
        source_cm = _make_config_manager(Path(td) / "source")
        target_cm = _make_config_manager(Path(td) / "target")
        bootstrap_local_cloudsave_environment(source_cm)
        bootstrap_local_cloudsave_environment(target_cm)
        _write_runtime_state(source_cm, character_name="云端角色")
        _write_runtime_state(target_cm, character_name=target_name)
        # Startup backfills character_uid; strict pre-reconciliation reads reject characters lacking uid.
        target_cm.backfill_character_uids()

        from utils.cloudsave_runtime import export_cloudsave_character_unit

        export_cloudsave_character_unit(source_cm, "云端角色")
        shutil.copytree(source_cm.cloudsave_dir, target_cm.cloudsave_dir, dirs_exist_ok=True)

        async def _noop_init():
            return None

        async def _noop_any(*args, **kwargs):
            return None

        with patch("utils.config_manager._config_manager", target_cm):
            init_shared_state(
                role_state={},
                steamworks=None,
                templates=None,
                config_manager=target_cm,
                initialize_character_data=_noop_init,
                switch_current_catgirl_fast=_noop_any,
                init_one_catgirl=_noop_any,
                remove_one_catgirl=_noop_any,
            )
            module = importlib.import_module("main_routers.cloudsave_router")

            async def download(overwrite=False):
                with patch.object(module, "_reload_after_character_download", AsyncMock(return_value=(True, ""))), \
                     patch.object(module, "release_memory_server_character", AsyncMock(return_value=True)), \
                     patch.object(module, "notify_memory_server_reload", AsyncMock(return_value=True)):
                    return await module.post_cloudsave_character_download(
                        "云端角色",
                        _DummyRequest({"overwrite": overwrite, "backup_before_overwrite": True}),
                    )

            yield target_cm, download, retire_state


def _assert_visit_busy(response, target_cm):
    payload = json.loads(response.body)
    assert response.status_code == 409
    assert payload["code"] == "VISIT_DATA_BUSY"
    _assert_localized_error_payload(payload, "cloudsave.error.visitDataBusy")
    assert "云端角色" not in (target_cm.load_characters().get("猫娘") or {})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_download_without_visit_data_is_unchanged(monkeypatch):
    async with _visit_download_env(monkeypatch) as (target_cm, download, retire_state):
        result = await download()
        assert result["success"] is True
        assert "云端角色" in (target_cm.load_characters().get("猫娘") or {})
        # No visit data: do not read or write visit files.
        assert not (Path(target_cm.config_dir) / "visit_peers.json").exists()
        assert retire_state["calls"] == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_download_waits_for_a_pending_visit_retirement_of_the_name(monkeypatch):
    # A deleted same-name character still retiring visit data prevents same-name cloud import (the roster is name-indexed).
    from main_logic.visit.char_lifecycle import retire_item
    from main_logic.visit.subjects import add_roster_marker_item

    async with _visit_download_env(monkeypatch) as (target_cm, download, retire_state):
        await add_roster_marker_item(target_cm.config_dir, "pending_retire", retire_item("云端角色", "e" * 32))
        # Retirement remains incomplete: mutation removing the check must fail.
        _assert_visit_busy(await download(), target_cm)
        assert retire_state["calls"] == ["e" * 32]           # Retry retirement once before making the decision
        # Retirement can now complete: finish it before allowing the download
        retire_state["fail"] = False
        result = await download()
        assert result["success"] is True
        assert "云端角色" in (target_cm.load_characters().get("猫娘") or {})
        peers = json.loads((Path(target_cm.config_dir) / "visit_peers.json").read_text(encoding="utf-8"))
        assert "pending_retire" not in peers


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_download_waits_for_a_pending_rename_holding_the_name(monkeypatch):
    # If rename migration is incomplete, the old name is already free: importing a character with that name would inherit the old name's peer and leave the rename marker permanently unreconcilable
    from main_logic.visit.spool import VisitSpool
    from main_logic.visit.subjects import set_roster_marker

    async with _visit_download_env(monkeypatch) as (target_cm, download, _retire_state):
        uid = get_character_uid(target_cm.load_characters()["猫娘"]["本地角色"])
        marker = {"old": "云端角色", "new": "本地角色", "uid": uid}
        await set_roster_marker(target_cm.config_dir, "pending_rename", marker)

        async def locked(*_a, **_k):
            raise OSError("spool locked")

        with patch.object(VisitSpool, "rename_own_char", locked):
            # Reconciliation still cannot complete: the mutation "name_blocked ignores the rename marker" must fail
            _assert_visit_busy(await download(), target_cm)
        peers = json.loads((Path(target_cm.config_dir) / "visit_peers.json").read_text(encoding="utf-8"))
        assert peers["pending_rename"] == marker
        # Reconciliation can now complete: reconcile under the lock before allowing the operation
        result = await download()
        assert result["success"] is True
        peers = json.loads((Path(target_cm.config_dir) / "visit_peers.json").read_text(encoding="utf-8"))
        assert "pending_rename" not in peers


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_download_rechecks_the_name_under_the_character_config_lock(monkeypatch):
    # Concurrent deletion: write and commit the retirement marker after the decision but before publication. The decision and publication must use the same lock
    from main_logic.visit.char_lifecycle import retire_item
    from main_logic.visit.subjects import add_roster_marker_item
    from utils import character_memory

    async with _visit_download_env(monkeypatch) as (target_cm, download, _retire_state):
        lock = character_memory.character_config_mutation_lock
        async with lock:
            task = asyncio.ensure_future(download())
            for _ in range(200):
                if getattr(lock, "_waiters", None):
                    break
                await asyncio.sleep(0.01)
            assert lock._waiters, "download never waited for the character-config lock"
            # The lock holder (the deletion transaction) writes and commits the same-name character's retirement marker at this point
            await add_roster_marker_item(target_cm.config_dir, "pending_retire", retire_item("云端角色", "e" * 32))
        # Mutation: moving the decision back outside the lock must fail
        _assert_visit_busy(await asyncio.wait_for(task, 10), target_cm)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_download_is_not_blocked_by_an_unreadable_visit_roster(monkeypatch):
    # If the roster cannot be read, allow this like other creation paths: a corrupted peer file must not permanently block a cloud download
    async with _visit_download_env(monkeypatch) as (target_cm, download, retire_state):
        roster_path = Path(target_cm.config_dir) / "visit_peers.json"
        roster_path.write_text("{broken", encoding="utf-8")
        result = await download()
        assert result["success"] is True
        assert "云端角色" in (target_cm.load_characters().get("猫娘") or {})
        assert roster_path.read_text(encoding="utf-8") == "{broken"
        assert retire_state["calls"] == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_overwrite_settles_the_local_characters_pending_rename_first(monkeypatch):
    # The local "Cloud Character" is the result of a previous "old name -> Cloud Character" rename, and migration is incomplete: an overwrite download would replace its configuration
    # (including uid), after which reconciliation could no longer tell who the old-name entries belong to, so reconcile before overwriting
    from main_logic.visit.spool import VisitSpool
    from main_logic.visit.subjects import set_roster_marker

    async with _visit_download_env(monkeypatch, target_name="云端角色") as (target_cm, download, _retire_state):
        target_cm.backfill_character_uids()
        uid = get_character_uid(target_cm.load_characters()["猫娘"]["云端角色"])
        assert uid
        marker = {"old": "旧名", "new": "云端角色", "uid": uid}
        await set_roster_marker(target_cm.config_dir, "pending_rename", marker)

        async def locked(*_a, **_k):
            raise OSError("spool locked")

        with patch.object(VisitSpool, "rename_own_char", locked):
            response = await download(overwrite=True)
        # Mutation: skipping the ownership check when overwriting an existing character must fail
        payload = json.loads(response.body)
        assert response.status_code == 409 and payload["code"] == "VISIT_DATA_BUSY"
        peers = json.loads((Path(target_cm.config_dir) / "visit_peers.json").read_text(encoding="utf-8"))
        assert peers["pending_rename"] == marker
        assert get_character_uid(target_cm.load_characters()["猫娘"]["云端角色"]) == uid
        # Reconciliation can now complete: migrate first, then overwrite
        result = await download(overwrite=True)
        assert result["success"] is True
        peers = json.loads((Path(target_cm.config_dir) / "visit_peers.json").read_text(encoding="utf-8"))
        assert "pending_rename" not in peers


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_download_rechecks_right_before_publishing(monkeypatch):
    # After the early check passes but before publication, a concurrent deletion commits a same-name retirement marker: the check under the lock before publication must block it
    from main_logic.visit.char_lifecycle import retire_item
    from main_logic.visit.subjects import add_roster_marker_item

    async with _visit_download_env(monkeypatch) as (target_cm, download, _retire_state):
        module = importlib.import_module("main_routers.cloudsave_router")
        real = module._visit_name_refusal
        calls = []

        async def racing(config_manager, name):
            result = await real(config_manager, name)
            calls.append(result)
            if len(calls) == 1:
                await add_roster_marker_item(target_cm.config_dir, "pending_retire", retire_item(name, "e" * 32))
            return result

        monkeypatch.setattr(module, "_visit_name_refusal", racing)
        # Mutation: removing the pre-publication recheck must fail
        _assert_visit_busy(await download(), target_cm)
        assert calls[0] is None and len(calls) == 2


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_download_holds_the_character_lock_through_the_import(monkeypatch):
    # Do not release the configuration lock between the pre-publication recheck and import: otherwise a concurrent rename or creation could claim the name and then be overwritten by the import
    from utils import character_memory

    async with _visit_download_env(monkeypatch) as (_target_cm, download, _retire_state):
        module = importlib.import_module("main_routers.cloudsave_router")
        real_import = module.import_cloudsave_character_unit
        held = []

        def checked_import(*args, **kwargs):
            held.append(character_memory.character_config_mutation_lock.locked())
            return real_import(*args, **kwargs)

        monkeypatch.setattr(module, "import_cloudsave_character_unit", checked_import)
        result = await download()
        assert result["success"] is True
        # Mutation: releasing the lock after the recheck and before import must fail
        assert held == [True]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_forced_overwrite_keeps_the_session_when_the_name_is_busy(monkeypatch):
    # A name occupied by a peer marker still returns 409: do not forcibly end the user's active session first
    from main_logic.visit.spool import VisitSpool
    from main_logic.visit.subjects import set_roster_marker

    async with _visit_download_env(monkeypatch, target_name="云端角色") as (target_cm, _download, _retire_state):
        target_cm.backfill_character_uids()
        uid = get_character_uid(target_cm.load_characters()["猫娘"]["云端角色"])
        await set_roster_marker(target_cm.config_dir, "pending_rename", {"old": "旧名", "new": "云端角色", "uid": uid})
        module = importlib.import_module("main_routers.cloudsave_router")
        terminate = AsyncMock(return_value=(True, ""))

        async def locked(*_a, **_k):
            raise OSError("spool locked")

        with patch.object(module, "_active_session_block_reason", lambda _name: "in a voice session"), \
             patch.object(module, "_force_terminate_session", terminate), \
             patch.object(VisitSpool, "rename_own_char", locked):
            response = await module.post_cloudsave_character_download(
                "云端角色",
                _DummyRequest({"overwrite": True, "backup_before_overwrite": True, "force": True}),
            )
        payload = json.loads(response.body)
        assert response.status_code == 409 and payload["code"] == "VISIT_DATA_BUSY"
        # Mutation: removing the check before forcibly ending the session must fail
        terminate.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_overwrite_of_a_rename_ambiguous_for_good_asks_to_delete_one(monkeypatch):
    # The rename marker is permanently ambiguous (another character now owns the old name): overwriting would replace the character's identity (uid), after which reconciliation could never retire
    # its data, so continue to block it; retries cannot resolve this, so say "delete one of the characters first" instead of "please try again later"
    from main_logic.visit.subjects import set_roster_marker

    async with _visit_download_env(monkeypatch, target_name="云端角色") as (target_cm, download, _retire_state):
        characters = target_cm.load_characters()
        characters["猫娘"]["旧名"] = copy.deepcopy(characters["猫娘"]["云端角色"])
        characters["猫娘"]["旧名"].setdefault("_reserved", {}).pop("character_uid", None)
        target_cm.save_characters(characters, bypass_write_fence=True)
        target_cm.backfill_character_uids()
        loaded = target_cm.load_characters()["猫娘"]
        uid = get_character_uid(loaded["云端角色"])
        assert uid and get_character_uid(loaded["旧名"]) not in (None, uid)
        marker = {"old": "旧名", "new": "云端角色", "uid": uid}
        await set_roster_marker(target_cm.config_dir, "pending_rename", marker)
        response = await download(overwrite=True)
        payload = json.loads(response.body)
        # Mutation: allowing an ambiguous case or replying "try again later" must fail
        assert response.status_code == 409 and payload["code"] == "VISIT_DATA_AMBIGUOUS"
        _assert_localized_error_payload(payload, "cloudsave.error.visitDataAmbiguous")
        # Name the other character so the user can resolve it themselves (mutation: omitting the name must fail)
        assert payload["message_params"] == {"first": "云端角色", "second": "旧名"}
        assert get_character_uid(target_cm.load_characters()["猫娘"]["云端角色"]) == uid
        peers = json.loads((Path(target_cm.config_dir) / "visit_peers.json").read_text(encoding="utf-8"))
        assert peers["pending_rename"] == marker


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cloudsave_overwrite_of_an_ambiguous_chained_rename_names_the_character_that_exists(monkeypatch):
    # Chained rename Aold -> B, which was later named Cloud Character (its current name); B is owned by another character, and Aold no longer exists.
    # The "other character" in the message must be the actual local B, not a nonexistent Aold selected by alphabetical order (mutation: alphabetical selection must fail)
    from main_logic.visit.subjects import set_roster_marker

    async with _visit_download_env(monkeypatch, target_name="云端角色") as (target_cm, download, _retire_state):
        characters = target_cm.load_characters()
        characters["猫娘"]["乙"] = copy.deepcopy(characters["猫娘"]["云端角色"])
        characters["猫娘"]["乙"].setdefault("_reserved", {}).pop("character_uid", None)
        target_cm.save_characters(characters, bypass_write_fence=True)
        target_cm.backfill_character_uids()
        uid = get_character_uid(target_cm.load_characters()["猫娘"]["云端角色"])
        marker = {"old": "Aold", "new": "乙", "uid": uid, "chained": ["云端角色"]}
        await set_roster_marker(target_cm.config_dir, "pending_rename", marker)
        response = await download(overwrite=True)
        payload = json.loads(response.body)
        assert response.status_code == 409 and payload["code"] == "VISIT_DATA_AMBIGUOUS"
        assert payload["message_params"] == {"first": "云端角色", "second": "乙"}


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("handoff", ["new-manager", "restarted", "starting"])
async def test_forced_download_preserves_session_ownership_during_disconnect(tmp_path, monkeypatch, handoff):
    """A disconnect can yield to a replacement or return early without stopping the session."""
    mgr = _make_active_session_mgr()
    cm = _setup_force_test_env(tmp_path, active_mgr=mgr)
    _write_runtime_state(cm, character_name="小满")
    module = importlib.import_module("main_routers.cloudsave_router")
    slot = module.get_role_state()["小满"]
    next_manager = _make_active_session_mgr() if handoff == "new-manager" else mgr

    async def replace():
        mgr.is_active = handoff == "restarted"
        mgr.is_starting = handoff == "starting"
        slot.session_manager = next_manager

    mgr.disconnected_by_server.side_effect = replace
    release = AsyncMock(return_value=True)
    monkeypatch.setattr(module, "release_memory_server_character", release)
    monkeypatch.setattr(module, "is_cloudsave_provider_available", lambda _: True)
    with patch.object(module, "import_cloudsave_character_unit", return_value={"detail": {}}) as apply, \
         patch.object(module, "_reload_after_character_download", AsyncMock(return_value=(True, ""))):
        response = await module.post_cloudsave_character_download(
            "小满", _DummyRequest({"overwrite": True, "force": True}),
        )

    assert slot.session_manager is next_manager
    assert response.status_code == 503
    assert json.loads(response.body)["code"] == "SESSION_TERMINATE_FAILED"
    release.assert_not_awaited()
    apply.assert_not_called()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["created", "deleted", "replaced", "generation", "active"])
async def test_cloudsave_download_rechecks_the_released_identity_before_import(tmp_path, monkeypatch, change):
    """A release for an earlier name owner cannot authorize a later overwrite."""
    from utils.config_manager import assign_new_character_uid
    from utils.recent_file import activate_recent_paths

    name = "小满"
    cm = _setup_force_test_env(tmp_path)
    _write_runtime_state(cm, character_name="Other" if change == "created" else name)
    cm.backfill_character_uids()
    module = importlib.import_module("main_routers.cloudsave_router")
    normal_preflight = module._visit_name_refusal
    calls = 0

    async def race(config_manager, character_name):
        nonlocal calls
        calls += 1
        if calls == 2:
            if change == "generation":
                activate_recent_paths([Path(cm.memory_dir) / name / "recent.json"])
            elif change == "active":
                module.get_role_state().update(_make_role_state_for_test({name: _make_active_session_mgr()}))
            else:
                payload = cm.load_characters()
                roles = payload["猫娘"]
                if change == "created":
                    roles[name] = copy.deepcopy(roles["Other"])
                if change == "deleted":
                    del roles[name]
                else:
                    assign_new_character_uid(roles[name])
                cm.save_characters(payload, bypass_write_fence=True)
        return await normal_preflight(config_manager, character_name)

    release = AsyncMock(return_value=True)
    resume = AsyncMock(return_value=True)
    monkeypatch.setattr(module, "_visit_name_refusal", race)
    monkeypatch.setattr(module, "is_cloudsave_provider_available", lambda _: True)
    monkeypatch.setattr(module, "release_memory_server_character", release)
    monkeypatch.setattr(module, "notify_memory_server_reload", resume)
    with patch.object(module, "import_cloudsave_character_unit", return_value={"detail": {}}) as apply, \
         patch.object(module, "_reload_after_character_download", AsyncMock(return_value=(True, ""))):
        response = await module.post_cloudsave_character_download(name, _DummyRequest({"overwrite": True}))

    assert calls == 2
    apply.assert_not_called()
    assert response.status_code == 409
    payload = json.loads(response.body)
    if change == "active":
        assert payload["code"] == "ACTIVE_SESSION_BLOCKED" and not payload.get("can_force")
    else:
        assert payload["code"] == "LOCAL_CHARACTER_CHANGED"
        _assert_localized_error_payload(payload, "cloudsave.error.localCharacterChanged")
    if change == "created":
        release.assert_not_awaited()
        resume.assert_not_awaited()
    else:
        release.assert_awaited_once()
        token = release.await_args.kwargs["derived_task_claim_token"]
        resume.assert_awaited_once()
        assert resume.await_args.kwargs["release_derived_task_claims"] == {name: (token,)}
