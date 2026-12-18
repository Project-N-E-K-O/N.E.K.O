"""The desktop HTTP contract must refer to usable, registered local routes."""

from collections import Counter
import json
from pathlib import Path

import pytest

from tests.fastapi_routes import effective_path, iter_routes


CONTRACT_PATH = Path(__file__).resolve().parents[2] / "frontend/shared-contracts/desktop-contract.v1.json"


@pytest.mark.unit
def test_desktop_routes_exist_with_the_declared_method_and_path():
    # Use the application assembled for real requests, including all router
    # prefixes. This also catches a declared router that is never mounted.
    from app.main_server import web_app

    snapshot = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert snapshot["version"] == 1
    endpoints = snapshot["http"]
    assert endpoints and len({row["path"] for row in endpoints}) == len(endpoints)
    registered = Counter(
        (method, effective_path(route))
        for route in iter_routes(web_app.app.routes)
        for method in (getattr(route, "methods", None) or ())
    )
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
