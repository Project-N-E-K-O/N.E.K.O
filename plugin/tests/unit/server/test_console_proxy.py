"""What the console pages ask of the task agents goes through this server to the agent process."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from plugin.server.infrastructure import mutation_auth
from plugin.server.infrastructure.exceptions import register_exception_handlers
from plugin.server.routes import console_proxy
from utils.host_origin_guard import HostOriginGuardMiddleware

pytestmark = pytest.mark.plugin_unit

PAGE = "http://127.0.0.1:48916"


class Agent:
    """Stands in for the agent process: records what arrives, answers what the test set."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answer: Any = httpx.Response(200, json={"success": True})

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def agent(monkeypatch: pytest.MonkeyPatch) -> Agent:
    stand_in = Agent()
    client = httpx.AsyncClient(transport=httpx.MockTransport(stand_in.handle))
    monkeypatch.setattr(console_proxy, "_http", lambda: client)
    monkeypatch.setattr(console_proxy, "_remote", lambda: False)
    return stand_in


@pytest.fixture
def app() -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(console_proxy.router)
    app.add_middleware(HostOriginGuardMiddleware)
    return app


def _client(app: FastAPI, headers: dict[str, str] | None = None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)), base_url=PAGE, headers=headers or {},
    )


def _page_reads() -> dict[str, str]:
    """What a browser sends with a request of the console page for something of its own server."""
    return {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Referer": f"{PAGE}/ui/"}


def _page_changes() -> dict[str, str]:
    return {"Origin": PAGE, "X-CSRF-Token": mutation_auth.AUTOSTART_CSRF_TOKEN}


async def test_a_read_of_the_console_page_reaches_the_agent_with_the_token_and_its_answer_comes_back(app, agent):
    agent.answer = httpx.Response(200, json={"success": True, "categories": []})
    async with _client(app, _page_reads()) as client:
        answer = await client.get("/console/space/entries", params={"project": "ledger tool", "archive_year": "2026"})
    assert answer.status_code == 200 and answer.json() == {"success": True, "categories": []}
    (request,) = agent.requests
    assert request.method == "GET" and request.url.path == "/console/space/entries"
    assert dict(request.url.params) == {"project": "ledger tool", "archive_year": "2026"}
    assert request.headers["X-CSRF-Token"] == mutation_auth.AUTOSTART_CSRF_TOKEN
    assert request.url.host == "127.0.0.1"


async def test_a_change_of_the_console_page_reaches_the_agent_with_its_body(app, agent):
    async with _client(app, _page_changes()) as client:
        answer = await client.post("/console/permissions", json={"category": "run_command", "mode": "deny"})
    assert answer.status_code == 200
    (request,) = agent.requests
    assert request.method == "POST" and request.url.path == "/console/permissions"
    assert json.loads(request.content) == {"category": "run_command", "mode": "deny"}
    assert request.headers["X-CSRF-Token"] == mutation_auth.AUTOSTART_CSRF_TOKEN


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
async def test_every_changing_method_is_passed_on_as_it_came(app, agent, method):
    async with _client(app, _page_changes()) as client:
        answer = await client.request(method, "/console/space/entries/a-note", json={"title": "x"})
    assert answer.status_code == 200 and agent.requests[0].method == method


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"},
        {"Referer": "https://evil.example/page"},
    ],
)
async def test_a_page_of_another_site_reads_nothing_through_this_server(app, agent, headers):
    async with _client(app, headers) as client:
        answer = await client.get("/console/permissions")
    assert answer.status_code == 403 and agent.requests == []


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example", "X-CSRF-Token": "guess"},
        {"Origin": PAGE},
        {"Origin": PAGE, "X-CSRF-Token": "guess"},
        {"Sec-Fetch-Site": "cross-site"},
        # A program on this computer: neither an Origin nor anything a browser says.
        {},
        {"X-CSRF-Token": "guess"},
    ],
)
async def test_a_change_without_the_page_and_its_token_is_refused_before_the_agent_hears_of_it(app, agent, headers):
    async with _client(app, headers) as client:
        answer = await client.post("/console/permissions", json={"category": "run_command", "mode": "allow"})
    assert answer.status_code == 403 and agent.requests == []


