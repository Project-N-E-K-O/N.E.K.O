"""Unit tests for Desktop community OAuth (neko-servers-desktop PKCE)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
import httpx2 as httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

import main_routers.card_drop_router as C
import main_routers.community_oauth as O


USER_ID = "11111111-1111-4111-8111-111111111111"


@pytest.mark.asyncio
async def test_bootstrap_sends_device_hints_off_loop_and_keeps_account_preference(monkeypatch):
    requests = []
    probe_threads = []
    event_loop_thread = threading.get_ident()

    def device_hints():
        probe_threads.append(threading.get_ident())
        return {"locale": "es", "region": "ES"}

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={
            "created": False, "user": {"id": USER_ID, "recommendation_locale": "ja"},
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        monkeypatch.setattr(O.httpx, "AsyncClient", lambda **kwargs: client)
        monkeypatch.setattr(O, "community_bootstrap_locale_hints", device_hints)
        result = await O._bootstrap_session("https://community.example/", "test-access")
    finally:
        await client.aclose()

    assert len(probe_threads) == 1
    assert probe_threads[0] != event_loop_thread
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://community.example/api/auth/session/bootstrap"
    assert request.headers["Authorization"] == "Bearer test-access"
    assert json.loads(request.content) == {"locale": "es", "region": "ES"}
    assert result == {"created": False, "user": {"id": USER_ID, "recommendation_locale": "ja"}}


@pytest.mark.asyncio
async def test_bootstrap_cancelled_during_device_probe_never_sends_request(monkeypatch):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    requests = []

    def device_hints():
        loop.call_soon_threadsafe(started.set)
        try:
            if not release.wait(timeout=5):
                raise TimeoutError("test did not release the device probe")
            return {"locale": "es", "region": "ES"}
        finally:
            finished.set()

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(O.httpx, "AsyncClient", lambda **kwargs: client)
    monkeypatch.setattr(O, "community_bootstrap_locale_hints", device_hints)
    task = asyncio.create_task(O._bootstrap_session("https://community.example", "test-access"))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert requests == []
        assert client.is_closed
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert await asyncio.to_thread(finished.wait, 3)
        await client.aclose()


@pytest.fixture(autouse=True)
def isolate_deployment_environment(monkeypatch):
    """Keep deployment policy independent of the invoking shell environment."""
    for name in (
        "NEKO_BEHIND_PROXY",
        "NEKO_ACTIVITY_TRACKER_REMOTE",
        "ACTIVITY_TRACKER_REMOTE",
    ):
        monkeypatch.delenv(name, raising=False)


def _local_source_request(host: str = "127.0.0.1", headers: dict | None = None) -> SimpleNamespace:
    """Minimal request double for local access checks."""
    return SimpleNamespace(client=SimpleNamespace(host=host), headers=headers or {})


@pytest.fixture
def oauth_app(tmp_path, monkeypatch):
    auth = tmp_path / "community_auth.json"
    social = tmp_path / "social_session.json"
    pending = tmp_path / "community_oauth_pending.json"
    monkeypatch.setenv("NEKO_SOCIAL_BASE_URL", "https://community.example")
    monkeypatch.setenv("NEKO_AUTH_URL", "https://auth.example")
    monkeypatch.setenv("NEKO_SERVERS_DESKTOP_CLIENT_ID", "neko-servers-desktop-dev")
    monkeypatch.setattr(C, "_auth_path", lambda: auth)
    monkeypatch.setattr(C, "_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_legacy_social_session_path", lambda: social)
    monkeypatch.setattr(O, "_oauth_pending_path", lambda: pending)
    monkeypatch.setattr(O, "_main_server_port", lambda: 48911)
    monkeypatch.setattr(C, "_get_client_credentials", lambda: ("local-client", "local-proof"))

    app = FastAPI()
    app.include_router(C.router)
    app.include_router(O.router)
    app.include_router(O.callback_router)
    return TestClient(app, client=("127.0.0.1", 50000)), auth, social, pending


@pytest.mark.unit
def test_desktop_client_id_is_owned_here_and_rejects_plugin_market_client(monkeypatch):
    """This module owns the community PKCE client id and rejects the Market one."""
    # NEKO_AUTH_CLIENT_ID in plugin/settings.py (default neko-desktop) is the plugin market's
    # public client, registered separately from the community desktop client on neko-auth-platform. Configuring it
    # as NEKO_SERVERS_DESKTOP_CLIENT_ID sends authorization to the wrong client, so
    # fall back to the servers-desktop default rather than reusing it.
    #
    # Single source of truth: main_routers is L3 and plugin is L4; the former cannot import the latter, so do not
    # duplicate this constant in plugin/settings.py (an unused copy once existed there).
    monkeypatch.setenv("NEKO_SERVERS_DESKTOP_CLIENT_ID", "neko-desktop")
    assert O._desktop_client_id() == "neko-servers-desktop-prod"

    monkeypatch.setenv("NEKO_SERVERS_DESKTOP_CLIENT_ID", "  ")
    assert O._desktop_client_id() == "neko-servers-desktop-prod"

    monkeypatch.delenv("NEKO_SERVERS_DESKTOP_CLIENT_ID", raising=False)
    assert O._desktop_client_id() == "neko-servers-desktop-prod"

    monkeypatch.setenv("NEKO_SERVERS_DESKTOP_CLIENT_ID", "neko-servers-desktop-prod")
    assert O._desktop_client_id() == "neko-servers-desktop-prod"


@pytest.mark.unit
def test_oauth_start_returns_desktop_pkce_auth_url(oauth_app):
    client, _auth, _social, pending = oauth_app
    response = client.post("/api/card-drop/oauth/start")
    assert response.status_code == 200
    body = response.json()
    assert body["expires_in"] == O._OAUTH_PENDING_TTL_SEC
    assert body["state"]
    assert pending.exists()

    parsed = urlparse(body["auth_url"])
    assert parsed.scheme == "https"
    assert parsed.netloc == "auth.example"
    assert parsed.path == "/oauth2/auth"
    query = parse_qs(parsed.query)
    assert query["client_id"] == ["neko-servers-desktop-dev"]
    assert query["code_challenge_method"] == ["S256"]
    pending_data = json.loads(pending.read_text(encoding="utf-8"))
    expected_challenge = base64.urlsafe_b64encode(
        hashlib.sha256(pending_data["code_verifier"].encode("ascii")).digest()
    ).rstrip(b"=").decode("ascii")
    assert query["code_challenge"] == [expected_challenge]
    assert query["response_type"] == ["code"]
    assert "openid" in query["scope"][0]
    redirect_uri = query["redirect_uri"][0]
    assert "127.0.0.1" in redirect_uri
    assert redirect_uri.endswith("/oauth/callback")
    assert "neko-desktop" not in body["auth_url"]
    assert "/market/oauth/callback" not in body["auth_url"]


@pytest.mark.unit
def test_oauth_start_reuses_live_pending_pkce_attempt(oauth_app):
    client, _auth, _social, pending = oauth_app

    first = client.post("/api/card-drop/oauth/start")
    pending_before = pending.read_text(encoding="utf-8")
    second = client.post("/api/card-drop/oauth/start")

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["state"] == first.json()["state"]
    assert second.json()["auth_url"] == first.json()["auth_url"]
    assert 0 < second.json()["expires_in"] <= O._OAUTH_PENDING_TTL_SEC
    assert pending.read_text(encoding="utf-8") == pending_before


@pytest.mark.unit
async def test_oauth_start_offloads_pending_write(tmp_path, monkeypatch):
    pending = tmp_path / "community_oauth_pending.json"
    worker_threads: list[int] = []

    def write_pending(path, payload):
        worker_threads.append(threading.get_ident())
        assert path == pending
        assert payload["state"]

    monkeypatch.setattr(C, "_local_request_source_allowed", lambda _request: True)
    monkeypatch.setattr(O, "_oauth_pending_path", lambda: pending)
    monkeypatch.setattr(C, "_write_private_json", write_pending)

    event_loop_thread = threading.get_ident()
    result = await O.oauth_start_endpoint(
        SimpleNamespace(url=SimpleNamespace(port=48911), client=SimpleNamespace(host="127.0.0.1"), headers={})
    )

    assert result["auth_url"]
    assert worker_threads
    assert all(thread_id != event_loop_thread for thread_id in worker_threads)


@pytest.mark.unit
async def test_oauth_status_offloads_session_reads(monkeypatch):
    worker_threads: list[int] = []

    def load_records():
        worker_threads.append(threading.get_ident())
        return (
            {"access_token": "access", "auth_source": "oauth"},
            {"user": {"display_name": "User", "email": "user@example.com"}},
        )

    monkeypatch.setattr(C, "_local_request_source_allowed", lambda _request: True)
    monkeypatch.setattr(O, "_load_oauth_status_records", load_records)

    async def lookup_identity(_base, _access):
        return C._CloudIdentityLookup(
            C._CloudIdentity(USER_ID, "oauth", {}),
            200,
        )

    monkeypatch.setattr(C, "_lookup_cloud_identity", lookup_identity)

    event_loop_thread = threading.get_ident()
    result = await O.oauth_status_endpoint(_local_source_request())

    assert result["logged_in"] is True
    assert worker_threads
    assert all(thread_id != event_loop_thread for thread_id in worker_threads)


@pytest.mark.unit
async def test_oauth_status_omits_phone_from_public_profile(monkeypatch):
    # /oauth/status admits local processes without Origin or authentication; phone numbers must not be readable there.
    def load_records():
        return (
            {"access_token": "access", "auth_source": "oauth"},
            {
                "user": {
                    "display_name": "User",
                    "email": "user@example.com",
                    "phone": "+8613800000000",
                }
            },
        )

    monkeypatch.setattr(C, "_local_request_source_allowed", lambda _request: True)
    monkeypatch.setattr(O, "_load_oauth_status_records", load_records)

    async def lookup_identity(_base, _access):
        return C._CloudIdentityLookup(
            C._CloudIdentity(USER_ID, "oauth", {}),
            200,
        )

    monkeypatch.setattr(C, "_lookup_cloud_identity", lookup_identity)

    result = await O.oauth_status_endpoint(_local_source_request())

    assert result["logged_in"] is True
    assert result["user"] == {"display_name": "User", "email": "user@example.com"}


@pytest.mark.unit
async def test_oauth_status_reports_session_paths_when_signed_out(monkeypatch, tmp_path):
    # The host can provide NEKO_USER_DATA_DIR only when starting the backend itself; attached backends persist credentials under
    # their own inferred root. Even before login, report the actual file so the host knows where to await writes.
    session_file = tmp_path / "social_session.json"
    monkeypatch.setattr(C, "_local_request_source_allowed", lambda _request: True)
    monkeypatch.setattr(C, "_social_session_paths", lambda: [session_file])

    async def resolve_not_logged_in():
        return {"logged_in": False, "snapshot": {}, "auth": {}}

    monkeypatch.setattr(O, "resolve_saved_oauth_status", resolve_not_logged_in)

    result = await O.oauth_status_endpoint(_local_source_request())

    assert result["logged_in"] is False
    assert result["session_path"] == str(session_file)
    assert result["session_paths"] == [str(session_file)]


@pytest.mark.unit
async def test_oauth_status_reports_legacy_path_holding_the_credentials(monkeypatch, tmp_path):
    # Backend reads allow fallback: override is the write target, but valid credentials may exist only in the old directory. Reporting only override
    # makes the host watch an empty file, reproducing backend-logged-in/UI-logged-out divergence.
    override = tmp_path / "roaming" / "social_session.json"
    legacy = tmp_path / "local" / "social_session.json"
    monkeypatch.setattr(C, "_local_request_source_allowed", lambda _request: True)
    monkeypatch.setattr(C, "_social_session_paths", lambda: [override, legacy])

    async def resolve_logged_in():
        return {
            "logged_in": True,
            "snapshot": {"auth_source": "oauth", "local_user_id": USER_ID},
            "auth": {"user": {"email": "user@example.com"}},
        }

    monkeypatch.setattr(O, "resolve_saved_oauth_status", resolve_logged_in)

    result = await O.oauth_status_endpoint(_local_source_request())

    assert result["logged_in"] is True
    assert result["session_path"] == str(override)
    assert result["session_paths"] == [str(override), str(legacy)]


@pytest.mark.unit
async def test_oauth_status_rejects_remote_peer_before_reading_identity(monkeypatch, tmp_path):
    # _local_request_source_allowed() admits native clients without Origin or Sec-Fetch-Site; remote Docker
    # requests forwarded by nginx look exactly like that, so never expose container filesystem paths in that case.
    session_file = tmp_path / "social_session.json"
    monkeypatch.setattr(C, "_local_request_source_allowed", lambda _request: True)
    monkeypatch.setattr(C, "_social_session_paths", lambda: [session_file])

    async def unexpected_resolution():
        pytest.fail("Remote requests must not read account identity")

    monkeypatch.setattr(O, "resolve_saved_oauth_status", unexpected_resolution)
    remote = await O.oauth_status_endpoint(_local_source_request("172.19.0.4"))
    assert remote.status_code == 403
    assert json.loads(remote.body) == {"detail": "loopback_only"}

    # The ::ffff: IPv4-mapped prefix and localhost still count as local.
    assert O._loopback_request_source(_local_source_request("::ffff:127.0.0.1")) is True
    assert O._loopback_request_source(_local_source_request("localhost")) is True
    assert O._loopback_request_source(_local_source_request("10.0.0.5")) is False
    assert O._loopback_request_source(SimpleNamespace(client=None, headers={})) is False


@pytest.mark.unit
@pytest.mark.parametrize("headers", [
    {"X-Forwarded-For": "127.0.0.1"},
    {"X-Real-IP": "127.0.0.1"},
    {"Forwarded": "for=127.0.0.1;proto=http"},
])
def test_desktop_account_queries_keep_forwarding_header_compatibility(
    oauth_app, monkeypatch, headers,
):
    """A desktop debugging proxy must not break account display or path discovery."""
    client, _auth, social, _pending = oauth_app
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
    from utils.deployment import uvicorn_proxy_options

    client = TestClient(
        ProxyHeadersMiddleware(client.app, trusted_hosts=uvicorn_proxy_options()["forwarded_allow_ips"]),
        client=("127.0.0.1", 50000),
    )

    async def logged_in():
        return {
            "logged_in": True,
            "snapshot": {"auth_source": "oauth", "local_user_id": USER_ID},
            "auth": {"user": {"email": "owner@example.com", "display_name": "Owner"}},
        }

    monkeypatch.setattr(O, "resolve_saved_oauth_status", logged_in)
    for route in ("/api/card-drop/oauth/status", "/api/card-drop/auth-status"):
        response = client.get(route, headers=headers)
        assert response.status_code == 200
        assert response.json()["logged_in"] is True
        assert response.json()["user"]["email"] == "owner@example.com"
        if route.endswith("/oauth/status"):
            assert response.json()["session_path"] == str(social)


@pytest.mark.unit
def test_remote_browser_metadata_cannot_authorize_desktop_account_response(oauth_app, monkeypatch):
    """Same-origin metadata and loopback-looking XFF are not an instance credential."""
    client, _auth, _social, _pending = oauth_app
    # Reuse real HTTP routing and source checks, rather than patching the guard.
    remote_client = TestClient(client.app, client=("203.0.113.9", 50000))

    async def forbidden_read():
        pytest.fail("Rejected remote requests must not read or refresh account state")

    monkeypatch.setattr(O, "resolve_saved_oauth_status", forbidden_read)
    monkeypatch.setattr(O, "_desktop_session_paths_for_host", lambda: pytest.fail("No path disclosure"))
    response = remote_client.get("/api/card-drop/oauth/status", headers={
        "Sec-Fetch-Site": "same-origin",
        "X-Forwarded-For": "127.0.0.1",
        "X-Real-IP": "127.0.0.1",
        "Forwarded": "for=127.0.0.1",
    })
    assert response.status_code == 403
    assert response.json() == {"detail": "loopback_only"}


@pytest.mark.unit
@pytest.mark.parametrize("chain", ["203.0.113.9", "203.0.113.9, 127.0.0.1"])
def test_desktop_http_tunnel_cannot_read_account_or_session_paths(oauth_app, monkeypatch, chain):
    """A trusted local proxy must preserve its external client's access boundary."""
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
    from utils.deployment import uvicorn_proxy_options

    client, _auth, _social, _pending = oauth_app
    tunnel_client = TestClient(
        ProxyHeadersMiddleware(client.app, trusted_hosts=uvicorn_proxy_options()["forwarded_allow_ips"]),
        client=("127.0.0.1", 50000),
    )

    async def forbidden_read():
        pytest.fail("Tunnel must not read or refresh the desktop account")

    monkeypatch.setattr(O, "resolve_saved_oauth_status", forbidden_read)
    monkeypatch.setattr(O, "_desktop_session_paths_for_host", lambda: pytest.fail("No path disclosure"))
    response = tunnel_client.get("/api/card-drop/oauth/status", headers={"X-Forwarded-For": chain})
    assert response.status_code == 403
    assert response.json() == {"detail": "loopback_only"}


