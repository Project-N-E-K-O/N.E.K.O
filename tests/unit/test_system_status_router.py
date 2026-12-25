from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from main_routers.system_router import status as system_router_module
from main_routers.system_router import _shared as system_router_shared
from main_routers.shared_state import init_shared_state
from utils import storage_location_bootstrap as storage_location_bootstrap_module
from utils.storage_migration import create_pending_storage_migration
from utils.storage_policy import save_storage_policy


SYSTEM_STATUS_ENDPOINT = "/api/system/status"
SYSTEM_CLIENT_ID_ENDPOINT = "/api/system/client-id"
SYSTEM_SOCIAL_CONFIG_ENDPOINT = "/api/system/social/config"


@pytest.fixture(autouse=True)
def _reset_shared_state_after_test():
    yield
    init_shared_state(
        role_state={},
        steamworks=None,
        templates=None,
        config_manager=None,
    )


class _DummyConfigManager:
    def __init__(self, tmp_path: Path, *, root_mode: str = "normal"):
        self.app_name = "N.E.K.O"
        self.app_docs_dir = tmp_path / "runtime" / self.app_name
        self.app_docs_dir.mkdir(parents=True, exist_ok=True)
        self._standard_root = tmp_path / "anchor-base"
        self._legacy_root = tmp_path / "legacy" / self.app_name
        (self._legacy_root / "config").mkdir(parents=True, exist_ok=True)
        (self._legacy_root / "config" / "user_preferences.json").write_text("{}", encoding="utf-8")
        self._root_mode = root_mode

    def _get_standard_data_directory_candidates(self):
        return [self._standard_root]

    def get_legacy_app_root_candidates(self):
        return [self._legacy_root]

    def load_root_state(self):
        return {
            "mode": self._root_mode,
            "last_known_good_root": str(self.app_docs_dir),
            "last_migration_result": "",
        }


def _build_client(config_manager):
    init_shared_state(
        role_state={},
        steamworks=None,
        templates=None,
        config_manager=config_manager,
    )
    app = FastAPI()
    app.include_router(system_router_module.router)
    return TestClient(app)


@pytest.mark.unit
def test_system_client_id_fails_closed_when_fresh_id_cannot_be_persisted(tmp_path):
    class _UnsavableClientIdConfigManager(_DummyConfigManager):
        def ensure_cloudsave_client_credentials(self):
            raise OSError("disk unavailable")

    with _build_client(_UnsavableClientIdConfigManager(tmp_path)) as client:
        response = client.get(SYSTEM_CLIENT_ID_ENDPOINT)

    assert response.status_code == 500
    assert response.json() == {"ok": False, "error": "internal_error"}
    assert "disk unavailable" not in response.text
    assert "no-store" in response.headers["Cache-Control"]


@pytest.mark.unit
def test_system_client_id_persists_fresh_identity_before_returning(tmp_path):
    class _FreshClientIdConfigManager(_DummyConfigManager):
        def __init__(self, root):
            super().__init__(root)
            self.ensure_calls = 0

        def ensure_cloudsave_client_credentials(self):
            self.ensure_calls += 1
            return "fresh-client-id", "p" * 43

    config_manager = _FreshClientIdConfigManager(tmp_path)
    with _build_client(config_manager) as client:
        response = client.get(SYSTEM_CLIENT_ID_ENDPOINT)

    assert response.status_code == 200
    assert response.json() == {"ok": True, "client_id": "fresh-client-id"}
    assert config_manager.ensure_calls == 1
    assert "no-store" in response.headers["Cache-Control"]


@pytest.mark.unit
def test_system_social_config_trims_override_and_falls_back(monkeypatch, tmp_path):
    config_manager = _DummyConfigManager(tmp_path)
    monkeypatch.setenv("NEKO_SOCIAL_BASE_URL", "  https://social.example.test/api/  ")
    monkeypatch.setenv("NEKO_AUTH_URL", "  https://auth.example.test/  ")

    with _build_client(config_manager) as client:
        configured = client.get(SYSTEM_SOCIAL_CONFIG_ENDPOINT)
        monkeypatch.setenv("NEKO_SOCIAL_BASE_URL", "   ")
        monkeypatch.delenv("NEKO_AUTH_URL")
        fallback = client.get(SYSTEM_SOCIAL_CONFIG_ENDPOINT)

    assert configured.status_code == 200
    assert configured.json() == {
        "ok": True,
        "social_base_url": "https://social.example.test/api",
        "auth_public_url": "https://auth.example.test",
        "enabled": True,
    }
    assert fallback.json()["social_base_url"] == "https://community.project-neko.cn"
    assert fallback.json()["auth_public_url"] == "https://auth.project-neko.cn"
    assert "no-store" in configured.headers["Cache-Control"]