def _changing_routes() -> list[tuple[str, str]]:
    """Every way to change something through this server, taken from its routes: one added later is among them."""
    return [
        (method, re.sub(r"\{\w+:path\}", "storage/transcripts/clean", re.sub(r"\{\w+\}", "x", route.path)))
        for route in console_proxy.router.routes
        for method in sorted(route.methods - {"GET", "HEAD", "OPTIONS"})
    ]


@pytest.mark.parametrize(("method", "path"), _changing_routes())
async def test_a_program_on_this_computer_changes_nothing_without_the_token(app, agent, method, path):
    async with _client(app) as client:
        refused = await client.request(method, path, json={"mode": "outputs"})
        assert refused.status_code == 403 and refused.headers["X-CSRF-Failure"] == "token"
        assert agent.requests == []
        # With it the request is let in as before; what comes of it is the route's.
        let_in = await client.request(
            method, path, json={"mode": "outputs"}, headers={"X-CSRF-Token": mutation_auth.AUTOSTART_CSRF_TOKEN},
        )
    assert let_in.status_code != 403


@pytest.mark.parametrize("what", ["install", "install/cancel", "uninstall"])
async def test_no_program_on_this_computer_has_an_agent_installed_or_removed_without_the_token(app, agent, what):
    """A task agent that can run commands can send this very request: what is on the user's computer is theirs to say."""
    path = f"/console/runtimes/codex/{what}"
    async with _client(app) as client:
        for headers in ({}, {"X-CSRF-Token": "guess"}):
            refused = await client.post(path, headers=headers)
            assert refused.status_code == 403 and agent.requests == []
        let_in = await client.post(path, headers={"X-CSRF-Token": mutation_auth.AUTOSTART_CSRF_TOKEN})
    assert let_in.status_code != 403 and [request.url.path for request in agent.requests] == [path]


async def test_with_the_backend_away_from_the_user_things_are_read_and_not_changed(app, agent, monkeypatch):
    monkeypatch.setattr(console_proxy, "_remote", lambda: True)
    async with _client(app, _page_changes()) as client:
        refused = await client.post("/console/runtime/dsh/install")
    assert refused.status_code == 501 and refused.json()["detail"] == {"code": "remote_backend"}
    assert agent.requests == []
    async with _client(app, _page_reads()) as client:
        assert (await client.get("/console/runtime")).status_code == 200
    assert len(agent.requests) == 1


async def test_what_the_agent_refuses_is_told_as_the_agent_told_it(app, agent):
    agent.answer = httpx.Response(409, json={"detail": {"code": "stale"}})
    async with _client(app, _page_changes()) as client:
        answer = await client.post("/console/permissions", json={"category": "run_command", "mode": "allow"})
    assert answer.status_code == 409 and answer.json() == {"detail": {"code": "stale"}}