@pytest.mark.unit
async def test_oauth_status_proxy_deployment_rejects_even_headerless_loopback(monkeypatch, tmp_path):
    monkeypatch.setenv("NEKO_BEHIND_PROXY", "true")
    session_file = tmp_path / "social_session.json"
    monkeypatch.setattr(C, "_local_request_source_allowed", lambda _request: True)
    monkeypatch.setattr(C, "_social_session_paths", lambda: [session_file])

    async def resolve_not_logged_in():
        return {"logged_in": False, "snapshot": {}, "auth": {}}

    monkeypatch.setattr(O, "resolve_saved_oauth_status", resolve_not_logged_in)

    for spoofed in (
        {},
        {"cf-connecting-ip": "203.0.113.9"},
        {"x-forwarded-for": "127.0.0.1"},
        {"x-forwarded-for": "127.0.0.1, 203.0.113.9"},
        {"x-real-ip": "127.0.0.1"},
        {"forwarded": "for=127.0.0.1"},
    ):
        request = _local_source_request("127.0.0.1", spoofed)
        assert O._loopback_request_source(request) is False, spoofed
        result = await O.oauth_status_endpoint(request)
        assert result.status_code == 403, spoofed

    # Desktop mode trusts the peer even when a local proxy adds headers.
    monkeypatch.delenv("NEKO_BEHIND_PROXY")
    direct = await O.oauth_status_endpoint(_local_source_request("127.0.0.1", {"x-forwarded-for": "127.0.0.1"}))
    assert direct["session_path"] == str(session_file)


@pytest.mark.unit
def test_desktop_session_paths_absolutize_and_empty_when_unresolvable(monkeypatch, tmp_path):
    monkeypatch.setattr(C, "_social_session_paths", lambda: [])
    assert O._desktop_session_paths_for_host() == ("", [])

    def unresolvable_paths():
        raise RuntimeError("Cannot resolve home directory")

    monkeypatch.setattr(C, "_social_session_paths", unresolvable_paths)
    assert O._desktop_session_paths_for_host() == ("", [])

    # If memory_dir is relative, absolutize it exactly as backend open() does; the host ignores nonabsolute paths.
    monkeypatch.setattr(C, "_social_session_paths", lambda: [Path("relative/social_session.json")])
    primary, paths = O._desktop_session_paths_for_host()
    assert os.path.isabs(primary)
    assert paths == [primary]
    assert primary.endswith(os.path.join("relative", "social_session.json"))


@pytest.mark.unit
async def test_oauth_status_survives_path_discovery_failure(monkeypatch):
    def unresolvable_paths():
        raise RuntimeError("Cannot resolve home directory")

    async def resolve_logged_in():
        return {
            "logged_in": True,
            "snapshot": {"auth_source": "oauth", "local_user_id": USER_ID},
            "auth": {"user": {"email": "user@example.com"}},
        }

    monkeypatch.setattr(C, "_local_request_source_allowed", lambda _request: True)
    monkeypatch.setattr(C, "_social_session_paths", unresolvable_paths)
    monkeypatch.setattr(O, "resolve_saved_oauth_status", resolve_logged_in)
    result = await O.oauth_status_endpoint(_local_source_request())
    assert result["logged_in"] is True
    assert result["user"]["email"] == "user@example.com"
    assert result["session_path"] == ""
    assert result["session_paths"] == []


@pytest.mark.unit
async def test_oauth_status_invalid_override_uses_legacy_for_reads_and_paths(monkeypatch, tmp_path):
    legacy = tmp_path / "social_session.json"
    original_expanduser = Path.expanduser

    def expanduser(path):
        if str(path).startswith("~neko_nonexistent_user_3289"):
            raise RuntimeError("Cannot resolve home directory")
        return original_expanduser(path)

    # Windows expands nonexistent users lexically; reproduce the POSIX failure.
    monkeypatch.setattr(Path, "expanduser", expanduser)
    monkeypatch.setenv("NEKO_USER_DATA_DIR", "~neko_nonexistent_user_3289/session")
    monkeypatch.setattr(C, "_legacy_social_session_path", lambda: legacy)
    monkeypatch.setattr(C, "_auth_path", lambda: tmp_path / "community_auth.json")
    monkeypatch.setattr(C, "_local_request_source_allowed", lambda _request: True)
    warnings = []
    monkeypatch.setattr(C, "_session_path_expand_warning_emitted", False)
    monkeypatch.setattr(C.logger, "warning", lambda message: warnings.append(message))
    assert C._social_session_path() == legacy
    assert warnings == ["card_drop: cannot expand NEKO_USER_DATA_DIR; using legacy session path"]
    assert C._social_session_paths() == [legacy]
    assert len(warnings) == 1
    result = await O.oauth_status_endpoint(_local_source_request())
    assert result["logged_in"] is False
    assert result["session_path"] == str(legacy)
    assert result["session_paths"] == [str(legacy)]


@pytest.mark.unit
def test_persisted_user_profile_masks_phone_and_public_profile_never_has_it():
    # Callback-persisted community_auth.json is plaintext with other local readers; store only masked phone numbers,
    # used by desktop settings when no email exists. The locally routed public version never includes phone numbers.
    raw = {"username": "User", "email": None, "phone_number": " +8613800000000 "}
    assert "phone" not in O._public_user_profile(raw, USER_ID)
    profile = O._persisted_user_profile(raw, USER_ID)

    assert profile == {
        "id": USER_ID,
        "display_name": "User",
        "email": None,
        "phone": "+86138****0000",
    }
    assert "+8613800000000" not in json.dumps(profile)

    spaced = {"username": "User", "email": None, "phone": "+86 138-0000-0000"}
    assert "phone" not in O._public_user_profile(spaced, USER_ID)
    spaced_profile = O._persisted_user_profile(spaced, USER_ID)
    assert spaced_profile["phone"] == "+86138****0000"
    dumped = json.dumps(spaced_profile)
    assert "+86 138-0000-0000" not in dumped
    assert "8613800000000" not in dumped


@pytest.mark.unit
@pytest.mark.parametrize(
    ("raw", "masked"),
    [
        ("13800000000", "138****0000"),
        ("1234567", "****67"),
        ("+86 138 0000 0000", "+86138****0000"),
        ("138-0000-0000", "138****0000"),
        ("+86-138-0000-0000", "+86138****0000"),
    ],
)
def test_mask_phone_hides_the_middle_digits(raw, masked):
    assert O._mask_phone(raw) == masked


@pytest.mark.unit
@pytest.mark.parametrize("bad", ["---", "", "   ", "+--"])
def test_phone_without_digits_is_treated_as_missing(bad):
    assert O._mask_phone(bad) is None
    profile = O._persisted_user_profile({"username": "User", "phone": bad}, USER_ID)
    assert "phone" not in profile


