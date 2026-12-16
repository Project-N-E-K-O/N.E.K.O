"""Exercise the existing Main redirect without booting inference dependencies."""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path
from urllib.parse import urlencode

import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse

from tests.docker_nginx import VARIANTS, official_server_block

pytestmark = pytest.mark.plugin_unit
ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture
def redirect():
    source = (ROOT / "main_routers/agent_router.py").read_text(encoding="utf-8")
    node = next(
        node for node in ast.parse(source).body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "redirect_plugin_dashboard"
    )
    node.decorator_list = []

    async def resolve_base():
        return "http://127.0.0.1:50123"

    namespace = {
        "os": os, "re": re, "Request": Request, "RedirectResponse": RedirectResponse,
        "JSONResponse": JSONResponse, "urlencode": urlencode, "_resolve_user_plugin_base": resolve_base,
        "_is_loopback_origin": lambda value: value == "http://localhost:50111",
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), "agent_router.py", "exec"), namespace)
    return namespace["redirect_plugin_dashboard"]


@pytest.mark.parametrize("behind_proxy", [False, True])
@pytest.mark.parametrize("page,suffix", [
    ("model-api", "/model-api"), ("knowledge", "/knowledge"),
    ("plugins", "/plugins"), ("", ""),
    ("https://example.test", ""), ("../api/config/core_api", ""),
])
async def test_plugin_settings_redirect_uses_resolved_origin_and_fixed_page(
    redirect, monkeypatch, behind_proxy, page, suffix,
):
    monkeypatch.setenv("NEKO_BEHIND_PROXY", "true" if behind_proxy else "false")
    request = Request({
        "type": "http", "method": "GET", "path": "/api/agent/user_plugin/dashboard",
        "headers": [], "query_string": urlencode({
            "page": page, "v": "revision", "unsafe": "https://example.test",
            "yui_opener_origin": "http://localhost:50111",
        }).encode(),
    })
    response = await redirect(request)
    origin = "" if behind_proxy else "http://127.0.0.1:50123"
    assert response.headers["location"] == origin + "/ui" + suffix + "?" + urlencode({
        "v": "revision", "yui_opener_origin": "http://localhost:50111",
    })


async def test_plugin_dashboard_redirect_forwards_valid_market_handoff_params_only(
    redirect, monkeypatch,
):
    monkeypatch.setenv("NEKO_BEHIND_PROXY", "false")
    valid_req = Request({
        "type": "http", "method": "GET", "path": "/api/agent/user_plugin/dashboard",
        "headers": [], "query_string": urlencode({
            "page": "plugins",
            "marketPluginId": "58",
            "marketVersion": "0.0.1",
        }).encode(),
    })
    valid_res = await redirect(valid_req)
    assert valid_res.headers["location"] == "http://127.0.0.1:50123/ui/plugins?" + urlencode({
        "marketPluginId": "58",
        "marketVersion": "0.0.1",
    })

    omitted = Request({
        "type": "http", "method": "GET", "path": "/api/agent/user_plugin/dashboard",
        "headers": [], "query_string": b"page=plugins&marketPluginId=58",
    })
    assert (await redirect(omitted)).headers["location"].endswith("/plugins?marketPluginId=58")


@pytest.mark.parametrize("behind_proxy", [False, True])
@pytest.mark.parametrize("query", [
    "marketPluginId=abc", "marketPluginId=58&marketPluginId=59", "marketVersion=1.0",
    "marketPluginId=58&marketVersion=", "marketPluginId=58&marketVersion=../1",
    "marketPluginId=58&marketVersion=1..0", "marketPluginId=58&marketVersion=%201.0",
    "marketPluginId=58&marketVersion=1&marketVersion=2", "marketPluginId=58&marketVersion=" + "a" * 65,
])
async def test_invalid_market_request_never_redirects_to_latest(redirect, monkeypatch, behind_proxy, query):
    monkeypatch.setenv("NEKO_BEHIND_PROXY", str(behind_proxy).lower())
    request = Request({
        "type": "http", "method": "GET", "path": "/api/agent/user_plugin/dashboard",
        "headers": [], "query_string": ("page=plugins&" + query).encode(),
    })
    response = await redirect(request)
    assert response.status_code == 400
    assert "location" not in response.headers


def test_docker_http_and_https_route_only_model_management_namespace_to_plugins():
    patterns = [
        pattern
        for variant in VARIANTS
        for pattern in re.findall(r"location ~ (\^/\(api/model-config[^\s]+) \{", official_server_block(variant))
    ]
    assert len(patterns) == 2
    for pattern in patterns:
        assert re.match(pattern, "/api/model-config/slots")
        assert re.match(pattern, "/api/model-config/usage")
        assert not re.match(pattern, "/api/model-config-extra")
        assert not re.match(pattern, "/api/config/core_api")
        assert not re.match(pattern, "/api/models/v1/chat/completions")