@pytest.mark.unit
@pytest.mark.parametrize("value", [
    "https://auth.example.test?x=1",
    "https://auth.example.test/#frag",
    "ftp://auth.example.test",
    "auth.example.test",
])
def test_validate_http_url_rejects_values_that_cannot_take_a_path(value):
    from utils import social_base

    with pytest.raises(ValueError):
        social_base.validate_http_url(value, name="NEKO_AUTH_URL")


@pytest.mark.unit
def test_invalid_auth_url_falls_back_and_is_reported_once(monkeypatch, caplog):
    from utils import social_base

    social_base._resolve_auth_public_url.cache_clear()
    monkeypatch.setenv("NEKO_AUTH_URL", "https://auth.example.test?x=1")
    with caplog.at_level("ERROR", logger=social_base.logger.name):
        results = {social_base.auth_public_url() for _ in range(3)}
    social_base._resolve_auth_public_url.cache_clear()

    assert results == {"https://auth.project-neko.cn"}
    errors = [r for r in caplog.records if "NEKO_AUTH_URL" in r.getMessage()]
    assert len(errors) == 1
    assert errors[0].levelname == "ERROR"


@pytest.mark.unit
def test_system_status_reports_migration_required_when_storage_selection_is_blocking(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)

    with _build_client(config_manager) as client:
        response = client.get(SYSTEM_STATUS_ENDPOINT)

    assert response.status_code == 200
    assert "no-store" in response.headers["Cache-Control"]
    assert response.headers["Pragma"] == "no-cache"
    assert response.headers["Expires"] == "0"
    payload = response.json()
    assert payload["ok"] is True
    assert payload["status"] == "migration_required"
    assert payload["ready"] is False
    assert payload["storage"]["selection_required"] is True
    assert payload["storage"]["legacy_cleanup_pending"] is False
    assert payload["storage"]["blocking_reason"] == "selection_required"


@pytest.mark.unit
def test_system_status_uses_runtime_config_manager_fallback_when_shared_state_is_not_ready(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)

    with patch.object(
        system_router_shared,
        "get_config_manager",
        side_effect=RuntimeError("shared_state unavailable"),
    ), patch.object(
        system_router_shared,
        "get_runtime_config_manager",
        return_value=config_manager,
    ):
        with _build_client(config_manager) as client:
            response = client.get(SYSTEM_STATUS_ENDPOINT)

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["status"] == "migration_required"
    assert payload["storage"]["blocking_reason"] == "selection_required"


@pytest.mark.unit
def test_system_status_reports_ready_after_storage_policy_when_dev_override_disabled(tmp_path, monkeypatch):
    config_manager = _DummyConfigManager(tmp_path)
    save_storage_policy(
        config_manager,
        selected_root=config_manager.app_docs_dir,
        selection_source="current",
    )
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    with _build_client(config_manager) as client:
        response = client.get(SYSTEM_STATUS_ENDPOINT)

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["status"] == "ready"
    assert payload["ready"] is True
    assert payload["storage"]["selection_required"] is False
    assert payload["storage"]["legacy_cleanup_pending"] is False
    assert payload["storage"]["blocking_reason"] == ""


@pytest.mark.unit
def test_system_status_marks_probe_failure_without_exposing_details(tmp_path):
    client = _build_client(_DummyConfigManager(tmp_path))
    with patch.object(system_router_module, "build_storage_location_bootstrap_payload", side_effect=RuntimeError("private path")):
        response = client.get(SYSTEM_STATUS_ENDPOINT)
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "starting"
    assert payload["ready"] is False
    assert payload["probe_failed"] is True
    assert "private path" not in response.text