@pytest.mark.unit
async def test_oauth_status_refreshes_rejected_access_token(tmp_path, monkeypatch):
    social = tmp_path / "social_session.json"
    social.write_text(
        json.dumps(
            {
                "baseUrl": "https://community.example",
                "token": "expired-access",
                "refresh_token": "refresh-token",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(C, "_social_session_path", lambda: social)
    old_snapshot = {
        "base_url": "https://community.example",
        "access_token": "expired-access",
        "refresh_token": "refresh-token",
        "local_user_id": USER_ID,
        "auth_source": "oauth",
        "auth_public_url": "https://auth.example",
        "client_id": "desktop-client",
    }
    refreshed_snapshot = {
        **old_snapshot,
        "access_token": "fresh-access",
        "refresh_token": "rotated-refresh",
    }
    current = {
        "snapshot": old_snapshot,
        "auth": {"access_token": "expired-access"},
    }

    async def rejected_identity(_base, _access):
        return C._CloudIdentityLookup(None, 401, "rejected")

    async def refresh_token(**kwargs):
        assert kwargs == {
            "refresh_token": "refresh-token",
            "client_id": "desktop-client",
            "auth_public_url": "https://auth.example",
        }
        return "ok", {
            "access_token": "fresh-access",
            "refresh_token": "rotated-refresh",
        }

    saved: list[tuple[dict, str, str]] = []

    def persist(expected, access, refresh):
        saved.append((expected, access, refresh))
        current["snapshot"] = refreshed_snapshot
        current["auth"] = {"access_token": access}
        return True

    monkeypatch.setattr(
        O, "_load_oauth_status_records", lambda: (current["snapshot"], current["auth"])
    )
    monkeypatch.setattr(C, "_lookup_cloud_identity", rejected_identity)
    monkeypatch.setattr(O, "_refresh_oauth_token", refresh_token)
    monkeypatch.setattr(O, "_persist_refreshed_oauth_tokens", persist)

    status = await O.resolve_saved_oauth_status()

    assert status["logged_in"] is True
    assert status["snapshot"]["access_token"] == "fresh-access"
    assert saved == [(old_snapshot, "fresh-access", "rotated-refresh")]


@pytest.mark.unit
async def test_oauth_status_serializes_concurrent_rotating_refreshes(tmp_path, monkeypatch):
    social = tmp_path / "social_session.json"
    social.write_text(
        json.dumps(
            {
                "baseUrl": "https://community.example",
                "token": "expired-access",
                "refresh_token": "refresh-token",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(C, "_social_session_path", lambda: social)
    old_snapshot = {
        "base_url": "https://community.example",
        "access_token": "expired-access",
        "refresh_token": "refresh-token",
        "local_user_id": USER_ID,
        "auth_source": "oauth",
        "auth_public_url": "https://auth.example",
        "client_id": "desktop-client",
    }
    refreshed_snapshot = {
        **old_snapshot,
        "access_token": "fresh-access",
        "refresh_token": "rotated-refresh",
    }
    current = {
        "snapshot": old_snapshot,
        "auth": {"access_token": "expired-access"},
    }
    refresh_calls = 0

    def load_records():
        return current["snapshot"], current["auth"]

    async def lookup_identity(_base, access):
        await asyncio.sleep(0)
        if access == "fresh-access":
            return C._CloudIdentityLookup(
                C._CloudIdentity(USER_ID, "oauth", {}),
                200,
            )
        return C._CloudIdentityLookup(None, 401, "rejected")

    async def refresh_token(**_kwargs):
        nonlocal refresh_calls
        refresh_calls += 1
        await asyncio.sleep(0)
        return "ok", {
            "access_token": "fresh-access",
            "refresh_token": "rotated-refresh",
        }

    def persist(_expected, _access, _refresh):
        current["snapshot"] = refreshed_snapshot
        current["auth"] = {"access_token": "fresh-access"}
        return True

    monkeypatch.setattr(O, "_load_oauth_status_records", load_records)
    monkeypatch.setattr(C, "_lookup_cloud_identity", lookup_identity)
    monkeypatch.setattr(O, "_refresh_oauth_token", refresh_token)
    monkeypatch.setattr(O, "_persist_refreshed_oauth_tokens", persist)

    first, second = await asyncio.gather(
        O.resolve_saved_oauth_status(),
        O.resolve_saved_oauth_status(),
    )

    assert first["logged_in"] is True
    assert second["logged_in"] is True
    assert refresh_calls == 1


@pytest.mark.unit
async def test_oauth_status_reuses_validation_after_first_waiter_is_cancelled(monkeypatch):
    started = asyncio.Event()
    second_keyed = asyncio.Event()
    release = asyncio.Event()
    calls = 0
    key_calls = 0

    async def resolve_status(*, _records=None):
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return {"logged_in": True, "snapshot": {"access_token": "ok"}, "auth": {}}

    monkeypatch.setattr(O, "_oauth_status_tasks", {})
    monkeypatch.setattr(
        O,
        "_load_oauth_status_records",
        lambda: ({"access_token": "ok"}, {}),
    )

    def records_key(_snapshot, _auth):
        nonlocal key_calls
        key_calls += 1
        if key_calls == 2:
            second_keyed.set()
        return "same-credentials"

    monkeypatch.setattr(O, "_oauth_status_records_key", records_key)
    monkeypatch.setattr(O, "_resolve_saved_oauth_status", resolve_status)

    first = asyncio.create_task(O.resolve_saved_oauth_status())
    await started.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    second = asyncio.create_task(O.resolve_saved_oauth_status())
    await second_keyed.wait()
    assert calls == 1
    release.set()

    status = await second
    assert status["logged_in"] is True
    assert calls == 1


@pytest.mark.unit
async def test_oauth_status_does_not_reuse_validation_after_credentials_change(
    monkeypatch,
):
    old_started = asyncio.Event()
    release_old = asyncio.Event()
    current = {"records": ({"access_token": "old"}, {"user": {"display_name": "Old"}})}
    calls: list[str | None] = []

    async def resolve_status(*, _records=None):
        snapshot, auth = _records
        access_token = snapshot.get("access_token") if snapshot else None
        calls.append(access_token)
        if access_token == "old":
            old_started.set()
            await release_old.wait()
        return {
            "logged_in": bool(snapshot),
            "snapshot": snapshot,
            "auth": auth,
        }

    monkeypatch.setattr(O, "_oauth_status_tasks", {})
    monkeypatch.setattr(O, "_load_oauth_status_records", lambda: current["records"])
    monkeypatch.setattr(O, "_resolve_saved_oauth_status", resolve_status)

    old_request = asyncio.create_task(O.resolve_saved_oauth_status())
    await old_started.wait()
    current["records"] = (None, {})

    logged_out = await O.resolve_saved_oauth_status()
    assert logged_out["logged_in"] is False
    assert calls == ["old", None]

    release_old.set()
    old_result = await old_request
    assert old_result["snapshot"]["access_token"] == "old"


@pytest.mark.unit
async def test_oauth_status_coalesces_while_the_auth_mirror_trails_a_refresh(
    monkeypatch,
):
    """A read landing between the refresh's two writes must join the same task."""
    started = asyncio.Event()
    second_keyed = asyncio.Event()
    release = asyncio.Event()
    snapshot = {"access_token": "old", "refresh_token": "old-refresh"}
    current = {
        "records": (
            snapshot,
            {
                "access_token": "old",
                "refresh_token": "old-refresh",
                "session_generation": 1,
                "user": {"display_name": "Same"},
            },
        )
    }
    calls: list[str | None] = []

    async def resolve_status(*, _records=None):
        record_snapshot, record_auth = _records
        calls.append(record_snapshot.get("access_token") if record_snapshot else None)
        started.set()
        await release.wait()
        return {"logged_in": True, "snapshot": record_snapshot, "auth": record_auth}

    real_records_key = O._oauth_status_records_key
    key_calls = 0

    def records_key(snapshot_arg, auth_arg):
        nonlocal key_calls
        key_calls += 1
        if key_calls == 2:
            second_keyed.set()
        return real_records_key(snapshot_arg, auth_arg)

    monkeypatch.setattr(O, "_oauth_status_tasks", {})
    monkeypatch.setattr(O, "_load_oauth_status_records", lambda: current["records"])
    monkeypatch.setattr(O, "_oauth_status_records_key", records_key)
    monkeypatch.setattr(O, "_resolve_saved_oauth_status", resolve_status)

    first = asyncio.create_task(O.resolve_saved_oauth_status())
    await started.wait()
    # The in-flight refresh already rewrote the auth mirror; the authoritative
    # session file is still the one this task is resolving.
    current["records"] = (
        snapshot,
        {
            "access_token": "rotated",
            "refresh_token": "rotated-refresh",
            "session_generation": 2,
            "user": {"display_name": "Same"},
        },
    )
    second = asyncio.create_task(O.resolve_saved_oauth_status())
    await second_keyed.wait()
    assert calls == ["old"]

    release.set()
    assert (await first)["logged_in"] is True
    assert (await second)["logged_in"] is True
    assert calls == ["old"]


@pytest.mark.unit
async def test_oauth_status_does_not_reuse_validation_after_mirror_identity_change(
    monkeypatch,
):
    """A different account in the mirror still forces its own validation."""
    started = asyncio.Event()
    release = asyncio.Event()
    snapshot = {"access_token": "old", "refresh_token": "old-refresh"}
    current = {
        "records": (snapshot, {"user": {"display_name": "Old"}}),
    }
    calls: list[object] = []

    async def resolve_status(*, _records=None):
        record_snapshot, record_auth = _records
        calls.append(record_auth.get("user"))
        if len(calls) == 1:
            started.set()
            await release.wait()
        return {"logged_in": True, "snapshot": record_snapshot, "auth": record_auth}

    monkeypatch.setattr(O, "_oauth_status_tasks", {})
    monkeypatch.setattr(O, "_load_oauth_status_records", lambda: current["records"])
    monkeypatch.setattr(O, "_resolve_saved_oauth_status", resolve_status)

    first = asyncio.create_task(O.resolve_saved_oauth_status())
    await started.wait()
    current["records"] = (snapshot, {"user": {"display_name": "New"}})

    # A shared task would park this call behind the still-blocked first one,
    # so bound the wait instead of hanging the suite on a regression.
    switched = await asyncio.wait_for(O.resolve_saved_oauth_status(), timeout=5)
    assert switched["auth"]["user"] == {"display_name": "New"}
    assert calls == [{"display_name": "Old"}, {"display_name": "New"}]

    release.set()
    assert (await first)["auth"]["user"] == {"display_name": "Old"}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("status_code", "payload", "expected_outcome"),
    [
        (408, {"error": "invalid_grant"}, "unavailable"),
        (425, {"error": "temporarily_unavailable"}, "unavailable"),
        (429, {"error": "invalid_grant"}, "unavailable"),
        (400, {"error": "temporarily_unavailable"}, "unavailable"),
        (400, {"error": "invalid_grant"}, "rejected"),
    ],
)
async def test_oauth_refresh_rejects_only_definitive_invalid_grant(
    monkeypatch,
    status_code,
    payload,
    expected_outcome,
):
    class FakeResponse:
        def json(self):
            return payload

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *_args, **_kwargs):
            response = FakeResponse()
            response.status_code = status_code
            return response

    monkeypatch.setattr(O.httpx, "AsyncClient", FakeAsyncClient)

    outcome, response_payload = await O._refresh_oauth_token(
        refresh_token="refresh-token",
        client_id="desktop-client",
        auth_public_url="https://auth.example",
    )

    assert outcome == expected_outcome
    assert response_payload == (payload if expected_outcome == "rejected" else None)


@pytest.mark.unit
async def test_oauth_status_clears_only_rejected_unrefreshable_snapshot(monkeypatch):
    snapshot = {
        "base_url": "https://community.example",
        "access_token": "expired-access",
        "refresh_token": None,
        "local_user_id": USER_ID,
        "auth_source": "oauth",
    }

    async def rejected_identity(_base, _access):
        return C._CloudIdentityLookup(None, 401, "rejected")

    cleared: list[dict] = []
    monkeypatch.setattr(
        O,
        "_load_oauth_status_records",
        lambda: (snapshot, {"access_token": "expired-access"}),
    )
    monkeypatch.setattr(C, "_lookup_cloud_identity", rejected_identity)
    monkeypatch.setattr(
        O,
        "_clear_rejected_oauth_snapshot",
        lambda expected: cleared.append(expected) or True,
    )

    status = await O.resolve_saved_oauth_status()

    assert status["logged_in"] is False
    assert cleared == [snapshot]


@pytest.mark.unit
async def test_oauth_status_reports_rejected_snapshot_when_cleanup_fails(monkeypatch):
    snapshot = {
        "base_url": "https://community.example",
        "access_token": "expired-access",
        "refresh_token": None,
        "local_user_id": USER_ID,
        "auth_source": "oauth",
    }
    auth = {"access_token": "expired-access"}

    async def rejected_identity(_base, _access):
        return C._CloudIdentityLookup(None, 401, "rejected")

    monkeypatch.setattr(O, "_load_oauth_status_records", lambda: (snapshot, auth))
    monkeypatch.setattr(C, "_lookup_cloud_identity", rejected_identity)
    monkeypatch.setattr(O, "_clear_rejected_oauth_snapshot", lambda _expected: False)

    status = await O.resolve_saved_oauth_status()

    assert status == {
        "logged_in": False,
        "snapshot": snapshot,
        "auth": auth,
        "rejected": True,
    }


@pytest.mark.unit
@pytest.mark.parametrize("replace_social", [False, True])
async def test_oauth_status_resolves_login_preserved_by_rejected_cleanup(
    oauth_app, monkeypatch, replace_social,
):
    _client, auth, social, _pending = oauth_app
    auth.write_text(json.dumps({"access_token": "rejected-token"}), encoding="utf-8")
    social.write_text(json.dumps({"token": "rejected-token"}), encoding="utf-8")
    new_auth = {
        "access_token": "new-login-token",
        "local_user_id": USER_ID,
        "auth_source": "oauth",
    }
    validated = []

    async def lookup_identity(_base, access):
        validated.append(access)
        if access == "rejected-token":
            # A login may have written only the auth mirror when the older
            # authoritative session's cloud validation comes back rejected.
            assert C._save_auth(new_auth)
            if replace_social:
                assert C._save_social_session(
                    "https://community.example", "new-login-token", None,
                    local_user_id=USER_ID, auth_source="oauth",
                )
            return C._CloudIdentityLookup(None, 401, "rejected")
        assert access == "new-login-token"
        return C._CloudIdentityLookup(C._CloudIdentity(USER_ID, "oauth", {}), 200)

    # Keep real file reads and cleanup: their successful conditional deletion
    # is precisely what used to bypass revalidation of the surviving login.
    monkeypatch.setattr(C, "_lookup_cloud_identity", lookup_identity)
    status = await O.resolve_saved_oauth_status()

    assert status["logged_in"] is True
    assert status["snapshot"]["access_token"] == "new-login-token"
    assert status["auth"] == new_auth
    assert validated == ["rejected-token", "new-login-token"]
    assert json.loads(auth.read_text(encoding="utf-8")) == new_auth


@pytest.mark.unit
async def test_oauth_logout_offloads_local_file_operations(monkeypatch):
    worker_threads: list[int] = []

    def record(value):
        def operation(*_args, **_kwargs):
            worker_threads.append(threading.get_ident())
            return value

        return operation

    async def no_revoke(**_kwargs):
        return None

    monkeypatch.setattr(C, "_local_request_source_allowed", lambda _request: True)
    monkeypatch.setattr(
        O,
        "_load_oauth_logout_records",
        record(({"access_token": "access"}, {}, {})),
    )
    monkeypatch.setattr(O, "_revoke_tokens_best_effort", no_revoke)
    monkeypatch.setattr(O, "_unlink_pending", record(None))
    monkeypatch.setattr(C, "_clear_auth", record(True))

    event_loop_thread = threading.get_ident()
    result = await O.oauth_logout_endpoint(_local_source_request())

    assert result == {"ok": True}
    assert len(worker_threads) == 3
    assert all(thread_id != event_loop_thread for thread_id in worker_threads)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("snapshot_url", "auth_url", "social_url", "expected_url"),
    [
        (
            "https://snapshot-auth.example/",
            "https://auth-mirror.example",
            "https://social-auth.example",
            "https://snapshot-auth.example",
        ),
        (
            "",
            "https://auth-mirror.example/",
            "https://social-auth.example",
            "https://auth-mirror.example",
        ),
        (
            "",
            "",
            "https://social-auth.example/",
            "https://social-auth.example",
        ),
        ("", "", "", "https://current-auth.example"),
    ],
)
async def test_oauth_logout_revokes_against_saved_issuer(
    monkeypatch,
    snapshot_url,
    auth_url,
    social_url,
    expected_url,
):
    revoked: list[dict] = []

    async def capture_revoke(**kwargs):
        revoked.append(kwargs)

    monkeypatch.setattr(C, "_local_request_source_allowed", lambda _request: True)
    monkeypatch.setattr(
        O,
        "_load_oauth_logout_records",
        lambda: (
            {
                "access_token": "access",
                "refresh_token": "refresh",
                "auth_public_url": snapshot_url,
            },
            {
                "client_id": "desktop-client",
                "auth_public_url": auth_url,
            },
            {"auth_public_url": social_url},
        ),
    )
    monkeypatch.setattr(O, "_auth_public_url", lambda: "https://current-auth.example")
    monkeypatch.setattr(O, "_revoke_tokens_best_effort", capture_revoke)
    monkeypatch.setattr(O, "_unlink_pending", lambda: None)
    monkeypatch.setattr(C, "_clear_auth", lambda: True)

    result = await O.oauth_logout_endpoint(_local_source_request())

    assert result == {"ok": True}
    assert revoked == [
        {
            "access_token": "access",
            "refresh_token": "refresh",
            "client_id": "desktop-client",
            "auth_public_url": expected_url,
        }
    ]


@pytest.mark.unit
def test_oauth_callback_rejects_bad_state(oauth_app):
    client, _auth, _social, pending = oauth_app
    start = client.post("/api/card-drop/oauth/start")
    assert start.status_code == 200
    assert pending.exists()

    response = client.get(
        "/oauth/callback",
        params={"code": "auth-code", "state": "not-the-real-state"},
    )
    assert response.status_code == 400
    assert "state" in response.text.lower() or "校验" in response.text
    assert pending.exists()


@pytest.mark.unit
@pytest.mark.parametrize(
    "callback_path",
    ["/oauth/callback", "/api/card-drop/oauth/callback"],
)
def test_oauth_callback_access_denied_returns_html_and_clears_pending(
    oauth_app, callback_path
):
    client, _auth, _social, pending = oauth_app
    start = client.post("/api/card-drop/oauth/start")
    assert start.status_code == 200

    response = client.get(
        callback_path,
        params={"error": "access_denied", "state": start.json()["state"]},
    )

    assert response.status_code == 400
    assert response.headers["content-type"].startswith("text/html")
    assert "登录已取消" in response.text
    assert not pending.exists()


@pytest.mark.unit
def test_oauth_logout_reports_local_credential_clear_failure(oauth_app, monkeypatch):
    client, _auth, _social, pending = oauth_app
    pending.write_text("{}", encoding="utf-8")

    async def no_revoke(**_kwargs):
        return None

    monkeypatch.setattr(O, "_revoke_tokens_best_effort", no_revoke)
    monkeypatch.setattr(C, "_clear_auth", lambda: False)

    response = client.post("/api/card-drop/oauth/logout")

    assert response.status_code == 500
    assert response.json() == {"detail": "local_clear_failed"}
    assert not pending.exists()


@pytest.mark.unit
def test_oauth_callback_success_persists_social_session(oauth_app, monkeypatch):
    client, auth, social, pending = oauth_app
    start = client.post("/api/card-drop/oauth/start")
    assert start.status_code == 200
    state = start.json()["state"]

    class _FakeResponse:
        def __init__(self, status_code: int, payload: dict | None = None):
            self.status_code = status_code
            self._payload = payload or {}

        def json(self):
            return self._payload

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, **kwargs):
            if url.endswith("/oauth2/token"):
                data = kwargs.get("data") or {}
                assert data["grant_type"] == "authorization_code"
                assert data["client_id"] == "neko-servers-desktop-dev"
                assert data["code"] == "auth-code"
                assert data["code_verifier"]
                assert "127.0.0.1" in data["redirect_uri"]
                assert data["redirect_uri"].endswith("/oauth/callback")
                return _FakeResponse(
                    200,
                    {
                        "access_token": "platform-access",
                        "refresh_token": "platform-refresh",
                        "expires_in": 3600,
                    },
                )
            if url.endswith("/api/auth/session/bootstrap"):
                headers = kwargs.get("headers") or {}
                assert headers.get("Authorization") == "Bearer platform-access"
                return _FakeResponse(
                    200,
                    {
                        "created": True,
                        "user": {
                            "id": USER_ID,
                            "display_name": "OAuth User",
                            "email": "oauth@example.com",
                            "auth_source": "oauth",
                        },
                    },
                )
            if url.endswith("/api/auth/bind-client/challenge"):
                return _FakeResponse(
                    200,
                    {"binding_challenge": "C" * 43, "expires_in": 120},
                )
            if url.endswith("/api/clients/bind-approval"):
                return _FakeResponse(204)
            if url.endswith("/api/auth/bind-client"):
                return _FakeResponse(200, {"client_id": "local-client"})
            raise AssertionError(f"unexpected POST {url}")

    monkeypatch.setattr(O.httpx, "AsyncClient", _FakeAsyncClient)

    response = client.get(
        "/oauth/callback",
        params={"code": "auth-code", "state": state},
    )
    assert response.status_code == 200
    assert "社区登录已完成" in response.text
    assert not pending.exists()

    saved_social = json.loads(social.read_text(encoding="utf-8"))
    assert saved_social["schema_version"] == 2
    assert saved_social["token"] == "platform-access"
    assert saved_social["access_token"] == "platform-access"
    assert saved_social["refresh_token"] == "platform-refresh"
    assert saved_social["auth_source"] == "oauth"
    assert saved_social["auth_public_url"] == "https://auth.example"
    assert saved_social["client_id"] == "neko-servers-desktop-dev"
    assert saved_social["local_user_id"] == USER_ID
    assert saved_social["baseUrl"] == "https://community.example"

    saved_auth = json.loads(auth.read_text(encoding="utf-8"))
    assert saved_auth["auth_source"] == "oauth"
    assert saved_auth["client_id"] == "neko-servers-desktop-dev"
    assert saved_auth["local_user_id"] == USER_ID
    assert saved_auth["bind"]["bound"] is True


@pytest.mark.unit
async def test_oauth_callback_offloads_credential_writes(tmp_path, monkeypatch):
    pending = tmp_path / "community_oauth_pending.json"
    monkeypatch.setattr(O, "_oauth_pending_path", lambda: pending)
    monkeypatch.setattr(C, "_auth_path", lambda: tmp_path / "community_auth.json")
    monkeypatch.setattr(C, "_social_session_path", lambda: tmp_path / "social_session.json")
    pending.write_text(
        json.dumps(
            {
                "state": "expected-state",
                "code_verifier": "verifier",
                "redirect_uri": "http://127.0.0.1:48911/oauth/callback",
                "client_id": "neko-servers-desktop-dev",
                "auth_public_url": "https://auth.example",
                "expires_at": time.time() + 60,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(C, "_social_base_url", lambda: "https://community.example")

    async def fake_exchange(**_kwargs):
        return {"access_token": "access", "refresh_token": "refresh"}

    async def fake_bootstrap(_social_base, _access_token):
        return {"user": {"id": USER_ID}}

    async def fake_bind(_social_base, _access_token):
        return {"bound": True, "error": None}

    worker_threads = []

    def load_pending():
        worker_threads.append(threading.get_ident())
        return pending, json.loads(pending.read_text(encoding="utf-8"))

    def unlink_pending(*_args):
        worker_threads.append(threading.get_ident())
        pending.unlink(missing_ok=True)

    def save_auth(_payload):
        worker_threads.append(threading.get_ident())
        return True

    def save_social(*_args, **_kwargs):
        worker_threads.append(threading.get_ident())
        return True

    monkeypatch.setattr(O, "_exchange_oauth_code", fake_exchange)
    monkeypatch.setattr(O, "_bootstrap_session", fake_bootstrap)
    monkeypatch.setattr(O, "_oauth_guest_bind", fake_bind)
    monkeypatch.setattr(O, "_load_oauth_pending", load_pending)
    monkeypatch.setattr(O, "_unlink_pending", unlink_pending)
    # Both records are written inside one social-session lock scope, so the
    # callback now goes through the unlocked writers.
    monkeypatch.setattr(C, "_save_auth_unlocked", save_auth)
    monkeypatch.setattr(C, "_save_social_session_unlocked", save_social)

    event_loop_thread = threading.get_ident()
    response = await O._handle_oauth_callback("auth-code", "expected-state")

    assert response.status_code == 200
    # Read pending twice (initial check and before credential writes to detect a newer /oauth/start), write both credentials, then delete pending.
    assert len(worker_threads) == 5
    assert all(thread_id != event_loop_thread for thread_id in worker_threads)


@pytest.mark.unit
@pytest.mark.parametrize("with_existing_session", [False, True])
async def test_oauth_callback_rolls_back_partial_credential_write(
    tmp_path,
    monkeypatch,
    with_existing_session,
):
    auth = tmp_path / "community_auth.json"
    social = tmp_path / "social_session.json"
    pending = tmp_path / "community_oauth_pending.json"
    old_auth = {"access_token": "old-access", "local_user_id": USER_ID}
    old_social = {
        "token": "old-access",
        "access_token": "old-access",
        "local_user_id": USER_ID,
        "auth_source": "oauth",
    }
    if with_existing_session:
        auth.write_text(json.dumps(old_auth), encoding="utf-8")
        social.write_text(json.dumps(old_social), encoding="utf-8")
    pending.write_text(
        json.dumps(
            {
                "state": "expected-state",
                "code_verifier": "verifier",
                "redirect_uri": "http://127.0.0.1:48911/oauth/callback",
                "client_id": "neko-servers-desktop-dev",
                "auth_public_url": "https://auth.example",
                "expires_at": time.time() + 60,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(O, "_oauth_pending_path", lambda: pending)
    monkeypatch.setattr(C, "_auth_path", lambda: auth)
    monkeypatch.setattr(C, "_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_social_base_url", lambda: "https://community.example")

    async def fake_exchange(**_kwargs):
        return {"access_token": "new-access", "refresh_token": "new-refresh"}

    async def fake_bootstrap(_social_base, _access_token):
        return {"user": {"id": USER_ID}}

    async def fake_bind(_social_base, _access_token):
        return {"bound": True, "error": None}

    def save_auth(payload):
        C._write_private_json(auth, payload)
        return True

    monkeypatch.setattr(O, "_exchange_oauth_code", fake_exchange)
    monkeypatch.setattr(O, "_bootstrap_session", fake_bootstrap)
    monkeypatch.setattr(O, "_oauth_guest_bind", fake_bind)
    monkeypatch.setattr(C, "_save_auth_unlocked", save_auth)
    monkeypatch.setattr(C, "_save_social_session_unlocked", lambda *_args, **_kwargs: False)

    response = await O._handle_oauth_callback("auth-code", "expected-state")

    assert response.status_code == 400
    assert not pending.exists()
    if with_existing_session:
        assert json.loads(auth.read_text(encoding="utf-8")) == old_auth
        assert json.loads(social.read_text(encoding="utf-8")) == old_social
    else:
        assert not auth.exists()
        assert not social.exists()


@pytest.mark.unit
def test_persist_oauth_credentials_rolls_back_the_tokens_seen_under_the_lock(
    tmp_path,
    monkeypatch,
):
    """A refresh committing before the lock owns the tokens; do not roll it back."""
    auth = tmp_path / "community_auth.json"
    social = tmp_path / "social_session.json"
    auth.write_text(
        json.dumps({"access_token": "old-access", "refresh_token": "old-refresh"}),
        encoding="utf-8",
    )
    social.write_text(
        json.dumps(
            {
                "token": "old-access",
                "access_token": "old-access",
                "refresh_token": "old-refresh",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(C, "_auth_path", lambda: auth)
    monkeypatch.setattr(C, "_social_session_path", lambda: social)

    real_lock = C._social_session_lock

    @contextmanager
    def rotating_lock(path):
        with real_lock(path):
            auth.write_text(
                json.dumps(
                    {
                        "access_token": "rotated-access",
                        "refresh_token": "rotated-refresh",
                    }
                ),
                encoding="utf-8",
            )
            social.write_text(
                json.dumps(
                    {
                        "token": "rotated-access",
                        "access_token": "rotated-access",
                        "refresh_token": "rotated-refresh",
                        "local_user_id": USER_ID,
                        "auth_source": "oauth",
                    }
                ),
                encoding="utf-8",
            )
            yield

    monkeypatch.setattr(C, "_social_session_lock", rotating_lock)
    monkeypatch.setattr(C, "_save_social_session_unlocked", lambda *_args, **_kwargs: False)

    saved = O._persist_oauth_credentials(
        {"access_token": "new-access", "refresh_token": "new-refresh"},
        social_base="https://community.example",
        access_token="new-access",
        refresh_token="new-refresh",
        local_user_id=USER_ID,
        auth_public_url="https://auth.example",
        client_id="neko-servers-desktop-dev",
    )

    assert saved is False
    # Restoring the pre-refresh snapshot would reinstate a consumed refresh
    # token and the next refresh would die with invalid_grant.
    assert json.loads(auth.read_text(encoding="utf-8"))["refresh_token"] == "rotated-refresh"
    assert json.loads(social.read_text(encoding="utf-8"))["refresh_token"] == "rotated-refresh"


@pytest.mark.unit
def test_persist_oauth_credentials_leaves_an_untouched_social_file_alone(
    tmp_path,
    monkeypatch,
):
    """Rollback must not rewrite (and risk destroying) the social file it never modified."""
    auth = tmp_path / "community_auth.json"
    social = tmp_path / "social_session.json"
    old_auth = {"access_token": "old-access", "refresh_token": "old-refresh"}
    old_social = {
        "token": "old-access",
        "access_token": "old-access",
        "local_user_id": USER_ID,
        "auth_source": "oauth",
    }
    auth.write_text(json.dumps(old_auth), encoding="utf-8")
    social.write_text(json.dumps(old_social), encoding="utf-8")
    monkeypatch.setattr(C, "_auth_path", lambda: auth)
    monkeypatch.setattr(C, "_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_legacy_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_save_auth_unlocked", lambda *_args, **_kwargs: False)

    social_writes = []
    real_write = C._write_private_json

    def write_private_json(path, data):
        if path == social:
            social_writes.append(data)
            raise OSError("rollback must not rewrite the untouched social file")
        real_write(path, data)

    monkeypatch.setattr(C, "_write_private_json", write_private_json)
    cleared = []
    monkeypatch.setattr(C, "_clear_auth", lambda: cleared.append(True) or True)

    saved = O._persist_oauth_credentials(
        {"access_token": "new-access", "refresh_token": "new-refresh"},
        social_base="https://community.example",
        access_token="new-access",
        refresh_token="new-refresh",
        local_user_id=USER_ID,
        auth_public_url="https://auth.example",
        client_id="neko-servers-desktop-dev",
    )

    assert saved is False
    assert social_writes == []
    # A failed save leaves the old session byte-identical; rewriting it could
    # fail too and make _clear_auth() delete a still-usable login.
    assert cleared == []
    assert json.loads(social.read_text(encoding="utf-8")) == old_social
    assert json.loads(auth.read_text(encoding="utf-8")) == old_auth


@pytest.mark.unit
def test_persist_oauth_credentials_clears_credentials_when_rollback_fails(
    tmp_path,
    monkeypatch,
):
    auth = tmp_path / "community_auth.json"
    social = tmp_path / "social_session.json"
    old_auth = {"access_token": "old-access", "refresh_token": "old-refresh"}
    auth.write_text(json.dumps(old_auth), encoding="utf-8")
    social.write_text(
        json.dumps(
            {
                "token": "old-access",
                "access_token": "old-access",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(C, "_auth_path", lambda: auth)
    monkeypatch.setattr(C, "_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_legacy_social_session_path", lambda: social)

    real_write = C._write_private_json

    def write_private_json(path, data):
        if path == auth and data == old_auth:
            raise OSError("restore failed")
        real_write(path, data)

    monkeypatch.setattr(C, "_write_private_json", write_private_json)
    monkeypatch.setattr(C, "_save_social_session_unlocked", lambda *_args, **_kwargs: False)

    saved = O._persist_oauth_credentials(
        {"access_token": "new-access", "refresh_token": "new-refresh"},
        social_base="https://community.example",
        access_token="new-access",
        refresh_token="new-refresh",
        local_user_id=USER_ID,
        auth_public_url="https://auth.example",
        client_id="neko-servers-desktop-dev",
    )

    assert saved is False
    # A new auth record left beside the old session reads as an active login.
    assert not auth.exists()
    assert not social.exists()


@pytest.mark.unit
@pytest.mark.parametrize("challenge_payload", [ValueError("invalid json"), []])
async def test_oauth_guest_bind_treats_malformed_challenge_as_best_effort(
    monkeypatch,
    challenge_payload,
):
    class _FakeResponse:
        status_code = 200

        def json(self):
            if isinstance(challenge_payload, Exception):
                raise challenge_payload
            return challenge_payload

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, **kwargs):
            assert url.endswith("/api/auth/bind-client/challenge")
            return _FakeResponse()

    worker_threads: list[int] = []

    def load_client_credentials():
        worker_threads.append(threading.get_ident())
        return "local-client", "local-proof"

    monkeypatch.setattr(O.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr(C, "_get_client_credentials", load_client_credentials)

    event_loop_thread = threading.get_ident()
    bind = await O._oauth_guest_bind("https://community.example", "platform-access")

    assert bind == {"bound": False, "error": "invalid_client_binding_challenge"}
    assert worker_threads
    assert all(thread_id != event_loop_thread for thread_id in worker_threads)


@pytest.mark.unit
@pytest.mark.parametrize(
    "adopt_status,adopt_detail,expected_bind",
    [
        (200, None, {"bound": True, "error": None}),
        (409, "legacy_client_rebind_required", {"bound": False, "error": "legacy_client_rebind_required"}),
        (409, "client_already_bound_to_other_user", {"bound": False, "error": "client_already_bound_to_other_user"}),
    ],
)
async def test_oauth_guest_bind_adopts_proof_for_legacy_client(
    monkeypatch,
    adopt_status,
    adopt_detail,
    expected_bind,
):
    requests: list[httpx.Request] = []
    proof_stored = False

    def handle(request):
        nonlocal proof_stored
        requests.append(request)
        path = request.url.path
        if path == "/api/auth/bind-client/challenge":
            return httpx.Response(200, json={"binding_challenge": "C" * 43})
        if path == "/api/clients/bind-approval":
            if proof_stored:
                return httpx.Response(204)
            return httpx.Response(403, json={"detail": "legacy_client_rebind_required"})
        if path == "/api/clients/adopt-proof":
            if adopt_status < 400:
                proof_stored = True
                return httpx.Response(adopt_status, json={"client_id": "local-client"})
            return httpx.Response(adopt_status, json={"detail": adopt_detail})
        if path == "/api/auth/bind-client":
            return httpx.Response(200, json={"client_id": "local-client"})
        raise AssertionError(f"unexpected {request.method} {request.url}")

    async def unexpected_register(*_args, **_kwargs):
        raise AssertionError("legacy rows must not trigger a forced re-register")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        monkeypatch.setattr(O.httpx, "AsyncClient", lambda **kwargs: client)
        monkeypatch.setattr(C, "_get_client_credentials", lambda: ("local-client", "P" * 43))
        monkeypatch.setattr(
            O.client_registration, "ensure_client_registered", unexpected_register
        )
        bind = await O._oauth_guest_bind("https://community.example", "platform-access")
    finally:
        await client.aclose()

    assert bind == expected_bind
    adopt = [r for r in requests if r.url.path == "/api/clients/adopt-proof"]
    assert len(adopt) == 1
    assert adopt[0].headers["Authorization"] == "Bearer platform-access"
    assert json.loads(adopt[0].content) == {"client_id": "local-client", "client_proof": "P" * 43}
    approvals = [r for r in requests if r.url.path == "/api/clients/bind-approval"]
    assert len(approvals) == (2 if adopt_status < 400 else 1)
    assert all(json.loads(r.content)["client_proof"] == "P" * 43 for r in approvals)
    assert any(r.url.path == "/api/auth/bind-client" for r in requests) is (adopt_status < 400)


@pytest.mark.unit
async def test_oauth_guest_bind_keeps_legacy_code_when_adopt_proof_times_out(monkeypatch):
    requests: list[httpx.Request] = []

    def handle(request):
        requests.append(request)
        path = request.url.path
        if path == "/api/auth/bind-client/challenge":
            return httpx.Response(200, json={"binding_challenge": "C" * 43})
        if path == "/api/clients/bind-approval":
            return httpx.Response(403, json={"detail": "legacy_client_rebind_required"})
        if path == "/api/clients/adopt-proof":
            raise httpx.ReadTimeout("timed out", request=request)
        raise AssertionError(f"unexpected {request.method} {request.url}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        monkeypatch.setattr(O.httpx, "AsyncClient", lambda **kwargs: client)
        monkeypatch.setattr(C, "_get_client_credentials", lambda: ("local-client", "P" * 43))
        bind = await O._oauth_guest_bind("https://community.example", "platform-access")
    finally:
        await client.aclose()

    assert bind == {"bound": False, "error": "legacy_client_rebind_required"}
    assert [r.url.path for r in requests].count("/api/clients/bind-approval") == 1
    assert not any(r.url.path == "/api/auth/bind-client" for r in requests)


@pytest.mark.unit
async def test_oauth_guest_bind_refuses_plaintext_proof_transport(monkeypatch):
    class _NoNetwork:
        def __init__(self, *args, **kwargs):
            raise AssertionError("client_proof must not leave over plaintext HTTP")

    monkeypatch.setattr(O.httpx, "AsyncClient", _NoNetwork)
    monkeypatch.setattr(C, "_get_client_credentials", lambda: ("local-client", "P" * 43))

    bind = await O._oauth_guest_bind("http://community.example", "platform-access")

    assert bind == {"bound": False, "error": "insecure_transport"}


@pytest.mark.unit
async def test_oauth_guest_bind_does_not_adopt_proof_on_proof_mismatch(monkeypatch):
    requests: list[httpx.Request] = []

    def handle(request):
        requests.append(request)
        path = request.url.path
        if path == "/api/auth/bind-client/challenge":
            return httpx.Response(200, json={"binding_challenge": "C" * 43})
        if path == "/api/clients/bind-approval":
            return httpx.Response(403, json={"detail": "invalid_client_proof"})
        raise AssertionError(f"unexpected {request.method} {request.url}")

    async def failed_register(*_args, **_kwargs):
        return False

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    try:
        monkeypatch.setattr(O.httpx, "AsyncClient", lambda **kwargs: client)
        monkeypatch.setattr(C, "_get_client_credentials", lambda: ("local-client", "P" * 43))
        monkeypatch.setattr(O.client_registration, "ensure_client_registered", failed_register)
        bind = await O._oauth_guest_bind("https://community.example", "platform-access")
    finally:
        await client.aclose()

    assert bind == {"bound": False, "error": "invalid_client_proof"}
    assert not any(r.url.path == "/api/clients/adopt-proof" for r in requests)


@pytest.mark.unit
async def test_oauth_callback_explains_legacy_client_without_proof(tmp_path, monkeypatch):
    pending = tmp_path / "community_oauth_pending.json"
    monkeypatch.setattr(O, "_oauth_pending_path", lambda: pending)
    monkeypatch.setattr(C, "_auth_path", lambda: tmp_path / "community_auth.json")
    monkeypatch.setattr(C, "_social_session_path", lambda: tmp_path / "social_session.json")
    pending.write_text(
        json.dumps(
            {
                "state": "expected-state",
                "code_verifier": "verifier",
                "redirect_uri": "http://127.0.0.1:48911/oauth/callback",
                "client_id": "neko-servers-desktop-dev",
                "auth_public_url": "https://auth.example",
                "expires_at": time.time() + 60,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(C, "_social_base_url", lambda: "https://community.example")

    async def fake_exchange(**_kwargs):
        return {"access_token": "access", "refresh_token": "refresh"}

    async def fake_bootstrap(_social_base, _access_token):
        return {"user": {"id": USER_ID}}

    async def fake_bind(_social_base, _access_token):
        return {"bound": False, "error": "legacy_client_rebind_required"}

    monkeypatch.setattr(O, "_exchange_oauth_code", fake_exchange)
    monkeypatch.setattr(O, "_bootstrap_session", fake_bootstrap)
    monkeypatch.setattr(O, "_oauth_guest_bind", fake_bind)
    monkeypatch.setattr(C, "_save_auth_unlocked", lambda _payload: True)
    monkeypatch.setattr(C, "_save_social_session_unlocked", lambda *_args, **_kwargs: True)

    response = await O._handle_oauth_callback("auth-code", "expected-state")

    assert response.status_code == 200
    text = response.body.decode("utf-8")
    assert "云端还没有这台旧设备的证明记录" in text
    assert "联系管理员" in text


@pytest.mark.unit
def test_legacy_login_returns_410(oauth_app):
    client, _auth, _social, _pending = oauth_app
    response = client.post(
        "/api/card-drop/login",
        json={"email": "a@example.com", "password": "secret"},
    )
    assert response.status_code == 410
    assert response.json() == {"detail": "legacy_community_login_removed"}


@pytest.mark.unit
def test_rejected_snapshot_cleanup_fences_a_bind_repair(oauth_app, monkeypatch):
    """A bind repair starting as cleanup releases its lock cannot revive auth."""
    from concurrent.futures import ThreadPoolExecutor

    _client, auth, social, _pending = oauth_app
    auth.write_text(json.dumps({"access_token": "rejected-token"}), encoding="utf-8")
    social.write_text(json.dumps({"token": "rejected-token"}), encoding="utf-8")
    cleanup_unlocked = threading.Event()
    continue_cleanup = threading.Event()
    repair_read = threading.Event()
    continue_repair = threading.Event()
    worker_ids = {}
    real_lock = C._social_session_lock
    real_read = C._read_json_dict

    @contextmanager
    def pause_after_cleanup_unlock(path):
        with real_lock(path):
            yield
        if threading.get_ident() == worker_ids.get("cleanup"):
            cleanup_unlocked.set()
            assert continue_cleanup.wait(5)

    def pause_after_repair_read(path):
        data = real_read(path)
        if path == auth and threading.get_ident() == worker_ids.get("repair"):
            repair_read.set()
            assert continue_repair.wait(5)
        return data

    def clear_rejected():
        worker_ids["cleanup"] = threading.get_ident()
        return O._clear_rejected_oauth_snapshot({"access_token": "rejected-token"})

    def repair_bind():
        worker_ids["repair"] = threading.get_ident()
        C._persist_repaired_bind("rejected-token", {"bound": True})

    monkeypatch.setattr(C, "_social_session_lock", pause_after_cleanup_unlock)
    monkeypatch.setattr(C, "_read_json_dict", pause_after_repair_read)
    with ThreadPoolExecutor(max_workers=2) as pool:
        cleanup = pool.submit(clear_rejected)
        try:
            assert cleanup_unlocked.wait(5)
            repair = pool.submit(repair_bind)
            assert repair_read.wait(5)
            continue_cleanup.set()
            assert cleanup.result(timeout=5)
        finally:
            continue_cleanup.set()
            continue_repair.set()
        repair.result(timeout=5)

    cleared_social = json.loads(social.read_text(encoding="utf-8"))
    assert cleared_social["session_invalidated"] is True
    assert cleared_social["token"] == ""
    assert cleared_social["access_token"] == ""
    assert cleared_social["refresh_token"] == ""
    assert cleared_social["local_user_id"] == ""
    assert cleared_social["session_generation"] == 1
    assert C._desktop_session_snapshot() is None
    assert not auth.exists()


@pytest.mark.unit
@pytest.mark.parametrize("current_token", ["rejected-token", "new-login-token"])
def test_rejected_snapshot_cleanup_checks_both_session_paths(
    oauth_app, monkeypatch, current_token,
):
    _client, auth, social, _pending = oauth_app
    legacy = social.with_name("legacy_social_session.json")
    monkeypatch.setattr(C, "_legacy_social_session_path", lambda: legacy)
    auth.write_text(json.dumps({"access_token": current_token}), encoding="utf-8")
    social.write_text(json.dumps({"token": current_token}), encoding="utf-8")
    legacy.write_text(json.dumps({"token": "rejected-token"}), encoding="utf-8")

    assert O._clear_rejected_oauth_snapshot({"access_token": "rejected-token"})

    assert not legacy.exists()
    if current_token == "rejected-token":
        assert not auth.exists()
        cleared_social = json.loads(social.read_text(encoding="utf-8"))
        assert cleared_social["session_invalidated"] is True
        assert cleared_social["token"] == ""
        assert cleared_social["access_token"] == ""
        assert cleared_social["refresh_token"] == ""
        assert cleared_social["local_user_id"] == ""
        assert cleared_social["session_generation"] == 1
        assert C._desktop_session_snapshot() is None
    else:
        assert json.loads(auth.read_text(encoding="utf-8"))["access_token"] == current_token
        assert json.loads(social.read_text(encoding="utf-8"))["token"] == current_token


@pytest.mark.unit
def test_status_session_saved_is_the_utils_predicate_reexported():
    """chat_sync reads utils.community_session; router attribute consumers must see the same rule."""
    from utils import community_session

    assert O.status_session_saved is community_session.status_session_saved
    assert O.status_session_saved({"snapshot": {"access_token": "t"}}) is True
    assert O.status_session_saved({"snapshot": {"access_token": "t"}, "rejected": True}) is False
    assert O.status_session_saved({"snapshot": None}) is False


@pytest.mark.unit
async def test_oauth_status_refresh_lock_skips_hydra_when_sibling_already_rotated(
    oauth_app, monkeypatch,
):
    """Waiting on ``.refresh.lock`` adopts Electron's rotated token instead of replaying the spent one."""
    _client, _auth, social, _pending = oauth_app
    social.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "baseUrl": "https://community.example",
                "token": "expired-access",
                "access_token": "expired-access",
                "refresh_token": "spent-refresh",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "auth_public_url": "https://auth.example",
                "client_id": "desktop-client",
                "session_generation": 1,
            }
        ),
        encoding="utf-8",
    )
    lock_path = Path(f"{social}.refresh.lock")
    lock_path.write_text(
        json.dumps({"token": "electron:1", "created_at": time.time()}),
        encoding="utf-8",
    )
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_POLL_SEC", 0.01)

    refresh_calls = 0

    async def lookup_identity(_base, access):
        if access == "electron-fresh-access":
            return C._CloudIdentityLookup(C._CloudIdentity(USER_ID, "oauth", {}), 200)
        return C._CloudIdentityLookup(None, 401, "rejected")

    async def refresh_token(**_kwargs):
        nonlocal refresh_calls
        refresh_calls += 1
        return "rejected", {"error": "invalid_grant"}

    monkeypatch.setattr(C, "_lookup_cloud_identity", lookup_identity)
    monkeypatch.setattr(O, "_refresh_oauth_token", refresh_token)

    async def sibling_rotates_and_unlocks():
        await asyncio.sleep(0.04)
        social.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "baseUrl": "https://community.example",
                    "token": "electron-fresh-access",
                    "access_token": "electron-fresh-access",
                    "refresh_token": "electron-rotated-refresh",
                    "local_user_id": USER_ID,
                    "auth_source": "oauth",
                    "auth_public_url": "https://auth.example",
                    "client_id": "desktop-client",
                    "session_generation": 2,
                }
            ),
            encoding="utf-8",
        )
        lock_path.unlink(missing_ok=True)

    sibling = asyncio.create_task(sibling_rotates_and_unlocks())
    try:
        status = await asyncio.wait_for(O.resolve_saved_oauth_status(), timeout=5)
    finally:
        await sibling

    assert status["logged_in"] is True
    assert status["snapshot"]["access_token"] == "electron-fresh-access"
    assert refresh_calls == 0
    assert not lock_path.exists()


@pytest.mark.unit
async def test_oauth_status_refresh_lock_skips_hydra_when_sibling_cleared_session(
    oauth_app, monkeypatch,
):
    """If a sibling process cleared the session while holding ``.refresh.lock``, never replay refresh."""
    _client, _auth, social, _pending = oauth_app
    social.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "baseUrl": "https://community.example",
                "token": "expired-access",
                "access_token": "expired-access",
                "refresh_token": "spent-refresh",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "auth_public_url": "https://auth.example",
                "client_id": "desktop-client",
                "session_generation": 1,
            }
        ),
        encoding="utf-8",
    )
    lock_path = Path(f"{social}.refresh.lock")
    lock_path.write_text(
        json.dumps({"token": "electron:2", "created_at": time.time()}),
        encoding="utf-8",
    )
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_POLL_SEC", 0.01)

    refresh_calls = 0

    async def lookup_identity(_base, _access):
        return C._CloudIdentityLookup(None, 401, "rejected")

    async def refresh_token(**_kwargs):
        nonlocal refresh_calls
        refresh_calls += 1
        return "rejected", {"error": "invalid_grant"}

    monkeypatch.setattr(C, "_lookup_cloud_identity", lookup_identity)
    monkeypatch.setattr(O, "_refresh_oauth_token", refresh_token)

    async def sibling_clears_and_unlocks():
        await asyncio.sleep(0.04)
        social.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "baseUrl": "https://community.example",
                    "token": "",
                    "access_token": "",
                    "refresh_token": "",
                    "local_user_id": "",
                    "auth_source": "oauth",
                    "session_invalidated": True,
                    "session_generation": 2,
                }
            ),
            encoding="utf-8",
        )
        lock_path.unlink(missing_ok=True)

    sibling = asyncio.create_task(sibling_clears_and_unlocks())
    try:
        status = await asyncio.wait_for(O.resolve_saved_oauth_status(), timeout=5)
    finally:
        await sibling

    assert status["logged_in"] is False
    assert status["snapshot"] is None
    assert refresh_calls == 0
    assert not lock_path.exists()


@pytest.mark.unit
async def test_oauth_status_refresh_lock_held_across_exchange_and_reclaims_stale(
    oauth_app, monkeypatch,
):
    """``.refresh.lock`` reclaims stale locks, stays held across HTTP + CAS persist, and cleans up."""
    _client, _auth, social, _pending = oauth_app
    social.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "baseUrl": "https://community.example",
                "token": "expired-access",
                "access_token": "expired-access",
                "refresh_token": "refresh-1",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "auth_public_url": "https://auth.example",
                "client_id": "desktop-client",
                "session_generation": 1,
            }
        ),
        encoding="utf-8",
    )
    lock_path = Path(f"{social}.refresh.lock")
    lock_path.write_text(
        json.dumps({"token": "crashed:999", "created_at": time.time() - 120}),
        encoding="utf-8",
    )
    stale_time = time.time() - 60
    os.utime(lock_path, (stale_time, stale_time))

    observed_lock_during_http = False
    observed_lock_during_persist = False
    real_persist = O._persist_refreshed_oauth_tokens

    async def lookup_identity(_base, _access):
        return C._CloudIdentityLookup(None, 401, "rejected")

    async def refresh_token(**_kwargs):
        nonlocal observed_lock_during_http
        observed_lock_during_http = lock_path.exists()
        return "ok", {
            "access_token": "fresh-access",
            "refresh_token": "refresh-2",
        }

    def wrapped_persist(expected, access, refresh):
        nonlocal observed_lock_during_persist
        observed_lock_during_persist = lock_path.exists()
        return real_persist(expected, access, refresh)

    monkeypatch.setattr(C, "_lookup_cloud_identity", lookup_identity)
    monkeypatch.setattr(O, "_refresh_oauth_token", refresh_token)
    monkeypatch.setattr(O, "_persist_refreshed_oauth_tokens", wrapped_persist)

    status = await O.resolve_saved_oauth_status()

    assert status["logged_in"] is True
    assert status["snapshot"]["access_token"] == "fresh-access"
    assert observed_lock_during_http is True
    assert observed_lock_during_persist is True
    assert not lock_path.exists()


@pytest.mark.unit
def test_rejected_snapshot_cleanup_clears_native_delegates(oauth_app):
    """Clearing a rejected session stamps session_invalidated and purges in-memory delegates."""
    _client, auth, social, _pending = oauth_app
    auth.write_text(json.dumps({"access_token": "rejected-token"}), encoding="utf-8")
    social.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "baseUrl": "https://community.example",
                "token": "rejected-token",
                "access_token": "rejected-token",
                "refresh_token": "rejected-refresh",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "session_generation": 3,
            }
        ),
        encoding="utf-8",
    )
    snapshot = {
        "base_url": "https://community.example",
        "access_token": "rejected-token",
        "local_user_id": USER_ID,
        "auth_source": "oauth",
    }
    delegate = C._issue_native_delegate(
        local_user_id=USER_ID,
        audience="https://community.example",
        session_fingerprint=C._desktop_session_fingerprint(snapshot),
        account_fingerprint=C._delegate_account_fingerprint(snapshot),
    )
    assert C._native_delegate_entry(delegate) is not None

    assert O._clear_rejected_oauth_snapshot({"access_token": "rejected-token"}) is True
    assert C._native_delegate_entry(delegate) is None
    assert not auth.exists()
    cleared_social = json.loads(social.read_text(encoding="utf-8"))
    assert cleared_social == {
        "schema_version": C._SOCIAL_SESSION_SCHEMA_VERSION,
        "baseUrl": "https://community.example",
        "token": "",
        "access_token": "",
        "refresh_token": "",
        "local_user_id": "",
        "auth_source": "oauth",
        "session_invalidated": True,
        "session_generation": 4,
    }
    assert C._desktop_session_snapshot() is None


