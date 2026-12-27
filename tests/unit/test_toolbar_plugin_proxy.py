# -*- coding: utf-8 -*-
"""Unit tests for console plugin deep links and compact toolbar plugin proxy endpoints."""

from __future__ import annotations

import json
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from config import AUTOSTART_CSRF_TOKEN
from main_routers import agent_router as agent_router_module
from main_routers import toolbar_plugins

pytestmark = pytest.mark.unit


class _DummyManager:
    def __init__(self, enabled: bool) -> None:
        self.agent_flags = {"agent_enabled": enabled, "user_plugin_enabled": enabled}


class _DummyConfig:
    def __init__(self, current_name: str = "Xiao8") -> None:
        self._current_name = current_name

    async def aget_character_data(self):
        return (None, self._current_name, None, None, None, None, None, None, None)


def _build_client() -> TestClient:
    app = FastAPI()
    app.include_router(agent_router_module.router)
    return TestClient(app)


def _csrf_headers(*, json_body: bool = False) -> dict[str, str]:
    headers = {
        "Origin": "http://127.0.0.1:48911",
        "X-CSRF-Token": AUTOSTART_CSRF_TOKEN,
    }
    if json_body:
        headers["Content-Type"] = "application/json"
    return headers


def _install_mock_env(
    monkeypatch: pytest.MonkeyPatch,
    handler,
    *,
    nekopower_enabled: bool = True,
    character_name: str = "Xiao8",
    managers: dict[str, object] | None = None,
) -> httpx.AsyncClient:
    monkeypatch.delenv("NEKO_ACTIVITY_TRACKER_REMOTE", raising=False)
    monkeypatch.delenv("ACTIVITY_TRACKER_REMOTE", raising=False)
    monkeypatch.delenv("NEKO_BEHIND_PROXY", raising=False)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def _fake_base() -> str:
        return "http://127.0.0.1:48916"

    monkeypatch.setattr(agent_router_module, "_get_http_client", lambda: client)
    monkeypatch.setattr(agent_router_module, "_resolve_user_plugin_base", _fake_base)
    monkeypatch.setattr(
        agent_router_module,
        "get_session_manager",
        lambda: managers if managers is not None else {character_name: _DummyManager(nekopower_enabled)},
    )
    monkeypatch.setattr(agent_router_module, "get_config_manager", lambda: _DummyConfig(character_name))
    return client


def _sample_plugins_payload() -> dict[str, Any]:
    return {
        "plugins": [
            {
                "id": "lifekit",
                "name": "LifeKit",
                "description": "Daily tools",
                "short_description": "Weather and life utilities",
                "status": "running",
                "has_panel": True,
                "in_development": False,
                "toolbar": {"default_action": "quick_actions", "motif": "sunny-umbrella"},
                "entries": [
                    {
                        "id": "random_recipe",
                        "name": "Random Recipe",
                        "description": "Pick a dish",
                        "has_required_params": False,
                        "quick_action": True,
                        "quick_action_config": {"priority": 1},
                    },
                    {
                        "id": "get_weather",
                        "name": "Weather",
                        "description": "Today's weather",
                        "has_required_params": False,
                        "quick_action": True,
                        "quick_action_config": {"icon": "sun", "priority": 10},
                    },
                    {
                        "id": "countdown",
                        "name": "Countdown",
                        "description": "Requires duration",
                        "has_required_params": True,
                        "quick_action": True,
                        "quick_action_config": {"priority": 20},
                    },
                    {
                        "id": "unscanned_quick",
                        "name": "Unscanned",
                        "description": "Missing has_required_params must fail closed",
                        "quick_action": True,
                    },
                    {
                        "id": "internal_helper",
                        "name": "Internal",
                        "description": "Zero-arg but not marked quick_action",
                        "has_required_params": False,
                    },
                ],
            },
            {
                "id": "explicit_entry_plugin",
                "name": "Explicit Entry",
                "status": "standby",
                "has_panel": False,
                "toolbar": {"default_action": "entry", "entry_id": "one_click"},
                "entries": [
                    {
                        "id": "one_click",
                        "name": "One Click",
                        "description": "Declared via toolbar.entry_id",
                        "has_required_params": False,
                    },
                ],
            },
            {
                "id": "stopped_plugin",
                "name": "Stopped",
                "status": "stopped",
                "has_panel": False,
                "entries": [
                    {
                        "id": "ping",
                        "name": "Ping",
                        "has_required_params": False,
                        "quick_action": True,
                    }
                ],
            },
            {
                "id": "broken_plugin",
                "name": "Broken",
                "status": "dependencies_pending",
                "has_panel": False,
                "entries": [
                    {
                        "id": "ping",
                        "name": "Ping",
                        "has_required_params": False,
                        "quick_action": True,
                    }
                ],
            },
            {
                "id": "_forge",
                "name": "Console Internal",
                "status": "running",
                "has_panel": True,
                "entries": [],
            },
        ]
    }


