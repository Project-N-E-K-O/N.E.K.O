"""Every desktop method/path must be mounted exactly once.

Query aliases, language settings and Widget Mode are exercised here. For
other wire fields, the corresponding route tests use desktop_fields alongside
their behavioral assertions (settings, screenshot and forwarding).
"""

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from jsonschema import Draft202012Validator

from tests.fastapi_routes import effective_path, iter_routes
from tests.support.desktop_contract import CONTRACT_PATH, desktop_fields


# Always run against the mounted application, including changes reached by
# dynamic router imports which cannot be inferred from the PR dependency graph.
pytestmark = pytest.mark.frontend_contract

_QUERY_PATHS = ("/api/game/route/active", "/api/token-usage")


def _mounted_routes() -> tuple[Counter[tuple[str, str]], dict[str, set[str]]]:
    # Spawned interpreters do not run the pytest fixture setup.
    from tests.process_isolation import isolate_test_process

    isolate_test_process()
    from app.main_server import web_app

    registered = Counter()
    queries = {}
    for route in iter_routes(web_app.app.routes):
        path = effective_path(route)
        for method in getattr(route, "methods", None) or ():
            registered[method, path] += 1
            if method == "GET" and path in _QUERY_PATHS:
                queries[path] = {field.alias for field in route.dependant.query_params}
    return registered, queries


@pytest.mark.unit
def test_desktop_routes_exist_with_the_declared_method_and_path():
    snapshot = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert snapshot["version"] == 1
    endpoints = snapshot["http"]
    assert endpoints and len({row["path"] for row in endpoints}) == len(endpoints)
    # Several tests reload decorated router modules, appending handlers to
    # shared APIRouters even after they are mounted. Check a clean application
    # without deduplicating routes: real double registrations must still fail.
    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        registered, queries = pool.submit(_mounted_routes).result()

    missing = []
    for row in endpoints:
        path = row["path"]
        assert path.startswith("/api/") and not path.endswith("/") and "?" not in path, path
        methods = row["methods"]
        assert methods and len(set(methods)) == len(methods), row
        for method in methods:
            if registered[method, path] != 1:
                missing.append((method, path, registered[method, path]))
        for key in ("query", "request", "response"):
            fields = row.get(key, [])
            assert isinstance(fields, list) and len(fields) == len(set(fields)), row
            assert all(isinstance(field, str) and field.strip() == field and field for field in fields), row
    assert not missing, f"Expected exactly one mounted desktop route for each method/path: {missing}"

    by_path = {row["path"]: row for row in endpoints}
    for path in _QUERY_PATHS:
        declared = set(by_path[path]["query"])
        assert declared and declared <= queries[path], (path, declared, queries[path])