@pytest.mark.unit
def test_rejected_snapshot_cleanup_continues_when_primary_write_fails(oauth_app, monkeypatch):
    """If stamping primary social_session.json raises OSError, still clean other copies & delegates and return False."""
    _client, auth, social, _pending = oauth_app
    legacy = social.with_name("legacy_social_session.json")
    monkeypatch.setattr(C, "_legacy_social_session_path", lambda: legacy)
    auth.write_text(json.dumps({"access_token": "rejected-token"}), encoding="utf-8")
    social.write_text(json.dumps({"token": "rejected-token"}), encoding="utf-8")
    legacy.write_text(json.dumps({"token": "rejected-token"}), encoding="utf-8")
    snapshot = {
        "base_url": "https://community.example",
        "access_token": "rejected-token",
        "local_user_id": USER_ID,
        "auth_source": "oauth",
    }
    delegate = C._issue_native_delegate(
        local_user_id=USER_ID,
        audience="https://community.example",
        session_fingerprint=C._desktop_session_fingerprint(snapshot),
        account_fingerprint=C._delegate_account_fingerprint(snapshot),
    )
    real_write = C._write_private_json

    def fail_primary_write(path, data):
        if path == social:
            raise OSError("disk full")
        return real_write(path, data)

    monkeypatch.setattr(C, "_write_private_json", fail_primary_write)

    assert O._clear_rejected_oauth_snapshot({"access_token": "rejected-token"}) is False
    # Must not delete primary as fallback (would look like explicit logout to NEKO-PC).
    assert social.exists()
    assert json.loads(social.read_text(encoding="utf-8"))["token"] == "rejected-token"
    assert not auth.exists()
    assert not legacy.exists()
    assert C._native_delegate_entry(delegate) is None


