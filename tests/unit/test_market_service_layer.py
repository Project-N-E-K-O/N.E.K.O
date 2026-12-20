"""Unit tests for sunk market domain services and thin router compatibility facades."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import inspect
import json
import threading
import time
import typing
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx2 as httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from main_routers import (
    model_market_application as app_facade,
    model_market_router as model_router,
    theater_market_router as theater_router,
)
from main_routers.system_router import _shared as system_shared
from services.model_workshop import (
    application as model_app_svc,
    market_service as model_market_svc,
)
from services.model_workshop.bundle import BundleError
from services.model_workshop.market import Connection, Launch
from services.model_workshop.paths import WorkshopError
from services.theater import market_service as theater_market_svc
from utils.cloudsave_runtime import MaintenanceModeError

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
SUNK_SERVICE_FILES = (
    REPO_ROOT / "services" / "model_workshop" / "market_service.py",
    REPO_ROOT / "services" / "model_workshop" / "application.py",
    REPO_ROOT / "services" / "theater" / "market_service.py",
)
FORBIDDEN_SERVICE_ROOTS = frozenset(
    {
        "fastapi",
        "starlette",
        "main_routers",
        "main_logic",
        "app",
        "plugin",
        "nekopower",
    }
)


def _iter_imported_modules(tree: ast.AST) -> list[str]:
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                imported.append(node.module)
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            is_dynamic = (
                isinstance(func, ast.Attribute) and func.attr == "import_module"
            ) or (
                isinstance(func, ast.Name)
                and func.id in {"import_module", "__import__"}
            )
            first = node.args[0]
            if is_dynamic and isinstance(first, ast.Constant) and isinstance(first.value, str):
                imported.append(first.value)
    return imported


def _normalize_live2d_test_path(model_path: object) -> str:
    text = str(model_path or "").strip().replace("\\", "/")
    if text.startswith("/workshop/"):
        parts = [part for part in text.split("/") if part]
        return "/".join(parts[2:]) if len(parts) >= 3 else ""
    for prefix in ("/user_live2d/", "/user_live2d_local/", "/static/"):
        if text.startswith(prefix):
            return text[len(prefix) :]
    return text.lstrip("/")


def _make_launch(
    *,
    phase: str = "installed",
    result: dict | None = None,
    selection: tuple | None = None,
    steam_entry: str | None = None,
) -> Launch:
    launch = Launch(
        request_id="r" * 32,
        name="Neko",
        character_id="c" * 32,
        witness=("root", 1, 2, 3, 4, 5, 6),
        expires=time.monotonic() + 300,
        phase=phase,
        selection=selection,
        result=result,
        connection=Connection(),
    )
    if steam_entry is not None:
        launch.steam_install = SimpleNamespace(entry=steam_entry)
    return launch


# ---------------------------------------------------------------------------
# 1. Layering purity, thinness ratchets, routes, and facade type-hint contracts
# ---------------------------------------------------------------------------


def test_market_services_are_framework_and_layer_pure() -> None:
    """AST guard: sunk market services must stay free of web/router/upper-layer imports."""
    for py_file in SUNK_SERVICE_FILES:
        assert py_file.is_file(), f"Missing service module: {py_file}"
        tree = ast.parse(py_file.read_bytes(), filename=str(py_file))
        for mod_name in _iter_imported_modules(tree):
            root = mod_name.split(".", 1)[0]
            assert root not in FORBIDDEN_SERVICE_ROOTS, (
                f"{py_file.relative_to(REPO_ROOT)} imports forbidden module {mod_name!r}"
            )
            assert not mod_name.startswith("services.knowledge"), (
                f"{py_file.relative_to(REPO_ROOT)} must not import {mod_name!r}"
            )


def test_market_routers_stay_thin_and_keep_no_trailing_slash_routes() -> None:
    """Guard route inventory, trailing-slash ban, and thinned router line budgets."""
    model_routes = {
        (tuple(sorted(route.methods - {"HEAD", "OPTIONS"})), route.path)
        for route in model_router.router.routes
        if isinstance(route, APIRoute)
    }
    assert model_routes == {
        (("POST",), "/api/model-market/launch"),
        (("GET",), "/api/model-market/launch/{request_id}"),
        (("POST",), "/api/model-market/launch/{request_id}/select"),
        (("POST",), "/api/model-market/launch/{request_id}/cancel"),
        (("POST",), "/api/model-market/launch/{request_id}/apply"),
        (("POST",), "/api/model-market/launch/{request_id}/ready"),
        (("POST",), "/api/model-market/launch/{request_id}/invalidate"),
        (("POST",), "/api/model-market/imports"),
        (("GET",), "/api/model-market/tasks/{task_id}"),
        (("POST",), "/api/model-market/tasks/{task_id}/cancel"),
        (("GET",), "/api/model-market/installed"),
    }

    theater_routes = {
        (tuple(sorted(route.methods - {"HEAD", "OPTIONS"})), route.path)
        for route in theater_router.router.routes
        if isinstance(route, APIRoute)
    }
    assert theater_routes == {
        (("POST",), "/api/theater-market/launch"),
        (("GET",), "/api/theater-market/launch/{request_id}"),
        (("POST",), "/api/theater-market/launch/{request_id}/import"),
    }

    for _, path in model_routes | theater_routes:
        assert not path.endswith("/"), f"Trailing slash forbidden on API route: {path}"

    ratchets = {
        REPO_ROOT / "main_routers" / "model_market_router.py": 390,
        REPO_ROOT / "main_routers" / "model_market_application.py": 110,
        REPO_ROOT / "main_routers" / "theater_market_router.py": 150,
    }
    for path, max_lines in ratchets.items():
        actual = len(path.read_text(encoding="utf-8").splitlines())
        assert actual <= max_lines, f"{path.name} regrew to {actual} lines (budget {max_lines})"


def test_market_router_facades_preserve_exports_identity_and_type_hints() -> None:
    """Verify public/test facade symbols, identity links, and runtime type hints."""
    assert model_router.MAX_IMPORT_BODY == model_market_svc.MAX_IMPORT_BODY
    for symbol in (
        "router",
        "connected_downloads",
        "apply_installed",
        "ModelImportBodyGuard",
        "_PackageFormParser",
        "_OwnedUpload",
        "_preflight",
        "_error",
        "_command",
        "_public_result",
        "_public_task",
        "get_config_manager",
        "get_service",
        "maintain",
        "Registry",
        "WorkshopPaths",
        "JSONResponse",
    ):
        assert hasattr(model_router, symbol), f"model_market_router missing {symbol}"

    assert app_facade.build_apply_payload is model_app_svc.build_apply_payload
    assert app_facade.is_selection_already_active is model_app_svc.is_selection_already_active
    assert app_facade.finalize_apply_outcome is model_app_svc.finalize_apply_outcome

    for symbol in (
        "router",
        "_launches",
        "_TTL",
        "_MAX_LAUNCHES",
        "theater",
        "market_story",
        "character_config_mutation_lock",
        "_prune",
        "_launch",
        "_public",
        "_mutation",
        "create_launch",
        "launch_status",
        "import_market_story",
    ):
        assert hasattr(theater_router, symbol), f"theater_market_router missing {symbol}"

    for mod in (
        model_market_svc,
        model_app_svc,
        theater_market_svc,
        model_router,
        app_facade,
        theater_router,
    ):
        for name, obj in vars(mod).items():
            if inspect.isfunction(obj) and getattr(obj, "__module__", "") == mod.__name__:
                hints = typing.get_type_hints(obj)
                assert isinstance(hints, dict), f"{mod.__name__}.{name} failed get_type_hints"


# ---------------------------------------------------------------------------
# 2. Pure unit tests for services/model_workshop/market_service.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exc", "expected_code", "expected_status", "expect_retry_after"),
    [
        (BundleError("bundle_corrupt"), "bundle_corrupt", 422, False),
        (WorkshopError("model_workshop_task_not_found"), "model_workshop_task_not_found", 404, False),
        (WorkshopError("model_market_expired"), "model_market_expired", 404, False),
        (WorkshopError("model_market_operation_unknown"), "model_market_operation_unknown", 404, False),
        (WorkshopError("model_archive_too_large"), "model_archive_too_large", 413, False),
        (WorkshopError("model_workshop_busy"), "model_workshop_busy", 409, True),
        (WorkshopError("model_workshop_install_conflict"), "model_workshop_install_conflict", 409, True),
        (WorkshopError("model_workshop_closed"), "model_workshop_closed", 409, True),
        (WorkshopError("model_market_invalid_selection"), "model_market_invalid_selection", 400, False),
        (WorkshopError("model_market_unavailable"), "model_market_unavailable", 502, False),
        (WorkshopError("model_market_target_changed"), "model_market_target_changed", 409, True),
        (WorkshopError("market_auth_required"), "market_auth_required", 409, True),
        (MaintenanceModeError("readonly"), "model_workshop_storage_blocked", 409, True),
        (OSError("/secret/internal/path"), "model_workshop_io_error", 503, True),
    ],
)
def test_classify_market_error_maps_all_domain_categories(
    exc: BaseException,
    expected_code: str,
    expected_status: int,
    expect_retry_after: bool,
) -> None:
    classified = model_market_svc.classify_market_error(exc)
    assert classified.error_code == expected_code
    assert classified.status_code == expected_status
    assert classified.as_dict() == {"success": False, "error_code": expected_code}
    assert classified.headers["Cache-Control"] == "no-store"
    assert ("Retry-After" in classified.headers) is expect_retry_after


def test_import_and_command_validation_helpers() -> None:
    assert model_market_svc.validate_import_content_type("multipart/form-data; boundary=abc") is None
    assert model_market_svc.validate_import_content_type("application/json") == (
        "model_import_multipart_required",
        415,
    )
    assert model_market_svc.validate_import_content_type(
        "multipart/form-data; boundary=" + "x" * (model_market_svc.MAX_IMPORT_HEADER_BYTES + 1)
    ) == ("model_import_incomplete", 400)

    model_market_svc.validate_command_content_type("application/json; charset=utf-8")
    with pytest.raises(model_market_svc.MarketCommandValidationError) as wrong_ct:
        model_market_svc.validate_command_content_type("text/plain")
    assert wrong_ct.value.status_code == 415

    assert model_market_svc.parse_market_command_payload(b"{}", set()) == {}
    assert model_market_svc.parse_market_command_payload(
        b'{"operation_id":"1"}', set(), {"operation_id"}
    ) == {"operation_id": "1"}

    with pytest.raises(model_market_svc.MarketCommandValidationError) as too_large:
        model_market_svc.parse_market_command_payload(b" " * (model_market_svc.MAX_COMMAND_BYTES + 1), set())
    assert too_large.value.status_code == 413

    for bad_raw in (b"{", b"[]", b'{"unexpected": 1}'):
        with pytest.raises(model_market_svc.MarketCommandValidationError) as invalid:
            model_market_svc.parse_market_command_payload(bad_raw, set())
        assert invalid.value.status_code == 400


@pytest.mark.asyncio
async def test_select_connected_model_dispatches_native_and_steam_and_rejects_bad_source() -> None:
    seen: list[tuple] = []

    class FakeDownloads:
        async def select(self, config, request_id, *args, **kwargs):
            seen.append((config, request_id, args, kwargs))
            return {"phase": "downloading"}

    downloads = FakeDownloads()
    cfg = object()
    native = await model_market_svc.select_connected_model(
        downloads,
        cfg,
        "req-1",
        {"model_id": 7, "expected_sha256": "a" * 64, "byte_size": 12, "operation_id": "1" * 32},
    )
    assert native == {"success": True, "phase": "downloading"}
    assert seen[-1] == (cfg, "req-1", (7, "a" * 64, 12, "1" * 32), {})

    steam = await model_market_svc.select_connected_model(
        downloads,
        cfg,
        "req-2",
        {"source": "steam_workshop", "publishedfileid": "42", "operation_id": "2" * 32},
    )
    assert steam == {"success": True, "phase": "downloading"}
    assert seen[-1] == (cfg, "req-2", (), {"publishedfileid": "42", "operation_id": "2" * 32})

    for bad_cmd in (
        {"source": "other", "publishedfileid": "42", "operation_id": "2" * 32},
        {"source": "steam_workshop", "publishedfileid": 42, "operation_id": "2" * 32},
    ):
        with pytest.raises(WorkshopError, match="model_market_invalid_selection"):
            await model_market_svc.select_connected_model(downloads, cfg, "req-3", bad_cmd)


@pytest.mark.asyncio
async def test_model_market_service_task_and_installed_workflows_offload_sync_calls() -> None:
    main_tid = threading.get_ident()
    worker_tids: list[int] = []

    class FakeService:
        def receive(self, source):
            worker_tids.append(threading.get_ident())
            return f"attempt-{source}"

        def status(self, task_id):
            worker_tids.append(threading.get_ident())
            return {"task_id": task_id, "phase": "completed", "error": None, "result": {"id": 1}}

        async def acancel(self, task_id):
            return {"task_id": task_id, "phase": "cancelled", "error": "cancelled", "result": None}

    fake_service = FakeService()
    cfg = SimpleNamespace(tag="cfg")

    received = await model_market_svc.receive_imported_package(
        cfg, "src", service_getter=lambda c: fake_service
    )
    assert received == {"success": True, "task_id": "attempt-src"}

    status = await model_market_svc.get_import_task(
        cfg,
        "task-1",
        service_getter=lambda c: fake_service,
        public_task_fn=lambda c, data: model_market_svc.public_task(
            c, data, public_result_fn=lambda _c, row: {"projected": row["id"]}
        ),
    )
    assert status == {
        "task_id": "task-1",
        "phase": "completed",
        "error_code": None,
        "result": {"projected": 1},
    }

    cancelled = await model_market_svc.cancel_import_task(
        cfg, "task-1", service_getter=lambda c: fake_service
    )
    assert cancelled == {
        "task_id": "task-1",
        "phase": "cancelled",
        "error_code": "cancelled",
        "result": None,
    }

    maintained: list[int] = []

    class FakeRegistry:
        def __init__(self, paths):
            self.paths = paths

        def installed(self):
            worker_tids.append(threading.get_ident())
            return [{"row": "r1"}]

    class FakePaths:
        @staticmethod
        def capture(config):
            return config

    installed = await model_market_svc.list_installed_models(
        cfg,
        maintain_fn=lambda _c: maintained.append(threading.get_ident()),
        registry_cls=FakeRegistry,
        paths_cls=FakePaths,
        public_result_fn=lambda _c, row: {"mapped": row["row"]},
    )
    assert installed == {"success": True, "items": [{"mapped": "r1"}]}
    assert maintained and all(tid != main_tid for tid in maintained + worker_tids)


# ---------------------------------------------------------------------------
# 3. Pure unit tests for services/model_workshop/application.py
# ---------------------------------------------------------------------------


def test_build_apply_payload_and_already_active_detection() -> None:
    not_ready = _make_launch(phase="downloading", result=None)
    with pytest.raises(WorkshopError, match="model_market_not_installed"):
        model_app_svc.build_apply_payload(not_ready)

    local_l2d = _make_launch(
        result={
            "model_format": "live2d",
            "name": "neko_model_abc",
            "url": "/user_live2d/neko_model_abc/Avatar.model3.json",
        }
    )
    l2d_payload = model_app_svc.build_apply_payload(local_l2d)
    assert l2d_payload == {"model_type": "live2d", "live2d": "neko_model_abc"}
    chars_l2d = {
        "猫娘": {
            "Neko": {
                "_reserved": {
                    "avatar": {
                        "model_type": "live2d",
                        "asset_source": "local_imported",
                        "live2d": {"model_path": "neko_model_abc/Avatar.model3.json"},
                    }
                }
            }
        }
    }
    assert model_app_svc.is_selection_already_active(
        local_l2d,
        chars_l2d,
        l2d_payload,
        normalize_live2d_catalog_path=_normalize_live2d_test_path,
    )

    steam_mmd_raw = _make_launch(
        selection=("steam_workshop", "999"),
        steam_entry="Models/Avatar#1.pmx",
        result={
            "model_format": "mmd",
            "name": "Avatar",
            "url": "/workshop/999/Models/Avatar%231.pmx",
        },
    )
    mmd_payload = model_app_svc.build_apply_payload(steam_mmd_raw)
    assert mmd_payload == {
        "model_type": "live3d",
        "mmd": "/workshop/999/Models/Avatar#1.pmx",
        "item_id": "999",
    }

    steam_mmd_pct = _make_launch(
        selection=("steam_workshop", "999"),
        steam_entry="Models/100%20Avatar.pmx",
        result={
            "model_format": "mmd",
            "name": "Avatar",
            "url": "/workshop/999/Models/100%2520Avatar.pmx",
        },
    )
    pct_payload = model_app_svc.build_apply_payload(steam_mmd_pct)
    assert pct_payload["mmd"] == "/workshop/999/Models/100%2520Avatar.pmx"


def test_finalize_apply_outcome_preserves_saved_state_and_retryable_auth() -> None:
    saved_launch = _make_launch(phase="saved", result={"model_format": "vrm", "url": "/user_vrm/a.vrm"})
    receipt = model_app_svc.finalize_apply_outcome(
        saved_launch, {"success": False, "error_code": "refresh_boom"}
    )
    assert receipt["phase"] == "saved"
    assert receipt["error_code"] == "model_market_refresh_failed"

    pending_launch = _make_launch(phase="installed", result={"model_format": "vrm", "url": "/user_vrm/a.vrm"})
    with pytest.raises(WorkshopError, match="market_auth_pending"):
        model_app_svc.finalize_apply_outcome(
            pending_launch, {"success": False, "error_code": "market_auth_pending"}
        )
    assert pending_launch.phase == "installed"

    failed_launch = _make_launch(phase="applying", result={"model_format": "vrm", "url": "/user_vrm/a.vrm"})
    with pytest.raises(WorkshopError, match="model_market_apply_failed"):
        model_app_svc.finalize_apply_outcome(failed_launch, {"success": False})
    assert failed_launch.phase == "blocked"


@pytest.mark.asyncio
async def test_apply_installed_selection_runs_verify_off_loop_and_gate_on_main(monkeypatch) -> None:
    main_tid = threading.get_ident()
    verify_tids: list[int] = []
    voice_tids: list[int] = []
    cfg = SimpleNamespace(name="cfg")
    launch = _make_launch(
        result={"model_format": "vrm", "name": "a", "url": "/user_vrm/a.vrm"}
    )
    monkeypatch.setattr(launch, "check", lambda c, chars=None: None)
    characters = {
        "猫娘": {
            "Neko": {
                "_reserved": {
                    "avatar": {
                        "model_type": "live2d",
                        "asset_source": "builtin",
                        "live2d": {"model_path": "/static/mao.model3.json"},
                    }
                }
            }
        }
    }

    @contextmanager
    def fake_installed_cm(passed_config, passed_result):
        assert passed_config is cfg
        verify_tids.append(threading.get_ident())
        yield

    async def fake_save(*, name, payload, guard, verified_steam_entry, on_saved):
        assert name == "Neko"
        assert verified_steam_entry is None
        with pytest.raises(WorkshopError, match="model_market_target_changed"):
            await guard(object(), characters)
        noop = await guard(cfg, characters)
        assert noop is False
        assert launch.phase == "applying"
        return {"success": True}

    def fake_voice_busy(name, chars):
        voice_tids.append(threading.get_ident())
        return False

    receipt = await model_app_svc.apply_installed_selection(
        cfg,
        launch,
        normalize_live2d_catalog_path=_normalize_live2d_test_path,
        is_voice_busy=fake_voice_busy,
        save_character_avatar=fake_save,
        installed_selection_cm=fake_installed_cm,
    )
    assert receipt["phase"] == "saved"
    assert verify_tids and all(tid != main_tid for tid in verify_tids)
    assert voice_tids == [main_tid]


# ---------------------------------------------------------------------------
# 4. Pure unit tests for services/theater/market_service.py
# ---------------------------------------------------------------------------


def test_theater_market_helpers_hostname_ttl_and_hash_router_url() -> None:
    assert theater_market_svc.is_local_market_hostname("127.0.0.1") is True
    assert theater_market_svc.is_local_market_hostname("localhost") is True
    assert theater_market_svc.is_local_market_hostname("::1") is True
    assert theater_market_svc.is_local_market_hostname("192.168.1.50") is False
    assert theater_market_svc.is_local_market_hostname(None) is False

    launches = {
        "expired": {"request_id": "expired", "character_id": "c1", "expires": 5.0},
        "active": {"request_id": "active", "character_id": "c1", "phase": "browsing", "expires": 50.0},
    }
    row = theater_market_svc.get_active_launch(
        launches, "active", get_current_character_id=lambda: "c1", now=10.0
    )
    assert row["request_id"] == "active"
    assert "expired" not in launches

    with pytest.raises(ValueError, match="theater_market_request_expired"):
        theater_market_svc.get_active_launch(launches, "expired", get_current_character_id=lambda: "c1", now=10.0)
    with pytest.raises(ValueError, match="catgirl_changed_requires_new_session"):
        theater_market_svc.get_active_launch(launches, "active", get_current_character_id=lambda: "c2", now=10.0)

    browse_url = theater_market_svc.build_market_launch_url(
        "https://market.test/",
        selection=None,
        origin="http://127.0.0.1:48911",
        code="abc",
        request_id="req1",
    )
    assert browse_url.startswith("https://market.test/#/theater?")
    selected_url = theater_market_svc.build_market_launch_url(
        "https://market.test/",
        selection={"id": 42},
        origin="http://127.0.0.1:48911",
        code="abc",
        request_id="req1",
    )
    assert selected_url.startswith("https://market.test/#/shares/42?kind=theater&neko_auto=1&")


@pytest.mark.asyncio
async def test_create_market_launch_validation_no_leak_and_cancel_propagation(monkeypatch) -> None:
    launches: dict[str, dict] = {}
    binding_calls = 0

    def get_char():
        nonlocal binding_calls
        binding_calls += 1
        return "char-1"

    with pytest.raises(theater_market_svc.TheaterMarketError) as lan_err:
        await theater_market_svc.create_market_launch(
            launches=launches,
            hostname="192.168.1.99",
            origin="http://192.168.1.99:48911",
            payload={},
            get_character_id=get_char,
        )
    assert (lan_err.value.reason, lan_err.value.status_code) == ("theater_market_local_required", 400)
    assert binding_calls == 0

    binding_calls = 0
    full = {"r1": {"expires": 9999.0}}
    with pytest.raises(theater_market_svc.TheaterMarketError) as busy_err:
        await theater_market_svc.create_market_launch(
            launches=full,
            hostname="127.0.0.1",
            origin="http://127.0.0.1:48911",
            payload={},
            get_character_id=get_char,
            max_launches=1,
            now_fn=lambda: 100.0,
        )
    assert (busy_err.value.reason, busy_err.value.status_code) == ("theater_market_busy", 429)
    assert binding_calls == 0

    async def fail_pair():
        raise RuntimeError("plugin server down")

    with pytest.raises(theater_market_svc.TheaterMarketError) as down_err:
        await theater_market_svc.create_market_launch(
            launches=launches,
            hostname="127.0.0.1",
            origin="http://127.0.0.1:48911",
            payload={},
            get_character_id=get_char,
            pair_code_fn=fail_pair,
        )
    assert (down_err.value.reason, down_err.value.status_code) == ("theater_market_unavailable", 502)
    assert launches == {}

    async def cancelled_pair():
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await theater_market_svc.create_market_launch(
            launches=launches,
            hostname="127.0.0.1",
            origin="http://127.0.0.1:48911",
            payload={},
            get_character_id=get_char,
            pair_code_fn=cancelled_pair,
        )


@pytest.mark.asyncio
async def test_import_market_story_package_offloads_existing_hash_compile(tmp_path) -> None:
    """Verify both new compilation and existing-package comparison run off the event loop."""
    main_tid = threading.get_ident()
    compile_tids: list[int] = []
    existing_path = tmp_path / "story_1.json"
    existing_path.write_text('{"id": "story_1", "v": 1}', encoding="utf-8")
    incoming_raw = b'{"id": "story_1", "v": 2}'
    digest = hashlib.sha256(incoming_raw).hexdigest()

    class FakeRegistry:
        def __init__(self) -> None:
            self.root = tmp_path / "numeric_v2" / "packages"

        def compile_for_import(self, package):
            compile_tids.append(threading.get_ident())
            return SimpleNamespace(
                story_id="story_1",
                package_hash=f"hash-{package['v']}",
                story=package,
            )

        def package_file_exists(self, story_id: str) -> bool:
            return True

        def package_path(self, story_id: str) -> Path:
            return existing_path

    @asynccontextmanager
    async def noop_guard(_root, _story_id):
        yield

    launch = {
        "request_id": "req-1",
        "character_id": "char-1",
        "phase": "browsing",
        "selection": None,
        "lock": asyncio.Lock(),
        "expires": 999.0,
    }
    launches = {"req-1": launch}

    async def fake_story(_share_id):
        return {"id": 5, "revision": 2, "file_sha256": digest, "byte_size": len(incoming_raw)}

    async def fake_load_registry(_cfg):
        return FakeRegistry()

    async def fake_assert_writable(_cfg, _target):
        return None

    hooks = theater_market_svc.TheaterStorageHooks(
        get_character_id=lambda: "char-1",
        get_config=SimpleNamespace,
        load_registry=fake_load_registry,
        numeric_root=lambda _cfg: tmp_path,
        assert_story_recovered=lambda _reg, _sid: None,
        assert_writable=fake_assert_writable,
        write_transaction=lambda _cfg, _root: None,
    )

    with pytest.raises(theater_market_svc.TheaterMarketError) as conflict:
        await theater_market_svc.import_market_story_package(
            launches=launches,
            launch=launch,
            request_id="req-1",
            raw=incoming_raw,
            share_id=5,
            revision=2,
            file_sha256=digest,
            hooks=hooks,
            market_story_fn=fake_story,
            character_lock=asyncio.Lock(),
            story_session_guard=noop_guard,
            now_fn=lambda: 10.0,
        )
    assert (conflict.value.reason, conflict.value.status_code) == ("numeric_story_exists", 409)
    assert len(compile_tids) == 2
    assert all(tid != main_tid for tid in compile_tids)


# ---------------------------------------------------------------------------
# 5. Late-binding monkeypatch sentinel contract tests on router facades
# ---------------------------------------------------------------------------


def test_model_market_router_facade_late_binding_sentinels(monkeypatch) -> None:
    """Monkeypatching facade attributes on model_market_router must reach sunk services."""
    sentinel_cfg = SimpleNamespace(tag="sentinel-config")
    calls: list[str] = []

    class SentinelService:
        def status(self, task_id):
            calls.append(f"status:{task_id}")
            return {"task_id": task_id, "phase": "completed", "error": None, "result": {"k": 1}}

    class SentinelRegistry:
        def __init__(self, captured):
            assert captured == "SENTINEL_PATHS"

        def installed(self):
            calls.append("installed")
            return [{"k": 2}]

    class SentinelPaths:
        @staticmethod
        def capture(config):
            assert config is sentinel_cfg
            return "SENTINEL_PATHS"

    monkeypatch.setattr(model_router, "get_config_manager", lambda: sentinel_cfg)
    monkeypatch.setattr(model_router, "get_service", lambda cfg: SentinelService())
    monkeypatch.setattr(model_router, "maintain", lambda cfg: calls.append("maintain"))
    monkeypatch.setattr(model_router, "Registry", SentinelRegistry)
    monkeypatch.setattr(model_router, "WorkshopPaths", SentinelPaths)
    monkeypatch.setattr(
        model_router, "_public_result", lambda cfg, row: {"sentinel_row": row["k"]}
    )
    monkeypatch.setattr(system_shared, "AUTOSTART_CSRF_TOKEN", "sentinel-csrf")

    app = FastAPI()
    app.include_router(model_router.router)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 40000)) as client:
        task_resp = client.get("/api/model-market/tasks/abc")
        assert task_resp.status_code == 200
        assert task_resp.json()["result"] == {"sentinel_row": 1}

        inst_resp = client.get("/api/model-market/installed")
        assert inst_resp.status_code == 200
        assert inst_resp.json() == {"success": True, "items": [{"sentinel_row": 2}]}

    assert calls == ["status:abc", "maintain", "installed"]


@pytest.mark.asyncio
async def test_model_market_application_facade_late_binding_sentinels(monkeypatch) -> None:
    """Monkeypatching installed_selection and _drain_sync on model_market_application must take effect."""
    from main_routers.characters_router import live2d_models as models

    seen: list[str] = []
    cfg = SimpleNamespace(tag="cfg")
    launch = _make_launch(
        result={"model_format": "vrm", "name": "demo", "url": "/user_vrm/demo.vrm"}
    )
    monkeypatch.setattr(launch, "check", lambda c, chars=None: seen.append("check"))

    @contextmanager
    def sentinel_installed_selection(passed_cfg, passed_result):
        assert passed_cfg is cfg
        seen.append("installed_selection")
        yield

    async def sentinel_drain(fn):
        seen.append("drain_sync")
        return await asyncio.to_thread(fn)

    async def fake_update_catgirl_l2d(name, request):
        guard = request.state.model_workshop_guard
        assert await guard(
            cfg,
            {
                "猫娘": {
                    "Neko": {
                        "_reserved": {
                            "avatar": {
                                "model_type": "live2d",
                                "asset_source": "builtin",
                                "live2d": {"model_path": "/static/a.model3.json"},
                            }
                        }
                    }
                }
            },
        ) is False
        return SimpleNamespace(body=json.dumps({"success": True}).encode())

    monkeypatch.setattr(app_facade, "installed_selection", sentinel_installed_selection)
    monkeypatch.setattr(app_facade, "_drain_sync", sentinel_drain)
    monkeypatch.setattr(app_facade, "_is_catgirl_voice_busy", lambda _n, _c: False)
    monkeypatch.setattr(models, "update_catgirl_l2d", fake_update_catgirl_l2d)

    receipt = await app_facade.apply_installed(cfg, launch)
    assert receipt["phase"] == "saved"
    assert seen == ["drain_sync", "installed_selection", "check"]


def test_theater_market_router_facade_late_binding_sentinels(monkeypatch) -> None:
    """Monkeypatching theater_market_router attributes must reach services.theater.market_service."""
    from config import network
    from tests.fake_clock import patch_module_clock
    from utils import market_config

    theater_router._launches.clear()
    try:
        clock = [100.0]
        patch_module_clock(monkeypatch, theater_router, monotonic=lambda: clock[0])
        monkeypatch.setattr(theater_router, "_TTL", 5)
        monkeypatch.setattr(theater_router, "_MAX_LAUNCHES", 1)
        monkeypatch.setattr(
            theater_router.theater,
            "_current_catgirl_binding",
            lambda _cfg: {"character_id": "sentinel-char"},
        )
        monkeypatch.setattr(
            theater_router.theater,
            "_validate_local_mutation_request",
            lambda *args, **kwargs: None,
        )
        monkeypatch.setattr(theater_router.theater, "get_config_manager", lambda: SimpleNamespace())
        monkeypatch.setattr(network, "resolve_user_plugin_base", lambda: "http://127.0.0.1:19999")
        monkeypatch.setattr(market_config, "get_market_web_url", lambda: "https://sentinel.market")

        async def sentinel_story(*_args):
            return {"id": 88, "revision": 3, "file_sha256": "b" * 64, "byte_size": 10}

        monkeypatch.setattr(theater_router, "market_story", sentinel_story)

        class FakePairClient:
            def __init__(self, **_kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return False

            async def post(self, url, **_kwargs):
                return httpx.Response(
                    200,
                    json={"one_time_code": "sentinel-code"},
                    request=httpx.Request("POST", url),
                )

        monkeypatch.setattr(httpx, "AsyncClient", FakePairClient)

        app = FastAPI()
        app.include_router(theater_router.router)
        with TestClient(app, base_url="http://127.0.0.1:48911") as client:
            created = client.post("/api/theater-market/launch", json={"random": True})
            assert created.status_code == 200
            req_id = created.json()["request_id"]
            assert "https://sentinel.market/#/shares/88" in created.json()["url"]
            assert "neko_code=sentinel-code" in created.json()["url"]
            assert theater_router._launches[req_id]["expires"] == 105.0

            # Second launch hits monkeypatched _MAX_LAUNCHES == 1.
            busy = client.post("/api/theater-market/launch", json={})
            assert busy.status_code == 429
            assert busy.json()["reason"] == "theater_market_busy"

            # Advancing monkeypatched clock expires the launch using _TTL == 5.
            clock[0] = 106.0
            expired = client.get(f"/api/theater-market/launch/{req_id}")
            assert expired.status_code == 409
            assert expired.json()["reason"] == "theater_market_request_expired"
    finally:
        theater_router._launches.clear()


def test_theater_market_router_character_lock_late_binding(monkeypatch) -> None:
    """Both facade-level and utils.character_memory lock patches must take effect."""
    from utils import character_memory

    facade_lock = asyncio.Lock()
    monkeypatch.setattr(theater_router, "character_config_mutation_lock", facade_lock)
    assert theater_router._resolve_character_lock() is facade_lock
    monkeypatch.undo()

    upstream_lock = asyncio.Lock()
    monkeypatch.setattr(character_memory, "character_config_mutation_lock", upstream_lock)
    assert theater_router._resolve_character_lock() is upstream_lock