@pytest.mark.parametrize("answer", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow"), httpx.Response(200, text="<html>")])
async def test_an_agent_that_does_not_answer_is_told_as_such(app, agent, answer):
    agent.answer = answer
    async with _client(app, _page_reads()) as client:
        seen = await client.get("/console/runtime")
    assert seen.status_code == 502 and seen.json()["detail"] == {"code": "agent_unreachable"}


@pytest.mark.parametrize(
    ("payload", "command"),
    [
        ({"enabled": True}, {"command": "set_agent_enabled", "enabled": True}),
        ({"enabled": False}, {"command": "set_agent_enabled", "enabled": False}),
        ({"key": "browser_use_enabled", "value": True}, {"command": "set_flag", "key": "browser_use_enabled", "value": True}),
        ({"key": "computer_use_enabled", "value": False}, {"command": "set_flag", "key": "computer_use_enabled", "value": False}),
        # Not a capability: whether the main page shows the task HUD.
        ({"key": "task_hud_visible", "value": False}, {"command": "set_task_hud_visible", "value": False}),
        ({"key": "task_hud_visible", "value": True}, {"command": "set_task_hud_visible", "value": True}),
    ],
)
async def test_a_switch_goes_to_the_main_server_as_the_command_it_is(app, agent, payload, command):
    async with _client(app, _page_changes()) as client:
        answer = await client.post("/console/switch", json=payload)
    assert answer.status_code == 200 and answer.json() == {"success": True}
    (request,) = agent.requests
    import config

    assert request.url.path == "/api/agent/command" and request.url.port == config.MAIN_SERVER_PORT
    assert request.url.host == "127.0.0.1"
    assert request.headers["X-CSRF-Token"] == mutation_auth.AUTOSTART_CSRF_TOKEN
    assert "origin" not in request.headers
    assert request.headers["Referer"] == f"http://127.0.0.1:{config.MAIN_SERVER_PORT}/"
    assert json.loads(request.content) == command


@pytest.mark.parametrize(
    "payload",
    [
        {"key": "user_plugin_enabled", "value": False},
        {"key": "agent_enabled", "value": True},
        {"enabled": "yes"},
        {"enabled": True, "key": "browser_use_enabled", "value": True},
        {"key": "browser_use_enabled", "value": 1},
        {"key": "task_hud_visible", "value": "false"},
        {"key": "task_hud_visible", "value": None},
        {"command": "set_task_hud_visible", "value": True},
        {"command": "refresh_state"},
        {"command": "set_agent_enabled", "profile": {"x": 1}},
        {"key": [], "value": True},
        {"key": {"a": 1}, "value": True},
        [],
    ],
)
async def test_nothing_but_those_switches_reaches_the_command_route(app, agent, payload):
    async with _client(app, _page_changes()) as client:
        answer = await client.post("/console/switch", json=payload)
    assert answer.status_code == 400 and answer.json()["detail"] == {"code": "bad_switch"}
    assert agent.requests == []


async def test_a_switch_needs_the_page_and_its_token_and_a_backend_that_is_with_the_user(app, agent, monkeypatch):
    async with _client(app, {"Origin": PAGE}) as client:
        assert (await client.post("/console/switch", json={"enabled": True})).status_code == 403
    monkeypatch.setattr(console_proxy, "_remote", lambda: True)
    async with _client(app, _page_changes()) as client:
        refused = await client.post("/console/switch", json={"enabled": True})
    assert refused.status_code == 501 and agent.requests == []


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx.Response(200, json={"success": False, "error": "tool_server responded 500"}), "switch_failed"),
        (httpx.Response(502, json={"success": False}), "switch_failed"),
        (httpx.ConnectError("refused"), "agent_unreachable"),
        (httpx.Response(200, text="<html>"), "agent_unreachable"),
    ],
)
async def test_a_switch_that_was_not_taken_is_told_as_such(app, agent, answer, code):
    agent.answer = answer
    async with _client(app, _page_changes()) as client:
        seen = await client.post("/console/switch", json={"enabled": True})
    assert seen.status_code == 502 and seen.json()["detail"] == {"code": code}


@pytest.mark.parametrize(
    "path",
    [
        "/console/..%2Fagent%2Fcommand",
        "/console/..%2Fnekopower%2Fdispatch",
        "/console/space/..%2F..%2Fagent%2Fflags",
        "/console/space/%2E%2E/%2E%2E/agent/flags",
        "/console/.%2Fruntime",
        "/console/space%5C..%5C..%5Cagent%5Cflags",
        "/console/runtime%2F",
        "/console/space/%0Aentries",
    ],
)
@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_a_path_that_climbs_out_of_the_console_routes_reaches_nothing(app, agent, method, path):
    headers = _page_reads() if method == "GET" else _page_changes()
    async with _client(app, headers) as client:
        answer = await client.request(method, path, json=None if method == "GET" else {"command": "set_agent_enabled"})
    assert answer.status_code == 404
    assert agent.requests == []


async def test_a_name_in_the_path_is_sent_on_as_one_segment(app, agent):
    async with _client(app, _page_reads()) as client:
        answer = await client.get("/console/space/entries/a%20b%3Fc%23d", params={"project": "ledger tool"})
    assert answer.status_code == 200
    (request,) = agent.requests
    assert request.url.raw_path.split(b"?")[0] == b"/console/space/entries/a%20b%3Fc%23d"
    assert dict(request.url.params) == {"project": "ledger tool"}