@pytest.mark.unit
def test_rejected_legacy_cleanup_preserves_newer_primary_login_delegates(oauth_app, monkeypatch):
    """Cleaning up a stale legacy file must not clear delegates issued for a newer primary login."""
    _client, auth, social, _pending = oauth_app
    legacy = social.with_name("legacy_social_session.json")
    monkeypatch.setattr(C, "_legacy_social_session_path", lambda: legacy)
    auth.write_text(
        json.dumps(
            {
                "access_token": "new-login-token",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "login_epoch": "epoch-new",
            }
        ),
        encoding="utf-8",
    )
    social.write_text(
        json.dumps(
            {
                "baseUrl": "https://community.example",
                "token": "new-login-token",
                "access_token": "new-login-token",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "login_epoch": "epoch-new",
            }
        ),
        encoding="utf-8",
    )
    legacy.write_text(json.dumps({"token": "stale-rejected-token"}), encoding="utf-8")
    new_snapshot = C._desktop_session_snapshot()
    delegate = C._issue_native_delegate(
        local_user_id=USER_ID,
        audience="https://community.example",
        session_fingerprint=C._desktop_session_fingerprint(new_snapshot),
        account_fingerprint=C._delegate_account_fingerprint(new_snapshot),
    )

    assert O._clear_rejected_oauth_snapshot({"access_token": "stale-rejected-token"}) is True
    assert not legacy.exists()
    assert json.loads(social.read_text(encoding="utf-8"))["token"] == "new-login-token"
    assert C._native_delegate_entry(delegate) is not None


