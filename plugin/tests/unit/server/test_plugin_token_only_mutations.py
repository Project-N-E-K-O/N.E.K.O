"""Plugin reloads, permission / consent decisions, the plugin project
development state, removing a project and project Python package writes
require ``X-CSRF-Token``.

Every caller must send the instance token, including an originless local
one; a trusted page origin alone is not enough.
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from plugin.server.infrastructure import mutation_auth
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.exceptions import register_exception_handlers
from plugin.server.routes import plugin_consent as consent_routes
from plugin.server.routes import plugin_permissions as permission_routes
from plugin.server.routes import plugin_projects as project_routes
from plugin.server.routes import plugins as plugin_routes
from utils.host_origin_guard import HostOriginGuardMiddleware
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

pytestmark = pytest.mark.plugin_unit

PERMISSION = "system.network:connect"
TOKEN = mutation_auth.AUTOSTART_CSRF_TOKEN
TRUSTED_ORIGIN = f"http://127.0.0.1:{mutation_auth.MAIN_SERVER_PORT}"

# (method, path, json body, name of the side effect patched in ``_effects``)
TOKEN_ONLY_ROUTES = [
    ("post", "/plugin/demo/reload", None, "reload_plugin"),
    ("post", "/plugins/reload", None, "reload_all_plugins"),
    ("put", f"/plugin-permissions/plugins/demo/permissions/{PERMISSION}",
     {"state": "granted", "condition": "in_use"}, "decide_permission"),
    ("delete", f"/plugin-permissions/plugins/demo/permissions/{PERMISSION}", None, "clear_permission"),
    ("post", "/plugin-consent/plugins/demo", {"approved": False}, "deny_plugin"),
    ("delete", "/plugin-consent/plugins/demo", None, "revoke_plugin"),
    ("post", "/plugin-projects/create",
     {"parent_dir": "/nonexistent", "plugin_id": "demo_tool", "name": "Demo", "in_development": True},
     "create_project"),
    ("post", "/plugin-projects/register",
     {"source_dir": "/nonexistent", "in_development": True}, "register_project"),
    ("put", "/plugin-projects/demo-project/in-development", {"in_development": True}, "set_development"),
    ("delete", "/plugin-projects/demo-project", None, "remove_project"),
    ("put", "/plugin-projects/demo-project/python-packages/requirements",
     {"requirements": ["requests"], "revision": "r1"}, "save_requirements"),
    ("post", "/plugin-projects/demo-project/python-packages/tasks",
     {"operation": "sync", "revision": "r1"}, "start_package_task"),
    ("post", "/plugin-projects/demo-project/python-packages/tasks/t1/cancel", {}, "cancel_package_task"),
]
# The project services answer with a domain error, so an accepted request
# reaches them without needing a real project on disk.
_PROJECT_STOP = ServerDomainError(code="TEST_REACHED", message="reached", status_code=409)
ACCEPTED_STATUS = {
    "create_project": 409,
    "register_project": 409,
    "set_development": 409,
    "remove_project": 409,
    "save_requirements": 409,
    "start_package_task": 409,
    "cancel_package_task": 409,
}
ROUTE_IDS = [f"{method}-{path}" for method, path, _, _ in TOKEN_ONLY_ROUTES]


@pytest.fixture
def effects(monkeypatch: pytest.MonkeyPatch) -> dict[str, AsyncMock]:
    """Replace every side effect behind the routes with a recording mock."""
    mocks = {
        "reload_plugin": AsyncMock(return_value={"success": True, "plugin_id": "demo"}),
        "reload_all_plugins": AsyncMock(return_value={"success": True}),
        "decide_permission": AsyncMock(return_value=None),
        "clear_permission": AsyncMock(return_value=None),
        "deny_plugin": AsyncMock(return_value={"decision": "denied"}),
        "revoke_plugin": AsyncMock(return_value={"decision": None}),
        "create_project": AsyncMock(side_effect=_PROJECT_STOP),
        "register_project": AsyncMock(side_effect=_PROJECT_STOP),
        "set_development": AsyncMock(side_effect=_PROJECT_STOP),
        "remove_project": AsyncMock(side_effect=_PROJECT_STOP),
        "save_requirements": AsyncMock(side_effect=_PROJECT_STOP),
        "start_package_task": AsyncMock(side_effect=_PROJECT_STOP),
        "cancel_package_task": AsyncMock(side_effect=_PROJECT_STOP),
    }
    monkeypatch.setattr(plugin_routes.lifecycle_service, "reload_plugin", mocks["reload_plugin"])
    monkeypatch.setattr(plugin_routes.lifecycle_service, "reload_all_plugins", mocks["reload_all_plugins"])
    monkeypatch.setattr(permission_routes, "_decide", mocks["decide_permission"])
    monkeypatch.setattr(permission_routes, "_clear", mocks["clear_permission"])
    monkeypatch.setattr(permission_routes.permission_panel, "check_refusable", lambda *_: None)
    monkeypatch.setattr(permission_routes.permission_panel, "plugin_panel", lambda plugin_id, **_: {"plugin_id": plugin_id})
    monkeypatch.setattr(consent_routes, "deny_plugin", mocks["deny_plugin"])
    monkeypatch.setattr(consent_routes, "revoke_plugin", mocks["revoke_plugin"])
    monkeypatch.setattr(project_routes.service, "create_and_register_project", mocks["create_project"])
    monkeypatch.setattr(project_routes.service, "register_project", mocks["register_project"])
    monkeypatch.setattr(project_routes.service, "set_project_development", mocks["set_development"])
    monkeypatch.setattr(project_routes.service, "remove_project", mocks["remove_project"])
    monkeypatch.setattr("plugin.server.infrastructure.authoring_project_store.list_records", lambda: [])
    monkeypatch.setattr(project_routes.python_packages, "save_project_requirements", mocks["save_requirements"])
    monkeypatch.setattr(project_routes.python_packages, "start_task", mocks["start_package_task"])
    monkeypatch.setattr(project_routes.python_packages, "cancel_task", mocks["cancel_package_task"])
    return mocks


@pytest.fixture
def app() -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(plugin_routes.router)
    app.include_router(permission_routes.router)
    app.include_router(consent_routes.router)
    app.include_router(project_routes.router)
    app.add_middleware(HostOriginGuardMiddleware)
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=mutation_auth.TRUSTED_PROXY_IPS)
    return app


async def _send(app: FastAPI, method: str, path: str, body, headers: dict[str, str]) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        kwargs = {"headers": headers}
        if body is not None:
            kwargs["json"] = body
        return await client.request(method.upper(), path, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body,effect", TOKEN_ONLY_ROUTES, ids=ROUTE_IDS)
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-CSRF-Token": "wrong-token"},
        {"Origin": TRUSTED_ORIGIN},
        {"Origin": TRUSTED_ORIGIN, "X-CSRF-Token": "wrong-token"},
    ],
    ids=["local-without-token", "local-wrong-token", "page-without-token", "page-wrong-token"],
)
async def test_token_only_route_rejects_missing_or_wrong_token(
    app, effects, method, path, body, effect, headers,
):
    response = await _send(app, method, path, body, headers)

    assert response.status_code == 403
    assert response.headers.get("X-Error-Code") == "csrf_validation_failed"
    assert response.headers.get("X-CSRF-Failure") == "token"
    for mock in effects.values():
        mock.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body,effect", TOKEN_ONLY_ROUTES, ids=ROUTE_IDS)
@pytest.mark.parametrize(
    "headers",
    [{"X-CSRF-Token": TOKEN}, {"Origin": TRUSTED_ORIGIN, "X-CSRF-Token": TOKEN}],
    ids=["local-with-token", "page-with-token"],
)
async def test_token_only_route_accepts_the_instance_token(app, effects, method, path, body, effect, headers):
    response = await _send(app, method, path, body, headers)

    assert response.status_code == ACCEPTED_STATUS.get(effect, 200), response.text
    effects[effect].assert_awaited_once()


@pytest.mark.asyncio
async def test_token_only_route_still_rejects_a_foreign_origin_with_the_token(app, effects):
    response = await _send(
        app, "post", "/plugin/demo/reload", None,
        {"Origin": "https://elsewhere.example", "X-CSRF-Token": TOKEN},
    )
    assert response.status_code == 403
    assert response.headers.get("X-CSRF-Failure") == "origin"
    effects["reload_plugin"].assert_not_awaited()


@pytest.mark.asyncio
async def test_token_guarded_route_class_checks_before_reading_the_body():
    from fastapi import APIRouter

    router = APIRouter(route_class=mutation_auth.PluginTokenMutationGuardedRoute)
    reached = AsyncMock()

    @router.post("/guarded")
    async def guarded(payload: dict):
        # FastAPI reads this body before the handler and its dependencies run.
        await reached()
        return {"ok": True}

    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(router)

    consumed = False

    async def body():
        nonlocal consumed
        consumed = True
        yield b"not read before the guard"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1:48916",
    ) as client:
        denied = await client.post("/guarded", content=body())
    assert denied.status_code == 403
    assert denied.headers.get("X-CSRF-Failure") == "token"
    assert not consumed
    reached.assert_not_awaited()

    accepted = await _send(app, "post", "/guarded", {}, {"X-CSRF-Token": TOKEN})
    assert accepted.status_code == 200
    reached.assert_awaited_once()