@pytest.mark.unit
def test_characters_come_back_as_stored_in_every_language(monkeypatch):
    """The desktop still sends a language. Forms save back what they read, so it must not change the text."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from main_routers.characters_router import crud
    from utils.language_utils import TranslationService

    path = "/api/characters"
    (key,) = desktop_fields(path, "query")
    source = {"主人": {"昵称": "阿澄"}, "猫娘": {"小满": {"昵称": "花花", "性别": "女"}}}
    manager = SimpleNamespace(aload_characters=AsyncMock(return_value=source))
    monkeypatch.setattr(crud, "get_config_manager", lambda: manager)
    monkeypatch.setattr(TranslationService, "translate_text_robust", AsyncMock(return_value="Translated"))
    app = FastAPI()
    app.include_router(crud.router)
    with TestClient(app) as client:
        plain = client.get(path).json()
        response = client.get(path, params={key: "ja"}, headers={"Accept-Language": "en-US"})
    assert response.status_code == 200
    assert response.json() == plain
    assert plain["主人"] == source["主人"]
    assert source["猫娘"]["小满"].items() <= plain["猫娘"]["小满"].items()


@pytest.mark.unit
def test_desktop_language_fields_round_trip(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from main_routers.characters_router import language_preference
    from main_routers.config_router import language, page_config
    from utils import language_utils

    name = "Fixture"
    roster = {"当前猫娘": name, "猫娘": {name: {"model_type": "pngtuber"}}}
    manager = SimpleNamespace(aload_characters=AsyncMock(return_value=roster))
    snapshot = (("Master", name, {}, roster["猫娘"]), name, 1, 0)
    steam = SimpleNamespace(
        Apps=SimpleNamespace(GetCurrentGameLanguage=lambda: "english"),
        Utils=SimpleNamespace(GetIPCountry=lambda: ""),
    )
    sync = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(page_config, "get_config_manager", lambda: manager)
    monkeypatch.setattr(page_config, "read_current_catgirl_snapshot", AsyncMock(return_value=snapshot))
    monkeypatch.setattr(language, "get_config_manager", lambda: manager)
    monkeypatch.setattr(language, "aload_ui_language_override", AsyncMock(return_value="ko"))
    monkeypatch.setattr(language, "asave_ui_language_override", AsyncMock(return_value=True))
    monkeypatch.setattr(language, "ensure_steamworks", lambda: steam)
    monkeypatch.setattr(language.get_steam_language, "_logged", True, raising=False)
    monkeypatch.setattr(language_utils, "get_global_language", lambda: "es")
    monkeypatch.setattr(language_utils, "refresh_global_language", lambda _: None)
    monkeypatch.setattr(language_preference, "apply_character_language_preference", sync)
    app = FastAPI()
    app.include_router(language.router)
    with TestClient(app) as client:
        def read(path, **expected):
            response = client.get(path)
            assert response.status_code == 200 and response.json()["success"] is True
            assert desktop_fields(path, "response") == expected.keys()
            payload = response.json()
            for key, value in expected.items():
                assert payload[key] == value
            return payload

        config = read("/api/config/page_config", autostart_csrf_token=page_config.AUTOSTART_CSRF_TOKEN)
        read("/api/config/steam_language", success=True, uiLanguage="ko", i18n_language="en")
        read("/api/config/user_language", success=True, language="es")
        path = "/api/config/ui-language"
        (key,) = desktop_fields(path, "request")
        response = client.put(
            path, json={key: "ja"},
            headers={"Origin": "http://testserver", "X-CSRF-Token": config["autostart_csrf_token"]},
        )
    assert response.status_code == 200
    assert {"success", "character_name"} <= desktop_fields(path, "response") <= response.json().keys()
    assert response.json()["success"] is True and response.json()["character_name"] == name
    sync.assert_awaited_once_with(name, "ja")


@pytest.mark.unit
def test_desktop_snapshot_wire_schema():
    """The locked sample is emitted by the PC store and read by the real app-shell adapter."""
    surface = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))["surface"]
    schema = surface["snapshotSchema"]
    Draft202012Validator.check_schema(schema)
    validate = Draft202012Validator(schema)
    sample = surface["snapshotExample"]
    validate.validate(sample)
    validate.validate(dict(sample, surfaceMode="full", hostKind="standalone", displayId=None))
    for name in surface["minimizedImplementations"] + surface["legacyMinimizedImplementations"]:
        validate.validate(dict(sample, minimizedImplementation=name))

    for field in schema["required"]:
        assert not validate.is_valid({k: v for k, v in sample.items() if k != field}), field
    for field, value in (
        ("protocolVersion", surface["version"] + 1),
        ("seq", "1"), ("epoch", True), ("viewportRevision", -1), ("hostDragActive", 0),
        ("displayId", 123), ("displayId", {}), ("displayId", True), ("hostKind", "other"),
        ("minimizedImplementation", "unknown"), ("suppressions", ["unsupported"]),
        ("bounds", dict(sample["bounds"], width=0)), ("workArea", {}), ("zoomFactor", 0),
    ):
        assert not validate.is_valid(dict(sample, **{field: value})), (field, value)


@pytest.mark.unit
def test_desktop_widget_mode_fields_round_trip(monkeypatch):
    """Exercise the declared wire keys using only an in-memory coordinator."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from main_logic.widget_mode_runtime import WidgetModeCoordinator
    from main_routers import widget_mode_router
    from main_routers.system_router import _shared

    endpoints = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))["http"]
    by_path = {row["path"]: row for row in endpoints}
    monkeypatch.setattr(widget_mode_router, "widget_mode_coordinator", WidgetModeCoordinator())
    app = FastAPI()
    app.include_router(widget_mode_router.router)
    headers = {"Origin": "http://testserver", "X-CSRF-Token": _shared.AUTOSTART_CSRF_TOKEN}
    state_path = "/api/widget-mode/state"
    with TestClient(app, headers=headers) as client:
        for path, key in (
            ("/api/widget-mode/enabled", "enabled"),
            ("/api/widget-mode/stealth-enabled", "stealthEnabled"),
        ):
            (field,) = by_path[path]["request"]
            for enabled in (True, False):
                updated = client.post(path, json={field: enabled})
                current = client.get(state_path)
                for endpoint, response in ((path, updated), (state_path, current)):
                    assert response.status_code == 200, endpoint
                    payload = response.json()
                    declared = set(by_path[endpoint]["response"])
                    assert {"success", "state"} <= declared <= payload.keys(), endpoint
                    assert payload["success"] is True and payload["state"][key] is enabled, endpoint