@pytest.mark.unit
def test_oauth_callback_relogin_revokes_previous_delegate_and_rotates_login_epoch(
    oauth_app, monkeypatch,
):
    """Completing a fresh /oauth/callback login for the same user clears old delegates and rotates login_epoch."""
    client, _auth, social, _pending = oauth_app
    token_counter = {"n": 0}

    class _FakeResponse:
        def __init__(self, status_code: int, payload: dict | None = None):
            self.status_code = status_code
            self._payload = payload or {}

        def json(self):
            return self._payload

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, **kwargs):
            if url.endswith("/oauth2/token"):
                token_counter["n"] += 1
                idx = token_counter["n"]
                return _FakeResponse(
                    200,
                    {
                        "access_token": f"platform-access-{idx}",
                        "refresh_token": f"platform-refresh-{idx}",
                        "expires_in": 3600,
                    },
                )
            if url.endswith("/api/auth/session/bootstrap"):
                return _FakeResponse(
                    200,
                    {
                        "created": False,
                        "user": {
                            "id": USER_ID,
                            "display_name": "OAuth User",
                            "email": "oauth@example.com",
                            "auth_source": "oauth",
                        },
                    },
                )
            if url.endswith("/api/auth/bind-client/challenge"):
                return _FakeResponse(200, {"binding_challenge": "C" * 43, "expires_in": 120})
            if url.endswith("/api/clients/bind-approval"):
                return _FakeResponse(204)
            if url.endswith("/api/auth/bind-client"):
                return _FakeResponse(200, {"client_id": "local-client"})
            raise AssertionError(f"unexpected POST {url}")

    monkeypatch.setattr(O.httpx, "AsyncClient", _FakeAsyncClient)

    start1 = client.post("/api/card-drop/oauth/start")
    assert start1.status_code == 200
    cb1 = client.get("/oauth/callback", params={"code": "code-1", "state": start1.json()["state"]})
    assert cb1.status_code == 200
    first_social = json.loads(social.read_text(encoding="utf-8"))
    first_epoch = first_social.get("login_epoch")
    assert first_epoch
    first_snapshot = C._desktop_session_snapshot()
    first_delegate = C._issue_native_delegate(
        local_user_id=USER_ID,
        audience="https://community.example",
        session_fingerprint=C._desktop_session_fingerprint(first_snapshot),
        account_fingerprint=C._delegate_account_fingerprint(first_snapshot),
    )
    assert C._native_delegate_entry(first_delegate) is not None

    # Same user completes a fresh OAuth login via /oauth/callback.
    start2 = client.post("/api/card-drop/oauth/start")
    assert start2.status_code == 200
    cb2 = client.get("/oauth/callback", params={"code": "code-2", "state": start2.json()["state"]})
    assert cb2.status_code == 200
    second_social = json.loads(social.read_text(encoding="utf-8"))
    second_epoch = second_social.get("login_epoch")
    assert second_epoch and second_epoch != first_epoch
    assert C._native_delegate_entry(first_delegate) is None
    assert C._delegate_account_fingerprint(first_snapshot) != C._delegate_account_fingerprint(
        C._desktop_session_snapshot()
    )