async def test_the_routes_that_wait_for_the_user_or_a_model_are_given_the_time(app, agent):
    async with _client(app, _page_changes()) as client:
        await client.post("/console/space/pick-directory", json={})
        await client.post("/console/familiars/draft", json={"text": "x"})
        await client.post("/console/familiars/one/rename", json={"name": "x"})
        await client.delete("/console/runtimes/codex/accounts/acc_1")
        await client.post("/console/permissions", json={})
    picked, drafted, renamed, removed, other = agent.requests
    # The dialog stays open for two minutes, a draft is given 45 seconds.
    assert picked.extensions["timeout"]["read"] > 120
    assert drafted.extensions["timeout"]["read"] > 45
    # Another program may have to be started for it.
    assert renamed.extensions["timeout"]["read"] > 120
    # And whatever is read of an account is waited for before it is changed.
    assert removed.extensions["timeout"]["read"] > 180
    assert other.extensions["timeout"]["read"] < 45


def test_the_router_is_part_of_the_plugin_server():
    from pathlib import Path

    source = (Path(console_proxy.__file__).resolve().parents[1] / "http_app.py").read_text(encoding="utf-8")
    assert "console_proxy_router" in source
    # Awaited where the server shuts down, not only imported.
    assert "await close_console_proxy()" in source


async def test_switch_succeeds_through_full_main_middleware_stack_behind_proxy(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
):
    import config
    from main_routers import agent_router
    from main_routers.system_router import _shared as system_shared
    from utils.asgi_body_limit import InboundBodySizeLimitMiddleware
    from utils.instance_access import InstanceAccessMiddleware

    monkeypatch.setenv("NEKO_BEHIND_PROXY", "true")
    monkeypatch.delenv("NEKO_ACTIVITY_TRACKER_REMOTE", raising=False)
    monkeypatch.delenv("ACTIVITY_TRACKER_REMOTE", raising=False)
    monkeypatch.setattr(system_shared, "AUTOSTART_CSRF_TOKEN", mutation_auth.AUTOSTART_CSRF_TOKEN)
    monkeypatch.setattr(console_proxy, "_remote", lambda: False)
    monkeypatch.setattr(agent_router, "get_session_manager", dict)

    class _StubCfg:
        @staticmethod
        def get_character_data():
            return ("", "", "", "", "", "", "", "", "")

        @staticmethod
        def is_agent_free():
            return False

    monkeypatch.setattr(agent_router, "get_config_manager", _StubCfg)

    tool_requests: list[httpx.Request] = []

    def _tool_handler(request: httpx.Request) -> httpx.Response:
        tool_requests.append(request)
        return httpx.Response(200, json={"success": True})

    tool_client = httpx.AsyncClient(transport=httpx.MockTransport(_tool_handler))
    monkeypatch.setattr(agent_router, "_get_http_client", lambda: tool_client)

    main_app = FastAPI()
    main_app.include_router(agent_router.router)
    main_app.add_middleware(InboundBodySizeLimitMiddleware)
    main_app.add_middleware(InstanceAccessMiddleware)
    main_app.add_middleware(HostOriginGuardMiddleware)

    main_base = f"http://127.0.0.1:{config.MAIN_SERVER_PORT}"
    real_async_client = httpx.AsyncClient
    unsigned_client = real_async_client(
        transport=httpx.ASGITransport(app=main_app, client=("127.0.0.1", 54321)),
        base_url=main_base,
    )

    def _patched_console_async_client(*args, **kwargs):
        if "transport" not in kwargs:
            kwargs["transport"] = httpx.ASGITransport(app=main_app, client=("127.0.0.1", 54321))
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(console_proxy, "_client", None)
    monkeypatch.setattr(console_proxy.httpx, "AsyncClient", _patched_console_async_client)

    try:
        async with _client(app, _page_changes()) as client:
            answer = await client.post("/console/switch", json={"enabled": True})
        assert answer.status_code == 200 and answer.json() == {"success": True}
        assert console_proxy._client is not None and bool(console_proxy._client._event_hooks.get("request"))
        assert len(tool_requests) == 1
        assert json.loads(tool_requests[0].content) == {
            "command": "set_agent_enabled",
            "enabled": True,
            "lanlan_name": "",
        }

        # Control: an unsigned request with an Origin header under NEKO_BEHIND_PROXY=true trips InstanceAccessMiddleware (401).
        rejected = await unsigned_client.post(
            "/api/agent/command",
            json={"command": "set_agent_enabled", "enabled": True},
            headers={"Origin": main_base, "X-CSRF-Token": mutation_auth.AUTOSTART_CSRF_TOKEN},
        )
        assert rejected.status_code == 401
        assert "instance_authorization_required" in rejected.text
    finally:
        await console_proxy.close_console_proxy()
        await unsigned_client.aclose()
        await tool_client.aclose()