@pytest.mark.unit
def test_readiness_waits_for_main_routes_after_storage_selection(tmp_path, monkeypatch):
    from app import main_server
    from main_routers import storage_location_router

    config_manager = _DummyConfigManager(tmp_path)
    monkeypatch.setattr(storage_location_bootstrap_module, "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION", False)
    monkeypatch.setattr(main_server, "_runtime_startup_init_completed", False)
    monkeypatch.setattr(main_server, "_main_runtime_limited_mode_enabled", True)
    monkeypatch.setattr(main_server, "_main_runtime_limited_mode_reason", "selection_required")
    client = _build_client(config_manager)
    client.app.include_router(storage_location_router.router)
    client.app.middleware("http")(main_server.main_storage_limited_mode_guard)
    probes = (SYSTEM_STATUS_ENDPOINT, "/api/storage/location/status")
    with client:
        assert client.get(SYSTEM_STATUS_ENDPOINT).json()["status"] == "migration_required"
        assert client.get(probes[1]).json()["status"] == "selection_required"
        save_storage_policy(
            config_manager, selected_root=config_manager.app_docs_dir, selection_source="current"
        )
        assert client.get("/api/agent/user_plugin/dashboard").status_code == 409
        for probe in probes:
            payload = client.get(probe).json()
            assert payload["storage"]["selection_required"] is False
            assert payload["ready"] is False
            assert payload["status"] == "starting"

        monkeypatch.setattr(main_server, "_runtime_startup_init_completed", True)
        for probe in probes:
            payload = client.get(probe).json()
            assert payload["ready"] is True
            assert payload["status"] == "ready"


@pytest.mark.unit
def test_system_status_reports_migration_required_for_recovery_state_even_without_first_run_selection(
    tmp_path,
    monkeypatch,
):
    config_manager = _DummyConfigManager(tmp_path, root_mode="deferred_init")
    save_storage_policy(
        config_manager,
        selected_root=config_manager.app_docs_dir,
        selection_source="current",
    )
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    with _build_client(config_manager) as client:
        response = client.get(SYSTEM_STATUS_ENDPOINT)

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["status"] == "migration_required"
    assert payload["ready"] is False
    assert payload["storage"]["selection_required"] is False
    assert payload["storage"]["recovery_required"] is True
    assert payload["storage"]["blocking_reason"] == "recovery_required"


@pytest.mark.unit
def test_system_status_reports_migration_required_when_checkpoint_is_pending(tmp_path, monkeypatch):
    config_manager = _DummyConfigManager(tmp_path)
    save_storage_policy(
        config_manager,
        selected_root=config_manager.app_docs_dir,
        selection_source="current",
    )
    create_pending_storage_migration(
        config_manager,
        source_root=config_manager.app_docs_dir,
        target_root=tmp_path / "new-storage" / "N.E.K.O",
        selection_source="recommended",
    )
    monkeypatch.setattr(
        storage_location_bootstrap_module,
        "DEVELOPMENT_ALWAYS_REQUIRE_SELECTION",
        False,
    )

    with _build_client(config_manager) as client:
        response = client.get(SYSTEM_STATUS_ENDPOINT)

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["status"] == "migration_required"
    assert payload["ready"] is False
    assert payload["storage"]["migration_pending"] is True
    assert payload["storage"]["blocking_reason"] == "migration_pending"


@pytest.mark.unit
def test_system_status_treats_blocking_reason_as_not_ready(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)

    with patch.object(
        system_router_module,
        "build_storage_location_bootstrap_payload",
        return_value={
            "selection_required": False,
            "migration_pending": False,
            "recovery_required": False,
            "legacy_cleanup_pending": False,
            "blocking_reason": "runtime_initializing",
            "last_error_summary": "",
            "stage": "stage3_web_restart",
        },
    ):
        with _build_client(config_manager) as client:
            response = client.get(SYSTEM_STATUS_ENDPOINT)

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "migration_required"
    assert payload["ready"] is False
    assert payload["storage"]["blocking_reason"] == "runtime_initializing"


@pytest.mark.unit
def test_system_status_does_not_expose_legacy_versioned_route(tmp_path):
    config_manager = _DummyConfigManager(tmp_path)

    with _build_client(config_manager) as client:
        response = client.get("/api/v1/system/status")

    assert response.status_code == 404