@pytest.mark.unit
async def test_refresh_lock_reclaim_yields_when_competing_reclaimer_replaces_lock(
    tmp_path, monkeypatch,
):
    """After reclaiming a stale lock, yielding during verify preserves a competing holder's lock."""
    social = tmp_path / "social_session.json"
    lock_path = Path(f"{social}.refresh.lock")
    lock_path.write_text(json.dumps({"token": "crashed:1", "created_at": 1}), encoding="utf-8")
    stale_time = time.time() - 60
    os.utime(lock_path, (stale_time, stale_time))

    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC", 0.05)
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_POLL_SEC", 0.01)
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_TIMEOUT_SEC", 0.2)

    replaced = asyncio.Event()
    real_sleep = asyncio.sleep

    async def inject_competitor_during_verify(delay):
        await real_sleep(delay)
        if not replaced.is_set() and delay == 0.05:
            # Simulate a competing waiter replacing our reclaimed lock during verify window.
            lock_path.write_text(
                json.dumps({"token": "competitor:99", "created_at": time.time()}),
                encoding="utf-8",
            )
            replaced.set()

    monkeypatch.setattr(C.asyncio, "sleep", inject_competitor_during_verify)

    with pytest.raises(TimeoutError):
        async with C._social_session_refresh_lock(social):
            raise AssertionError("loser must not enter critical section")

    assert replaced.is_set()
    # Competitor's lock must remain intact (loser yielded without unlinking).
    assert json.loads(lock_path.read_text(encoding="utf-8"))["token"] == "competitor:99"


@pytest.mark.unit
async def test_refresh_lock_normal_acquire_yields_when_replaced_during_verify(
    tmp_path, monkeypatch,
):
    """Even on a non-reclaim acquire, ownership verification yields if a peer replaced the lock."""
    social = tmp_path / "social_session.json"
    lock_path = Path(f"{social}.refresh.lock")
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC", 0.05)
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_POLL_SEC", 0.01)
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_TIMEOUT_SEC", 0.2)

    replaced = asyncio.Event()
    real_sleep = asyncio.sleep

    async def inject_peer_during_verify(delay):
        await real_sleep(delay)
        if not replaced.is_set() and delay == 0.05:
            lock_path.write_text(
                json.dumps({"token": "peer:77", "created_at": time.time()}),
                encoding="utf-8",
            )
            replaced.set()

    monkeypatch.setattr(C.asyncio, "sleep", inject_peer_during_verify)

    with pytest.raises(TimeoutError):
        async with C._social_session_refresh_lock(social):
            raise AssertionError("displaced holder must not enter critical section")

    assert replaced.is_set()
    assert json.loads(lock_path.read_text(encoding="utf-8"))["token"] == "peer:77"


@pytest.mark.unit
def test_refresh_lock_stale_reclaim_aborts_if_token_changes_before_unlink(
    tmp_path, monkeypatch,
):
    """If a peer replaces a stale lock before unlink(), the reclaimer aborts without removing the peer's lock."""
    lock_path = tmp_path / "social_session.json.refresh.lock"
    lock_path.write_text(json.dumps({"token": "crashed:1", "created_at": 1}), encoding="utf-8")
    stale_time = time.time() - 60
    os.utime(lock_path, (stale_time, stale_time))

    real_read_token = C._read_file_lock_token
    calls = {"n": 0}

    def racing_read_token(path):
        calls["n"] += 1
        token = real_read_token(path)
        if calls["n"] == 1:
            # Peer replaces the stale lock after initial read and before pre-unlink re-read.
            path.write_text(
                json.dumps({"token": "live-peer:2", "created_at": time.time()}),
                encoding="utf-8",
            )
            # Keep an old mtime artificially to prove the token comparison itself fences unlink().
            os.utime(path, (stale_time, stale_time))
        return token

    monkeypatch.setattr(C, "_read_file_lock_token", racing_read_token)

    assert C._try_acquire_file_lock(lock_path, "reclaimer:3", stale_sec=35.0) is False
    assert calls["n"] == 2
    assert json.loads(lock_path.read_text(encoding="utf-8"))["token"] == "live-peer:2"


@pytest.mark.unit
def test_try_acquire_file_lock_handles_partial_writes_and_cleans_up_short_write(
    tmp_path, monkeypatch,
):
    """Partial os.write() loops until complete, while zero-byte/failed write unlinks the incomplete lockfile."""
    lock_path = tmp_path / "partial.refresh.lock"
    real_write = os.write
    chunks = {"count": 0}

    def partial_write(fd, data):
        chunks["count"] += 1
        return real_write(fd, bytes(data)[:8])

    monkeypatch.setattr(C.os, "write", partial_write)
    assert C._try_acquire_file_lock(lock_path, "owner:1", stale_sec=35.0) is True
    assert chunks["count"] > 1
    assert json.loads(lock_path.read_text(encoding="utf-8"))["token"] == "owner:1"

    failed_lock = tmp_path / "short_fail.refresh.lock"
    monkeypatch.setattr(C.os, "write", lambda _fd, _data: 0)
    with pytest.raises(OSError, match="short write"):
        C._try_acquire_file_lock(failed_lock, "owner:2", stale_sec=35.0)
    assert not failed_lock.exists()


@pytest.mark.unit
async def test_refresh_lock_heartbeat_renews_mtime_while_held(tmp_path, monkeypatch):
    """Heartbeat periodically updates .refresh.lock mtime while held."""
    social = tmp_path / "social_session.json"
    lock_path = Path(f"{social}.refresh.lock")
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_HEARTBEAT_SEC", 0.02)
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC", 0.0)

    loop = asyncio.get_running_loop()
    touched = asyncio.Event()
    real_touch = C._touch_file_lock_if_owned

    def tracked_touch(path, token):
        ok = real_touch(path, token)
        if ok:
            loop.call_soon_threadsafe(touched.set)
        return ok

    monkeypatch.setattr(C, "_touch_file_lock_if_owned", tracked_touch)

    async with C._social_session_refresh_lock(social):
        old_time = time.time() - 20
        os.utime(lock_path, (old_time, old_time))
        before = lock_path.stat().st_mtime
        touched.clear()
        await asyncio.wait_for(touched.wait(), timeout=2.0)
        after = lock_path.stat().st_mtime
        assert after > before + 10

    assert not lock_path.exists()


@pytest.mark.unit
async def test_refresh_lock_cancellation_during_acquire_releases_worker_lock(
    tmp_path, monkeypatch,
):
    """Cancelling the waiter while worker thread acquires the lock still cleans up .refresh.lock."""
    social = tmp_path / "social_session.json"
    lock_path = Path(f"{social}.refresh.lock")
    worker_started = threading.Event()
    allow_worker_finish = threading.Event()
    real_try_acquire = C._try_acquire_file_lock

    def slow_acquire(path, token, stale_sec):
        worker_started.set()
        allow_worker_finish.wait(timeout=5)
        return real_try_acquire(path, token, stale_sec)

    monkeypatch.setattr(C, "_try_acquire_file_lock", slow_acquire)

    async def waiter():
        async with C._social_session_refresh_lock(social):
            raise AssertionError("cancelled waiter must not enter critical section")

    task = asyncio.create_task(waiter())
    assert await asyncio.to_thread(worker_started.wait, 5)
    task.cancel()
    allow_worker_finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not lock_path.exists()