async def test_self_settings_changes_rollback_questions_and_remote_exemptions(app: FastAPI, monkeypatch: pytest.MonkeyPatch):
    """Proxy self-settings ledger/rollback/questions/answers and enforce remote-mode & CSRF boundaries."""
    import config

    seen: list[httpx.Request] = []
    agent_down = False
    rollback_response = httpx.Response(200, json={"success": True, "change": {"change_id": "chg-1"}})

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.port == config.TOOL_SERVER_PORT:
            if agent_down:
                raise httpx.ConnectError("agent down")
            if request.url.path == "/console/questions":
                return httpx.Response(200, json={"questions": [{"task_id": "task-1", "question": {"id": "a1"}}]})
            if request.url.path == "/console/commissions/task-1/answer":
                return httpx.Response(200, json={"success": True, "via": "agent"})
        if request.url.port == config.MAIN_SERVER_PORT:
            if request.url.path == "/api/self-settings/changes":
                return httpx.Response(200, json={"success": True, "changes": [{"change_id": "chg-1"}]})
            if request.url.path == "/api/self-settings/changes/chg-1/rollback":
                return rollback_response
            if request.url.path == "/api/self-settings/changes/chg-1/retry-backup-cleanup":
                return httpx.Response(409, json={"success": False, "code": "backup_cleanup_unavailable"})
            if request.url.path == "/api/agent/questions":
                return httpx.Response(
                    200,
                    json={"questions": [{"task_id": "self-settings:Lan:q1", "question": {"id": "q1"}}]},
                )
            if request.url.raw_path == b"/api/agent/commissions/self-settings%3ALan%3Aq1/answer":
                return httpx.Response(200, json={"success": True, "outcome": "accepted"})
            if request.url.raw_path == b"/api/agent/commissions/nekopower-enable%3ALan%3Aq1/answer":
                return httpx.Response(200, json={"success": True, "outcome": "enabled"})
        return httpx.Response(404, json={"detail": "unhandled"})

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(console_proxy, "_http", lambda: upstream)
    monkeypatch.setattr(console_proxy, "_remote", lambda: False)

    try:
        async with _client(app) as client:
            # 1. GET /console/self-settings/changes -> main_server directly with query params.
            r = await client.get(
                "/console/self-settings/changes",
                params={"limit": "20", "lanlan_name": "Lan"},
                headers=_page_reads(),
            )
            assert r.status_code == 200 and r.json() == {"success": True, "changes": [{"change_id": "chg-1"}]}
            assert seen[-1].url.port == config.MAIN_SERVER_PORT
            assert dict(seen[-1].url.params) == {"limit": "20", "lanlan_name": "Lan"}

            # 2. POST /console/self-settings/changes/{id}/rollback preserves 409 drift JSON verbatim.
            rollback_response = httpx.Response(
                409,
                json={"success": False, "code": "setting_drifted", "current_value": False, "expected_value": True},
            )
            r_drift = await client.post(
                "/console/self-settings/changes/chg-1/rollback",
                json={"force": False},
                headers=_page_changes(),
            )
            assert r_drift.status_code == 409
            assert r_drift.json() == {
                "success": False,
                "code": "setting_drifted",
                "current_value": False,
                "expected_value": True,
            }

            cleanup = "/console/self-settings/changes/chg-1/retry-backup-cleanup"
            before = len(seen)
            denied = await client.post(cleanup, json={}, headers={"Origin": "https://external.example"})
            assert denied.status_code == 403 and len(seen) == before
            retry = await client.post(cleanup, json={}, headers=_page_changes())
            assert retry.status_code == 409 and retry.json()["code"] == "backup_cleanup_unavailable"
            assert seen[-1].url.port == config.MAIN_SERVER_PORT and json.loads(seen[-1].content) == {}

            # 3. GET /console/questions merges agent_server + main_server self-settings cards.
            r_q = await client.get("/console/questions", headers=_page_reads())
            assert r_q.status_code == 200
            assert [row["task_id"] for row in r_q.json()["questions"]] == ["task-1", "self-settings:Lan:q1"]

            # Even when agent_server is down (NekoPower OFF), self-settings cards still come back marked agent_unreadable.
            agent_down = True
            r_q_off = await client.get("/console/questions", headers=_page_reads())
            assert r_q_off.status_code == 200
            assert r_q_off.json()["agent_unreadable"] is True
            assert [row["task_id"] for row in r_q_off.json()["questions"]] == ["self-settings:Lan:q1"]
            agent_down = False

            # 4. POST /console/commissions/{id}/answer routes local cards to main_server, others to agent_server.
            r_ss = await client.post(
                "/console/commissions/self-settings:Lan:q1/answer",
                json={"question_id": "q1", "choice": "once"},
                headers=_page_changes(),
            )
            assert r_ss.status_code == 200 and r_ss.json() == {"success": True, "outcome": "accepted"}
            assert seen[-1].url.port == config.MAIN_SERVER_PORT

            r_en = await client.post(
                "/console/commissions/nekopower-enable:Lan:q1/answer",
                json={"question_id": "q1", "choice": "yes"},
                headers=_page_changes(),
            )
            assert r_en.status_code == 200 and r_en.json() == {"success": True, "outcome": "enabled"}
            assert seen[-1].url.port == config.MAIN_SERVER_PORT

            r_ag = await client.post(
                "/console/commissions/task-1/answer",
                json={"question_id": "a1", "choice": "yes"},
                headers=_page_changes(),
            )
            assert r_ag.status_code == 200 and r_ag.json() == {"success": True, "via": "agent"}
            assert seen[-1].url.port == config.TOOL_SERVER_PORT

            # 5. Remote backend still forwards self-settings answers & rollbacks to main_server,
            # while preserving CSRF/Origin checks and blocking nekopower-enable + task-agent answers at 501.
            monkeypatch.setattr(console_proxy, "_remote", lambda: True)
            rollback_response = httpx.Response(200, json={"success": True, "change": {"change_id": "chg-1"}})

            r_remote_no_csrf = await client.post(
                "/console/self-settings/changes/chg-1/rollback",
                json={"force": False},
                headers={"Origin": PAGE},
            )
            assert r_remote_no_csrf.status_code == 403

            r_remote_bad_origin = await client.post(
                "/console/commissions/self-settings:Lan:q1/answer",
                json={"question_id": "q1", "choice": "once"},
                headers={"Origin": "https://evil.example", "X-CSRF-Token": mutation_auth.AUTOSTART_CSRF_TOKEN},
            )
            assert r_remote_bad_origin.status_code == 403

            r_remote_rb = await client.post(
                "/console/self-settings/changes/chg-1/rollback",
                json={"force": False},
                headers=_page_changes(),
            )
            assert r_remote_rb.status_code == 200 and r_remote_rb.json()["success"] is True
            assert seen[-1].url.port == config.MAIN_SERVER_PORT

            r_remote_ss = await client.post(
                "/console/commissions/self-settings:Lan:q1/answer",
                json={"question_id": "q1", "choice": "once"},
                headers=_page_changes(),
            )
            assert r_remote_ss.status_code == 200 and r_remote_ss.json() == {"success": True, "outcome": "accepted"}
            assert seen[-1].url.port == config.MAIN_SERVER_PORT

            r_remote_enable = await client.post(
                "/console/commissions/nekopower-enable:Lan:q1/answer",
                json={"question_id": "q1", "choice": "once"},
                headers=_page_changes(),
            )
            assert r_remote_enable.status_code == 501
            assert r_remote_enable.json()["detail"] == {"code": "remote_backend"}

            r_remote_task = await client.post(
                "/console/commissions/task-1/answer",
                json={"question_id": "a1", "choice": "yes"},
                headers=_page_changes(),
            )
            assert r_remote_task.status_code == 501
            assert r_remote_task.json()["detail"] == {"code": "remote_backend"}

            # 6. Path traversal / backslash / control chars in change_id or commission_id are rejected with 404 before forwarding.
            seen_before = len(seen)
            for bad_rb in (
                "/console/self-settings/changes/..%5Csecret/rollback",
                "/console/self-settings/changes/chg%0A1/rollback",
                "/console/self-settings/changes/chg%0A1/retry-backup-cleanup",
            ):
                r_trav_rb = await client.post(bad_rb, json={"force": False}, headers=_page_changes())
                assert r_trav_rb.status_code == 404, bad_rb
            for bad_ans in (
                "/console/commissions/self-settings:..%5Csecret/answer",
                "/console/commissions/self-settings:Lan%0Aq1/answer",
            ):
                r_trav_ans = await client.post(bad_ans, json={"question_id": "q1", "choice": "once"}, headers=_page_changes())
                assert r_trav_ans.status_code == 404, bad_ans
            monkeypatch.setattr(console_proxy, "_remote", lambda: False)
            r_slash_rb = await client.post(
                "/console/self-settings/changes/..%2Fsecret/rollback",
                json={"force": False},
                headers=_page_changes(),
            )
            assert r_slash_rb.status_code == 404
            for bad_task_ans in (
                "/console/commissions/task-1%5Cevil/answer",
                "/console/commissions/task-1%0Aevil/answer",
            ):
                r_bad_task = await client.post(
                    bad_task_ans,
                    json={"question_id": "a1", "choice": "yes"},
                    headers=_page_changes(),
                )
                assert r_bad_task.status_code == 404, bad_task_ans
            from fastapi import HTTPException as FastAPIHTTPException
            with pytest.raises(FastAPIHTTPException) as exc_info:
                await console_proxy.answer_console_commission(None, "foo/bar")  # type: ignore[arg-type]
            assert exc_info.value.status_code == 404
            assert len(seen) == seen_before
    finally:
        await upstream.aclose()