@pytest.mark.parametrize(
    ("query", "expected_path"),
    [
        ("page=plugin&plugin=lifekit", "http://127.0.0.1:48916/ui/plugins/lifekit"),
        ("page=plugin&plugin=mcp_adapter", "http://127.0.0.1:48916/ui/plugins/mcp_adapter"),
        ("page=plugin", "http://127.0.0.1:48916/ui/plugins"),
        ("page=plugin&plugin=../etc", "http://127.0.0.1:48916/ui/plugins"),
        ("page=plugin&plugin=..", "http://127.0.0.1:48916/ui/plugins"),
        ("page=plugin&plugin=_forge", "http://127.0.0.1:48916/ui/plugins"),
        ("page=plugin&plugin=_privacy", "http://127.0.0.1:48916/ui/plugins"),
        ("page=agency", "http://127.0.0.1:48916/ui/agency"),
        ("page=agency&familiar=s-1.a_b", "http://127.0.0.1:48916/ui/agency/s/s-1.a_b"),
        ("page=agency&familiar=..", "http://127.0.0.1:48916/ui/agency"),
        ("page=agency&familiar=a/../b", "http://127.0.0.1:48916/ui/agency"),
        (
            "page=agency&familiar=s1&yui_opener_origin=http%3A%2F%2F127.0.0.1%3A48911",
            "http://127.0.0.1:48916/ui/agency/s/s1?yui_opener_origin=http%3A%2F%2F127.0.0.1%3A48911",
        ),
    ],
)
def test_redirect_plugin_dashboard_handles_page_deep_links(
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    expected_path: str,
) -> None:
    _install_mock_env(monkeypatch, lambda req: httpx.Response(200, json={}))
    client = _build_client()
    resp = client.get(f"/api/agent/user_plugin/dashboard?{query}", follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers["location"] == expected_path


def test_get_toolbar_plugins_projects_and_sorts_eligible_quick_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_params: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/plugins":
            seen_params.update(dict(request.url.params))
            return httpx.Response(200, json=_sample_plugins_payload())
        return httpx.Response(404)

    _install_mock_env(monkeypatch, handler, nekopower_enabled=True)
    client = _build_client()
    resp = client.get("/api/agent/user_plugin/toolbar_plugins?locale=zh-CN")
    assert resp.status_code == 200
    assert seen_params == {"summary": "true", "locale": "zh-CN"}
    data = resp.json()
    assert data["success"] is True
    assert data["nekopower_enabled"] is True

    by_id = {item["id"]: item for item in data["plugins"]}
    assert "_forge" not in by_id
    assert by_id["lifekit"]["has_panel"] is True
    assert by_id["lifekit"]["toolbar"] == {"default_action": "quick_actions", "motif": "sunny-umbrella"}
    # Only zero-required-param @quick_action entries survive, ordered by (-priority, index)
    assert [qa["id"] for qa in by_id["lifekit"]["quick_actions"]] == ["get_weather", "random_recipe"]
    assert by_id["lifekit"]["quick_actions"][0]["icon"] == "sun"
    # Explicit toolbar.entry_id with zero required params is also exposed
    assert [qa["id"] for qa in by_id["explicit_entry_plugin"]["quick_actions"]] == ["one_click"]


def test_get_toolbar_plugins_returns_502_when_plugin_server_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    _install_mock_env(monkeypatch, handler, nekopower_enabled=False)
    client = _build_client()
    resp = client.get("/api/agent/user_plugin/toolbar_plugins")
    assert resp.status_code == 502
    body = resp.json()
    assert body["success"] is False
    assert body["code"] == "plugin_server_unavailable"
    assert body["nekopower_enabled"] is False
    assert body["plugins"] == []


def test_run_toolbar_plugin_entry_happy_path_polls_and_extracts_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(agent_router_module, "_TOOLBAR_RUN_POLL_INTERVAL_S", 0.0)
    poll_calls = 0
    seen_create: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_calls
        if request.method == "GET" and request.url.path == "/plugins":
            return httpx.Response(200, json=_sample_plugins_payload())
        if request.method == "POST" and request.url.path == "/runs":
            assert request.headers.get("X-CSRF-Token") == AUTOSTART_CSRF_TOKEN
            seen_create.update(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"run_id": "run_123", "status": "queued"})
        if request.method == "GET" and request.url.path == "/runs/run_123":
            poll_calls += 1
            status = "running" if poll_calls == 1 else "succeeded"
            return httpx.Response(200, json={"run_id": "run_123", "status": status})
        if request.method == "GET" and request.url.path == "/runs/run_123/export":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"type": "text", "category": "system", "text": "System noise"},
                        {"type": "text", "category": "user", "text": "  Sunny   22C in Tokyo  "},
                    ]
                },
            )
        return httpx.Response(404)

    _install_mock_env(monkeypatch, handler, nekopower_enabled=True)
    client = _build_client()
    resp = client.post(
        "/api/agent/user_plugin/plugins/lifekit/run/get_weather",
        headers=_csrf_headers(),
    )
    assert resp.status_code == 200
    assert seen_create == {"plugin_id": "lifekit", "entry_id": "get_weather", "args": {}}
    assert resp.json() == {
        "success": True,
        "run_id": "run_123",
        "status": "succeeded",
        "summary": "Sunny 22C in Tokyo",
    }