@pytest.mark.unit
async def test_refresh_refuses_to_write_into_invalidated_primary_social_session(
    tmp_path, monkeypatch,
):
    """When primary social_session.json is invalidated, refresh must neither call Hydra nor corrupt primary."""
    social = tmp_path / "social_session.json"
    auth = tmp_path / "community_auth.json"
    monkeypatch.setattr(C, "_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_legacy_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_auth_path", lambda: auth)
    monkeypatch.setattr(C, "_social_base_url", lambda: "https://community.example")
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC", 0.0)

    invalidated_primary = {
        "schema_version": 2,
        "baseUrl": "https://community.example",
        "token": "",
        "access_token": "",
        "refresh_token": "",
        "session_generation": 3,
        "session_invalidated": True,
    }
    social.write_text(json.dumps(invalidated_primary), encoding="utf-8")
    auth.write_text(
        json.dumps(
            {
                "access_token": "mirror-expired-access",
                "refresh_token": "mirror-refresh",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "auth_public_url": "https://auth.example",
                "client_id": "desktop-client",
                "login_epoch": "epoch-a",
            }
        ),
        encoding="utf-8",
    )

    mirror_snapshot = C._desktop_session_snapshot()
    assert mirror_snapshot is not None
    assert mirror_snapshot["access_token"] == "mirror-expired-access"

    # Direct persistence must refuse to overwrite an invalidated primary record.
    assert (
        O._persist_refreshed_oauth_tokens(
            mirror_snapshot, "new-access", "new-refresh"
        )
        is False
    )
    assert json.loads(social.read_text(encoding="utf-8")) == invalidated_primary

    # Full status resolution must abort before calling Hydra when primary is
    # invalidated, clear the rejected mirror, and report a definite logged-out
    # state (status_session_saved() == False) instead of a transient outage.
    from utils.community_session import status_session_saved

    refresh_calls = 0

    async def rejected_identity(_base, _access):
        return C._CloudIdentityLookup(None, 401, "rejected")

    async def unexpected_refresh(**_kwargs):
        nonlocal refresh_calls
        refresh_calls += 1
        return "ok", {"access_token": "new-access", "refresh_token": "new-refresh"}

    monkeypatch.setattr(C, "_lookup_cloud_identity", rejected_identity)
    monkeypatch.setattr(O, "_refresh_oauth_token", unexpected_refresh)

    status = await O._resolve_saved_oauth_status()
    assert status["logged_in"] is False
    assert status_session_saved(status) is False
    assert status["snapshot"] is None
    assert not auth.exists()
    assert refresh_calls == 0
    assert json.loads(social.read_text(encoding="utf-8")) == invalidated_primary

    # Even if clearing the rejected mirror fails, the returned status must be
    # flagged rejected=True so callers prompt sign-in instead of returning 503.
    auth.write_text(
        json.dumps(
            {
                "access_token": "mirror-expired-access",
                "refresh_token": "mirror-refresh",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "auth_public_url": "https://auth.example",
                "client_id": "desktop-client",
                "login_epoch": "epoch-a",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(O, "_clear_rejected_oauth_snapshot", lambda _snap: False)
    failed_clear_status = await O._resolve_saved_oauth_status()
    assert failed_clear_status["logged_in"] is False
    assert failed_clear_status.get("rejected") is True
    assert status_session_saved(failed_clear_status) is False
    assert refresh_calls == 0
    assert json.loads(social.read_text(encoding="utf-8")) == invalidated_primary


@pytest.mark.unit
@pytest.mark.parametrize("primary_mode", ["empty_token", "missing_file"])
async def test_refresh_skips_hydra_when_primary_token_mismatches_fallback_snapshot(
    tmp_path, monkeypatch, primary_mode,
):
    """When primary social_session.json is missing or has an empty token, skip Hydra and clear the rejected fallback."""
    from utils.community_session import status_session_saved

    social = tmp_path / "social_session.json"
    auth = tmp_path / "community_auth.json"
    monkeypatch.setattr(C, "_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_legacy_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_auth_path", lambda: auth)
    monkeypatch.setattr(C, "_social_base_url", lambda: "https://community.example")
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC", 0.0)

    if primary_mode == "empty_token":
        social.write_text(
            json.dumps(
                {
                    "schema_version": 2,
                    "baseUrl": "https://community.example",
                    "token": "",
                    "refresh_token": "",
                }
            ),
            encoding="utf-8",
        )
    auth.write_text(
        json.dumps(
            {
                "access_token": "mirror-expired-access",
                "refresh_token": "mirror-refresh",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "auth_public_url": "https://auth.example",
                "client_id": "desktop-client",
                "login_epoch": "epoch-a",
            }
        ),
        encoding="utf-8",
    )

    fallback_snapshot = C._desktop_session_snapshot()
    delegate = C._issue_native_delegate(
        local_user_id=USER_ID,
        audience="https://community.example",
        session_fingerprint=C._desktop_session_fingerprint(fallback_snapshot),
        account_fingerprint=C._delegate_account_fingerprint(fallback_snapshot),
    )
    assert C._native_delegate_entry(delegate) is not None

    refresh_calls = 0

    async def rejected_identity(_base, _access):
        return C._CloudIdentityLookup(None, 401, "rejected")

    async def unexpected_refresh(**_kwargs):
        nonlocal refresh_calls
        refresh_calls += 1
        return "ok", {"access_token": "new-access", "refresh_token": "new-refresh"}

    monkeypatch.setattr(C, "_lookup_cloud_identity", rejected_identity)
    monkeypatch.setattr(O, "_refresh_oauth_token", unexpected_refresh)

    status = await O._resolve_saved_oauth_status()
    assert status["logged_in"] is False
    assert status_session_saved(status) is False
    assert refresh_calls == 0
    assert not auth.exists()
    assert C._native_delegate_entry(delegate) is None


@pytest.mark.unit
def test_rejected_legacy_cleanup_clears_delegates_when_primary_has_no_live_token(
    tmp_path, monkeypatch,
):
    """When primary has no live token and a rejected legacy social session is cleared, revoke active delegates."""
    social = tmp_path / "social_session.json"
    legacy = tmp_path / "legacy_social_session.json"
    auth = tmp_path / "community_auth.json"
    monkeypatch.setattr(C, "_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_legacy_social_session_path", lambda: legacy)
    monkeypatch.setattr(C, "_auth_path", lambda: auth)
    monkeypatch.setattr(C, "_social_base_url", lambda: "https://community.example")

    legacy.write_text(
        json.dumps(
            {
                "baseUrl": "https://community.example",
                "token": "legacy-rotated-token",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "login_epoch": "epoch-shared",
            }
        ),
        encoding="utf-8",
    )
    auth.write_text(
        json.dumps(
            {
                "access_token": "older-mirror-token",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "login_epoch": "epoch-shared",
            }
        ),
        encoding="utf-8",
    )
    legacy_snapshot = C._desktop_session_snapshot()
    delegate = C._issue_native_delegate(
        local_user_id=USER_ID,
        audience="https://community.example",
        session_fingerprint=C._desktop_session_fingerprint(legacy_snapshot),
        account_fingerprint=C._delegate_account_fingerprint(legacy_snapshot),
    )
    assert C._native_delegate_entry(delegate) is not None

    assert O._clear_rejected_oauth_snapshot({"access_token": "legacy-rotated-token"}) is True
    assert not legacy.exists()
    assert C._native_delegate_entry(delegate) is None


@pytest.mark.unit
async def test_refresh_lock_double_cancellation_during_acquire_still_releases_lock(
    tmp_path, monkeypatch,
):
    """Repeated cancellations during threaded lock acquisition still wait for the thread and clean up .refresh.lock."""
    social = tmp_path / "social_session.json"
    lock_path = Path(f"{social}.refresh.lock")
    worker_started = threading.Event()
    allow_worker_finish = threading.Event()
    real_try_acquire = C._try_acquire_file_lock

    def slow_acquire(path, token, stale_sec):
        worker_started.set()
        allow_worker_finish.wait(timeout=5)
        return real_try_acquire(path, token, stale_sec)

    monkeypatch.setattr(C, "_try_acquire_file_lock", slow_acquire)

    async def waiter():
        async with C._social_session_refresh_lock(social):
            raise AssertionError("cancelled waiter must not enter critical section")

    task = asyncio.create_task(waiter())
    assert await asyncio.to_thread(worker_started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.sleep(0.01)
    allow_worker_finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not lock_path.exists()


@pytest.mark.unit
def test_refresh_lock_waits_for_persist_thread_on_asyncio_run_shutdown(
    tmp_path, monkeypatch,
):
    """During asyncio.run() shutdown, .refresh.lock is not released until the persist OS thread finishes."""
    social = tmp_path / "social_session.json"
    auth = tmp_path / "community_auth.json"
    lock_path = Path(f"{social}.refresh.lock")
    monkeypatch.setattr(C, "_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_legacy_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_auth_path", lambda: auth)
    monkeypatch.setattr(C, "_social_base_url", lambda: "https://community.example")
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC", 0.0)

    social.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "baseUrl": "https://community.example",
                "token": "old-access",
                "access_token": "old-access",
                "refresh_token": "old-refresh",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "auth_public_url": "https://auth.example",
                "client_id": "desktop-client",
                "login_epoch": "epoch-1",
            }
        ),
        encoding="utf-8",
    )

    async def rejected_identity(_base, _access):
        return C._CloudIdentityLookup(None, 401, "rejected")

    async def fake_refresh(**_kwargs):
        return "ok", {"access_token": "new-access", "refresh_token": "new-refresh"}

    monkeypatch.setattr(C, "_lookup_cloud_identity", rejected_identity)
    monkeypatch.setattr(O, "_refresh_oauth_token", fake_refresh)

    started = threading.Event()
    events: list[str] = []
    real_persist = O._persist_refreshed_oauth_tokens
    real_release = C._release_file_lock

    def slow_persist(*args, **kwargs):
        started.set()
        time.sleep(0.12)
        ok = real_persist(*args, **kwargs)
        events.append("persist_done")
        return ok

    def tracked_release(path, token):
        events.append("lock_released")
        return real_release(path, token)

    monkeypatch.setattr(O, "_persist_refreshed_oauth_tokens", slow_persist)
    monkeypatch.setattr(C, "_release_file_lock", tracked_release)

    held_tasks: list[asyncio.Task] = []

    async def run_and_exit():
        held_tasks.append(asyncio.create_task(O._resolve_saved_oauth_status()))
        assert await asyncio.to_thread(started.wait, 5)
        # Returning immediately triggers asyncio.run() task cancellation shutdown.

    with asyncio.Runner(loop_factory=asyncio.new_event_loop) as runner:
        runner.run(run_and_exit())
    assert events == ["persist_done", "lock_released"]
    assert not lock_path.exists()
    assert json.loads(social.read_text(encoding="utf-8"))["token"] == "new-access"


@pytest.mark.unit
async def test_refresh_lock_propagates_cancelled_error_when_acquire_thread_raises_oserror(
    tmp_path, monkeypatch,
):
    """If cancelled while waiting on threaded lock acquisition and the thread raises OSError, still propagate CancelledError."""
    social = tmp_path / "social_session.json"
    worker_started = threading.Event()
    allow_worker_fail = threading.Event()

    def failing_acquire(_path, _token, _stale_sec):
        worker_started.set()
        assert allow_worker_fail.wait(timeout=5)
        raise OSError("disk busy")

    monkeypatch.setattr(C, "_try_acquire_file_lock", failing_acquire)

    async def waiter():
        async with C._social_session_refresh_lock(social):
            raise AssertionError("must not enter critical section")

    task = asyncio.create_task(waiter())
    assert await asyncio.to_thread(worker_started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.01)
    allow_worker_fail.set()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.unit
def test_try_acquire_file_lock_treats_existing_permission_error_as_contention(
    tmp_path, monkeypatch,
):
    """Windows-style PermissionError while lockfile exists is treated as lock contention instead of failing immediately."""
    lock_path = tmp_path / "busy.refresh.lock"
    lock_path.write_text(json.dumps({"token": "peer:1", "created_at": time.time()}), encoding="utf-8")
    real_open = os.open

    def raise_perm(*_args, **_kwargs):
        raise PermissionError("sharing violation")

    monkeypatch.setattr(C.os, "open", raise_perm)
    assert C._try_acquire_file_lock(lock_path, "me:2", stale_sec=35.0) is False


    # Denied while the peer was deleting it: gone by the time we look, so the lock is free.
    def denied_while_deleting(*args, **kwargs):
        if lock_path.exists():
            lock_path.unlink()
            raise PermissionError("delete pending")
        return real_open(*args, **kwargs)

    monkeypatch.setattr(C.os, "open", denied_while_deleting)
    assert C._try_acquire_file_lock(lock_path, "me:2", stale_sec=35.0) is True

    # Nothing there and still denied: the directory is not writable.
    lock_path.unlink()
    monkeypatch.setattr(C.os, "open", raise_perm)
    with pytest.raises(PermissionError):
        C._try_acquire_file_lock(lock_path, "me:2", stale_sec=35.0)


@pytest.mark.unit
async def test_refresh_lock_cancellation_during_release_waits_for_single_worker(
    tmp_path, monkeypatch,
):
    """Cancellation while releasing .refresh.lock must await the existing worker instead of spawning a second release."""
    social = tmp_path / "social_session.json"
    lock_path = Path(f"{social}.refresh.lock")
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC", 0.0)
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_HEARTBEAT_SEC", 0.0)

    release_started = threading.Event()
    allow_release_finish = threading.Event()
    release_calls = 0
    real_release = C._release_file_lock

    def slow_release(path, token):
        nonlocal release_calls
        release_calls += 1
        release_started.set()
        assert allow_release_finish.wait(timeout=5)
        return real_release(path, token)

    monkeypatch.setattr(C, "_release_file_lock", slow_release)

    async def holder():
        async with C._social_session_refresh_lock(social):
            pass

    task = asyncio.create_task(holder())
    assert await asyncio.to_thread(release_started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.01)
    # Must wait for the in-flight worker without starting a duplicate release.
    assert release_calls == 1
    assert not task.done()
    assert lock_path.exists()

    allow_release_finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert release_calls == 1
    assert not lock_path.exists()


@pytest.mark.unit
@pytest.mark.parametrize("refresh_outcome", ["ok", "rejected"])
async def test_refresh_lock_held_until_persist_and_cleanup_threads_finish_on_cancel(
    tmp_path, monkeypatch, refresh_outcome,
):
    """Cancelling _resolve_saved_oauth_status during save or cleanup keeps .refresh.lock held until the worker finishes."""
    social = tmp_path / "social_session.json"
    auth = tmp_path / "community_auth.json"
    lock_path = Path(f"{social}.refresh.lock")
    monkeypatch.setattr(C, "_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_legacy_social_session_path", lambda: social)
    monkeypatch.setattr(C, "_auth_path", lambda: auth)
    monkeypatch.setattr(C, "_social_base_url", lambda: "https://community.example")
    monkeypatch.setattr(C, "_SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC", 0.0)

    social.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "baseUrl": "https://community.example",
                "token": "old-access",
                "access_token": "old-access",
                "refresh_token": "old-refresh",
                "local_user_id": USER_ID,
                "auth_source": "oauth",
                "auth_public_url": "https://auth.example",
                "client_id": "desktop-client",
                "login_epoch": "epoch-1",
            }
        ),
        encoding="utf-8",
    )

    async def rejected_identity(_base, _access):
        return C._CloudIdentityLookup(None, 401, "rejected")

    async def fake_refresh(**_kwargs):
        if refresh_outcome == "ok":
            return "ok", {"access_token": "new-access", "refresh_token": "new-refresh"}
        return "rejected", {"error": "invalid_grant"}

    monkeypatch.setattr(C, "_lookup_cloud_identity", rejected_identity)
    monkeypatch.setattr(O, "_refresh_oauth_token", fake_refresh)

    worker_started = threading.Event()
    allow_worker_finish = threading.Event()
    lock_present_at_worker_end = {"present": False}

    if refresh_outcome == "ok":
        real_fn = O._persist_refreshed_oauth_tokens

        def slow_persist(*args, **kwargs):
            worker_started.set()
            assert allow_worker_finish.wait(timeout=5)
            lock_present_at_worker_end["present"] = lock_path.exists()
            return real_fn(*args, **kwargs)

        monkeypatch.setattr(O, "_persist_refreshed_oauth_tokens", slow_persist)
    else:
        real_fn = O._clear_rejected_oauth_snapshot

        def slow_clear(*args, **kwargs):
            worker_started.set()
            assert allow_worker_finish.wait(timeout=5)
            lock_present_at_worker_end["present"] = lock_path.exists()
            return real_fn(*args, **kwargs)

        monkeypatch.setattr(O, "_clear_rejected_oauth_snapshot", slow_clear)

    task = asyncio.create_task(O._resolve_saved_oauth_status())
    assert await asyncio.to_thread(worker_started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.02)
    # Lock must remain held while worker thread is still executing.
    assert lock_path.exists()
    assert not task.done()

    allow_worker_finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert lock_present_at_worker_end["present"] is True
    assert not lock_path.exists()
    saved = json.loads(social.read_text(encoding="utf-8"))
    if refresh_outcome == "ok":
        assert saved["token"] == "new-access"
    else:
        assert saved["session_invalidated"] is True