async def test_read_console_questions_fetches_concurrently_with_short_agent_timeout(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
):
    """read_console_questions runs agent and main fetches via asyncio.gather with a 5s agent timeout."""
    import asyncio
    import config

    main_started = asyncio.Event()
    agent_timeouts: list[Any] = []
    simulate_timeout = False

    async def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.port == config.TOOL_SERVER_PORT and request.url.path == "/console/questions":
            agent_timeouts.append(request.extensions.get("timeout"))
            if simulate_timeout:
                raise httpx.ReadTimeout("agent timed out")
            # Would deadlock if _read_agent() ran sequentially before _read_main().
            await asyncio.wait_for(main_started.wait(), timeout=2.0)
            return httpx.Response(200, json={"questions": [{"task_id": "task-1", "question": {"id": "a1"}}]})
        if request.url.port == config.MAIN_SERVER_PORT and request.url.path == "/api/agent/questions":
            main_started.set()
            return httpx.Response(
                200,
                json={"questions": [{"task_id": "self-settings:Lan:q1", "question": {"id": "q1"}}]},
            )
        return httpx.Response(404, json={"detail": "unhandled"})

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(console_proxy, "_http", lambda: upstream)
    monkeypatch.setattr(console_proxy, "_remote", lambda: False)

    try:
        async with _client(app) as client:
            r = await client.get("/console/questions", headers=_page_reads())
            assert r.status_code == 200
            assert [row["task_id"] for row in r.json()["questions"]] == ["task-1", "self-settings:Lan:q1"]
            assert agent_timeouts[-1] == {"connect": 1.0, "read": 5.0, "write": 5.0, "pool": 5.0}

            simulate_timeout = True
            r_to = await client.get("/console/questions", headers=_page_reads())
            assert r_to.status_code == 200
            assert r_to.json()["agent_unreadable"] is True
            assert [row["task_id"] for row in r_to.json()["questions"]] == ["self-settings:Lan:q1"]
    finally:
        await upstream.aclose()