def test_run_toolbar_plugin_entry_allows_standby_explicit_toolbar_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/plugins":
            return httpx.Response(200, json=_sample_plugins_payload())
        if request.method == "POST" and request.url.path == "/runs":
            return httpx.Response(200, json={"run_id": "run_fast", "status": "succeeded"})
        if request.method == "GET" and request.url.path == "/runs/run_fast/export":
            return httpx.Response(
                200,
                json={"items": [{"type": "json", "category": "user", "json": {"summary": "Done!"}}]},
            )
        return httpx.Response(404)

    _install_mock_env(monkeypatch, handler, nekopower_enabled=True)
    client = _build_client()
    resp = client.post(
        "/api/agent/user_plugin/plugins/explicit_entry_plugin/run/one_click",
        headers=_csrf_headers(),
    )
    assert resp.status_code == 200
    assert resp.json()["summary"] == "Done!"


@pytest.mark.parametrize(
    ("plugin_id", "entry_id", "expected_status", "expected_code"),
    [
        ("_forge", "get_weather", 400, "invalid_identifier"),
        ("lifekit", "bad!entry", 400, "invalid_identifier"),
        ("missing_plugin", "get_weather", 404, "plugin_not_found"),
        ("stopped_plugin", "ping", 409, "plugin_not_running"),
        ("broken_plugin", "ping", 409, "plugin_needs_attention"),
        ("lifekit", "countdown", 403, "entry_not_toolbar_eligible"),
        ("lifekit", "unscanned_quick", 403, "entry_not_toolbar_eligible"),
        ("lifekit", "internal_helper", 403, "entry_not_toolbar_eligible"),
        ("lifekit", "nonexistent_entry", 403, "entry_not_toolbar_eligible"),
    ],
)
def test_run_toolbar_plugin_entry_enforces_eligibility_and_status_gates(
    monkeypatch: pytest.MonkeyPatch,
    plugin_id: str,
    entry_id: str,
    expected_status: int,
    expected_code: str,
) -> None:
    runs_posted = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal runs_posted
        if request.method == "GET" and request.url.path == "/plugins":
            return httpx.Response(200, json=_sample_plugins_payload())
        if request.method == "POST" and request.url.path == "/runs":
            runs_posted = True
            return httpx.Response(200, json={"run_id": "should_not_run", "status": "queued"})
        return httpx.Response(404)

    _install_mock_env(monkeypatch, handler, nekopower_enabled=True)
    client = _build_client()
    resp = client.post(
        f"/api/agent/user_plugin/plugins/{plugin_id}/run/{entry_id}",
        headers=_csrf_headers(),
    )
    assert resp.status_code == expected_status
    assert resp.json()["code"] == expected_code
    assert runs_posted is False


