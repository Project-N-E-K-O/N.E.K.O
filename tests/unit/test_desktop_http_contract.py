"""Every desktop method/path must be mounted exactly once.

Field checks cover FastAPI query aliases for game routing and token usage,
and successful Widget Mode requests and responses. Other field lists are
documentation with shape checks only: handlers may read Request directly,
return untyped dictionaries, or forward calls to a remote service.
"""

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from tests.fastapi_routes import effective_path, iter_routes


# Always run against the mounted application, including changes reached by
# dynamic router imports which cannot be inferred from the PR dependency graph.
pytestmark = pytest.mark.frontend_contract

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "frontend/shared-contracts/desktop-contract.v1.json"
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