# ---------------------------------------------------------------------------
# Merged from test_console_proxy_artifacts.py
# ---------------------------------------------------------------------------

# Unit tests for binary artifact streaming and MIME safety in ``console_proxy``.
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.






def _build_proxy_app() -> FastAPI:
    app = FastAPI()
    app.include_router(console_proxy.router)
    app.dependency_overrides[console_proxy.require_plugin_token_bootstrap_access] = lambda: None
    return app


@pytest.mark.asyncio
async def test_console_proxy_streams_raster_artifact_with_nosniff(monkeypatch: pytest.MonkeyPatch) -> None:
    png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfake-png"
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            content=png_bytes,
            headers={
                "Content-Type": "image/png",
                "Content-Disposition": 'inline; filename="shot.png"',
            },
        )

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(console_proxy, "_http", lambda: upstream)
    monkeypatch.setattr(console_proxy, "_agent_base", lambda: "http://127.0.0.1:48912")
    monkeypatch.setattr(console_proxy, "csrf_token", lambda: "csrf-ok")

    app = _build_proxy_app()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.get("/console/commissions/c_1/artifacts/a0-deadbeef/content")
        assert res.status_code == 200
        assert res.content == png_bytes
        assert res.headers["content-type"].startswith("image/png")
        assert res.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in res.headers.get("content-security-policy", "")
        assert len(captured) == 1
        assert captured[0].headers[console_proxy.TOKEN_HEADER] == "csrf-ok"
    finally:
        await upstream.aclose()