def test_run_toolbar_plugin_entry_blocks_when_nekopower_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_mock_env(
        monkeypatch,
        lambda req: httpx.Response(200, json=_sample_plugins_payload()),
        nekopower_enabled=False,
    )
    client = _build_client()
    resp = client.post(
        "/api/agent/user_plugin/plugins/lifekit/run/get_weather",
        headers=_csrf_headers(),
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "nekopower_disabled"


def test_run_toolbar_plugin_entry_returns_202_when_poll_budget_exhausted_without_canceling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(agent_router_module, "_TOOLBAR_RUN_POLL_INTERVAL_S", 0.0)
    monkeypatch.setattr(agent_router_module, "_TOOLBAR_RUN_POLL_TIMEOUT_S", 0.01)
    cancel_called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal cancel_called
        if request.method == "GET" and request.url.path == "/plugins":
            return httpx.Response(200, json=_sample_plugins_payload())
        if request.method == "POST" and request.url.path == "/runs":
            return httpx.Response(200, json={"run_id": "run_slow", "status": "running"})
        if request.method == "GET" and request.url.path == "/runs/run_slow":
            return httpx.Response(200, json={"run_id": "run_slow", "status": "running"})
        if request.url.path.endswith("/cancel"):
            cancel_called = True
            return httpx.Response(200, json={})
        return httpx.Response(404)

    _install_mock_env(monkeypatch, handler, nekopower_enabled=True)
    client = _build_client()
    resp = client.post(
        "/api/agent/user_plugin/plugins/lifekit/run/get_weather",
        headers=_csrf_headers(),
    )
    assert resp.status_code == 202
    assert resp.json() == {
        "success": True,
        "run_id": "run_slow",
        "status": "running",
        "pending": True,
    }
    assert cancel_called is False


def test_run_toolbar_plugin_entry_returns_502_on_terminal_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(agent_router_module, "_TOOLBAR_RUN_POLL_INTERVAL_S", 0.0)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/plugins":
            return httpx.Response(200, json=_sample_plugins_payload())
        if request.method == "POST" and request.url.path == "/runs":
            return httpx.Response(200, json={"run_id": "run_err", "status": "queued"})
        if request.method == "GET" and request.url.path == "/runs/run_err":
            return httpx.Response(
                200,
                json={
                    "run_id": "run_err",
                    "status": "failed",
                    "error": {"code": "UPSTREAM_TIMEOUT", "message": "Weather API timed out"},
                },
            )
        return httpx.Response(404)

    _install_mock_env(monkeypatch, handler, nekopower_enabled=True)
    client = _build_client()
    resp = client.post(
        "/api/agent/user_plugin/plugins/lifekit/run/get_weather",
        headers=_csrf_headers(),
    )
    assert resp.status_code == 502
    body = resp.json()
    assert body["success"] is False
    assert body["code"] == "UPSTREAM_TIMEOUT"
    assert body["error"] == "Weather API timed out"


def test_toggle_toolbar_plugin_starts_stops_and_passes_through_busy_409(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_paths.append(request.url.path)
        assert request.headers.get("X-CSRF-Token") == AUTOSTART_CSRF_TOKEN
        if request.url.path == "/plugin/web_search/start":
            return httpx.Response(200, json={"success": True})
        if request.url.path == "/plugin/web_search/stop":
            return httpx.Response(200, json={"success": True})
        if request.url.path == "/plugin/busy_plugin/start":
            return httpx.Response(
                409,
                json={"detail": "Another plugin operation is in progress; please retry shortly"},
                headers={"X-Error-Code": "PLUGIN_OPERATION_BUSY"},
            )
        return httpx.Response(404)

    _install_mock_env(monkeypatch, handler, nekopower_enabled=True)
    client = _build_client()

    start_resp = client.post(
        "/api/agent/user_plugin/plugins/web_search/toggle",
        json={"enabled": True},
        headers=_csrf_headers(json_body=True),
    )
    assert start_resp.status_code == 200
    assert start_resp.json()["enabled"] is True
    assert start_resp.json()["status"] == "running"

    stop_resp = client.post(
        "/api/agent/user_plugin/plugins/web_search/toggle",
        json={"enabled": False},
        headers=_csrf_headers(json_body=True),
    )
    assert stop_resp.status_code == 200
    assert stop_resp.json()["enabled"] is False
    assert stop_resp.json()["status"] == "stopped"

    busy_resp = client.post(
        "/api/agent/user_plugin/plugins/busy_plugin/toggle",
        json={"enabled": True},
        headers=_csrf_headers(json_body=True),
    )
    assert busy_resp.status_code == 409
    assert busy_resp.headers.get("X-Error-Code") == "PLUGIN_OPERATION_BUSY"
    assert busy_resp.json()["code"] == "PLUGIN_OPERATION_BUSY"
    assert called_paths == [
        "/plugin/web_search/start",
        "/plugin/web_search/stop",
        "/plugin/busy_plugin/start",
    ]


def test_toggle_toolbar_plugin_validates_payload_nekopower_csrf_and_remote_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_mock_env(monkeypatch, lambda req: httpx.Response(200, json={}), nekopower_enabled=False)
    client = _build_client()

    # Non-JSON rejected with 415 before handler
    resp_415 = client.post(
        "/api/agent/user_plugin/plugins/web_search/toggle",
        headers={"Origin": "http://127.0.0.1:48911", "X-CSRF-Token": AUTOSTART_CSRF_TOKEN},
    )
    assert resp_415.status_code == 415

    # Missing CSRF rejected with 403
    resp_403 = client.post(
        "/api/agent/user_plugin/plugins/web_search/toggle",
        json={"enabled": True},
        headers={"Origin": "http://127.0.0.1:48911"},
    )
    assert resp_403.status_code == 403

    # Non-bool enabled rejected with 400
    resp_400 = client.post(
        "/api/agent/user_plugin/plugins/web_search/toggle",
        json={"enabled": "true"},
        headers=_csrf_headers(json_body=True),
    )
    assert resp_400.status_code == 400
    assert resp_400.json()["code"] == "invalid_enabled"

    # NekoPower disabled rejected with 409
    resp_409 = client.post(
        "/api/agent/user_plugin/plugins/web_search/toggle",
        json={"enabled": True},
        headers=_csrf_headers(json_body=True),
    )
    assert resp_409.status_code == 409
    assert resp_409.json()["code"] == "nekopower_disabled"

    # Remote backend deployment short-circuits both run and toggle with 501
    monkeypatch.setenv("NEKO_ACTIVITY_TRACKER_REMOTE", "1")
    assert (
        client.post(
            "/api/agent/user_plugin/plugins/web_search/toggle",
            json={"enabled": True},
            headers=_csrf_headers(json_body=True),
        ).status_code
        == 501
    )
    assert (
        client.post(
            "/api/agent/user_plugin/plugins/lifekit/run/get_weather",
            headers=_csrf_headers(),
        ).status_code
        == 501
    )


def test_extract_run_export_summary_truncates_long_text() -> None:
    long_text = "word " * 120
    summary = toolbar_plugins.extract_run_export_summary(
        {"items": [{"type": "text", "category": "user", "text": long_text}]}
    )
    assert len(summary) <= toolbar_plugins.TOOLBAR_SUMMARY_MAX_CHARS
    assert summary.endswith("…")


def test_toolbar_identifier_validators_reject_dot_segments_and_internal_prefixes() -> None:
    assert toolbar_plugins.valid_toolbar_plugin_id("lifekit") is True
    assert toolbar_plugins.valid_toolbar_plugin_id("_forge") is False
    assert toolbar_plugins.valid_toolbar_plugin_id("..") is False
    assert toolbar_plugins.valid_toolbar_plugin_id("../etc") is False
    assert toolbar_plugins.valid_toolbar_entry_id("get_weather") is True
    assert toolbar_plugins.valid_toolbar_entry_id("..") is False
    assert toolbar_plugins.valid_toolbar_entry_id(".") is False
    assert toolbar_plugins.valid_toolbar_entry_id("bad!entry") is False


def test_nekopower_toolbar_check_fails_closed_when_active_character_unknown_or_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _BrokenConfig:
        async def aget_character_data(self):
            raise RuntimeError("config unreadable")

    _install_mock_env(
        monkeypatch,
        lambda req: httpx.Response(200, json=_sample_plugins_payload()),
        managers={"OtherChar": _DummyManager(True), "Xiao8": _DummyManager(False)},
    )
    client = _build_client()

    # Active character Xiao8 is OFF even though OtherChar is ON -> must fail closed (409)
    resp_off = client.post(
        "/api/agent/user_plugin/plugins/lifekit/run/get_weather",
        headers=_csrf_headers(),
    )
    assert resp_off.status_code == 409
    assert resp_off.json()["code"] == "nekopower_disabled"

    # Unreadable active character config must ALSO fail closed (not borrow OtherChar's True)
    monkeypatch.setattr(agent_router_module, "get_config_manager", lambda: _BrokenConfig())
    resp_broken = client.post(
        "/api/agent/user_plugin/plugins/lifekit/run/get_weather",
        headers=_csrf_headers(),
    )
    assert resp_broken.status_code == 409
    assert resp_broken.json()["code"] == "nekopower_disabled"


@pytest.mark.parametrize("failure_mode", ["connect_error", "invalid_json"])
def test_run_toolbar_plugin_entry_preserves_run_id_on_post_create_poll_error(
    monkeypatch: pytest.MonkeyPatch,
    failure_mode: str,
) -> None:
    monkeypatch.setattr(agent_router_module, "_TOOLBAR_RUN_POLL_INTERVAL_S", 0.0)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/plugins":
            return httpx.Response(200, json=_sample_plugins_payload())
        if request.method == "POST" and request.url.path == "/runs":
            return httpx.Response(200, json={"run_id": "run_created_99", "status": "queued"})
        if request.method == "GET" and request.url.path == "/runs/run_created_99":
            if failure_mode == "connect_error":
                raise httpx.ConnectError("upstream dropped mid-poll")
            return httpx.Response(200, content=b"{not-valid-json", headers={"content-type": "application/json"})
        return httpx.Response(404)

    _install_mock_env(monkeypatch, handler, nekopower_enabled=True)
    client = _build_client()
    resp = client.post(
        "/api/agent/user_plugin/plugins/lifekit/run/get_weather",
        headers=_csrf_headers(),
    )
    assert resp.status_code == 502
    body = resp.json()
    assert body["success"] is False
    assert body["run_id"] == "run_created_99"
    assert body["code"] == "run_status_unknown"
    assert body["outcome_unknown"] is True


def test_extract_run_export_summary_unwraps_trigger_plugin_ok_envelope() -> None:
    # Real RunManager export shape for ok(data={"summary": ...}, message="")
    summary = toolbar_plugins.extract_run_export_summary(
        {
            "items": [
                {
                    "type": "json",
                    "category": "system",
                    "label": "trigger_response",
                    "description": "Structured response from trigger_plugin",
                    "json": {
                        "success": True,
                        "code": 0,
                        "data": {"summary": "Tokyo 22C sunny"},
                        "message": "",
                        "error": None,
                    },
                }
            ]
        }
    )
    assert summary == "Tokyo 22C sunny"

    # Structured data without standard text keys is serialized instead of returning boilerplate
    structured = toolbar_plugins.extract_run_export_summary(
        {
            "items": [
                {
                    "type": "json",
                    "category": "system",
                    "label": "trigger_response",
                    "description": "Structured response from trigger_plugin",
                    "json": {
                        "success": True,
                        "code": 0,
                        "data": {"temp_c": 22, "city": "Tokyo"},
                        "message": "",
                        "error": None,
                    },
                }
            ]
        }
    )
    assert structured == '{"temp_c": 22, "city": "Tokyo"}'

    # Empty ok(data=None, message="") does not leak internal boilerplate string
    empty_env = toolbar_plugins.extract_run_export_summary(
        {
            "items": [
                {
                    "type": "json",
                    "category": "system",
                    "label": "trigger_response",
                    "description": "Structured response from trigger_plugin",
                    "json": {
                        "success": True,
                        "code": 0,
                        "data": None,
                        "message": "",
                        "error": None,
                    },
                }
            ]
        }
    )
    assert empty_env == ""


def test_project_toolbar_plugin_handles_infinite_priority_gracefully() -> None:
    projected = toolbar_plugins.project_toolbar_plugin(
        {
            "id": "demo",
            "name": "Demo",
            "status": "running",
            "has_panel": False,
            "entries": [
                {
                    "id": "inf_act",
                    "name": "Inf",
                    "has_required_params": False,
                    "quick_action": True,
                    "quick_action_config": {"priority": float("inf")},
                }
            ],
        }
    )
    assert projected is not None
    assert projected["quick_actions"][0]["priority"] == 0