async def test_a_pdf_goes_through_with_the_same_headers_and_a_file_read_out_as_data(app, agent):
    agent.answer = httpx.Response(200, content=b"%PDF-1.7", headers={"Content-Type": "application/pdf"})
    async with _client(app, _page_reads()) as client:
        given = await client.get("/console/commissions/c_1/artifacts/a0-1/content")
    assert (given.status_code, given.content, given.headers["content-type"]) == (200, b"%PDF-1.7", "application/pdf")
    assert given.headers["x-content-type-options"] == "nosniff"
    assert given.headers["content-security-policy"] == "default-src 'none'; sandbox"
    agent.answer = httpx.Response(200, json={"success": True, "kind": "text", "text": "<b>x</b>", "truncated": False})
    async with _client(app, _page_reads()) as client:
        seen = await client.get("/console/commissions/c_1/artifacts/a0-1/view")
        # Showing its directory does something on this machine: a page that only reads may not.
        opened = await client.post("/console/commissions/c_1/artifacts/a0-1/open-folder")
    assert seen.headers["content-type"] == "application/json" and seen.json()["kind"] == "text"
    assert opened.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_mime", ["image/svg+xml", "text/html; charset=utf-8", "application/javascript"])
async def test_console_proxy_blocks_scriptable_mime_types(monkeypatch: pytest.MonkeyPatch, bad_mime: str) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<svg onload=alert(1)></svg>", headers={"Content-Type": bad_mime})

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(console_proxy, "_http", lambda: upstream)
    monkeypatch.setattr(console_proxy, "_agent_base", lambda: "http://127.0.0.1:48912")
    monkeypatch.setattr(console_proxy, "csrf_token", lambda: "csrf-ok")

    app = _build_proxy_app()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.get("/console/commissions/c_1/artifacts/a0-svg/content")
        assert res.status_code == 502
        assert res.json()["detail"]["code"] == "unsupported_media_type"
    finally:
        await upstream.aclose()


@pytest.mark.asyncio
async def test_console_proxy_forwards_404_json_for_missing_artifact(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": {"code": "no_artifact"}})

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(console_proxy, "_http", lambda: upstream)
    monkeypatch.setattr(console_proxy, "_agent_base", lambda: "http://127.0.0.1:48912")
    monkeypatch.setattr(console_proxy, "csrf_token", lambda: "csrf-ok")

    app = _build_proxy_app()
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            res = await client.get("/console/commissions/c_1/artifacts/a0-missing/content")
        assert res.status_code == 404
        assert res.json()["detail"]["code"] == "no_artifact"
    finally:
        await upstream.aclose()


async def test_what_the_servers_own_account_has_in_other_programs_is_not_told_to_a_page_elsewhere(app, agent, monkeypatch):
    agent.answer = httpx.Response(200, json={"success": True, "sessions": []})
    async with _client(app, _page_reads()) as client:
        assert (await client.get("/console/outside")).status_code == 200
        monkeypatch.setattr(console_proxy, "_remote", lambda: True)
        for path in ("/console/outside", "/console/outside/one", "/console/outside?days=0"):
            answer = await client.get(path)
            assert answer.status_code == 501 and "remote_backend" in answer.text
        # What the host itself keeps is read as before.
        assert (await client.get("/console/sessions")).status_code == 200
    assert [request.url.path for request in agent.requests] == ["/console/outside", "/console/sessions"]
