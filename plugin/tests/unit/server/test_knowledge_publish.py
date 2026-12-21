"""Publish only explicitly confirmed, identity-checked unified artifacts."""

import hashlib
import asyncio
import json
from email import policy
from email.parser import BytesParser
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
import httpcore2 as httpcore
import httpx2 as httpx
import pytest

from plugin.server.routes import knowledge_publish as publish
from tests.knowledge_archive_fixtures import make_archive


@pytest.fixture
async def setup(tmp_path, monkeypatch):
    """Keep real streaming transports and package checks with synthetic account data."""
    raw = make_archive(tmp_path / "source.zip").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    events = []
    reply = {"status": 201, "content": None}
    original_client = httpx.AsyncClient

    async def market_token():
        events.append("account")
        return {"access_token": "isolated-test-bearer"}

    async def upstream(request):
        if request.url.host == "127.0.0.1":
            assert "authorization" not in request.headers
            assert request.url.params["artifact_id"] == digest
            events.append("artifact")
            return httpx.Response(200, content=raw)
        assert request.url.host == "market.test"
        if request.method == "GET":
            if request.url.path == "/api/v1/shares/10":
                assert request.headers["authorization"] == "Bearer isolated-test-bearer"
                events.append("share")
                return httpx.Response(reply["status"], json=reply["content"])
            assert request.url.path == "/api/v1/me/knowledge-packages"
            return httpx.Response(200, json={"items": [{"id": 7, "material_type": "knowledge"},
                                                       {"id": 9, "material_type": "corpus"}]})
        if request.method == "PUT":
            assert request.url.path == "/api/v1/shares/7/file"
            if reply["content"] is not None:
                return httpx.Response(reply["status"], content=reply["content"])
            body = await request.aread()
            assert b"release_notes" in body and b"New edition" in body and raw in body
            assert b"client_request_id" in body and b'name="title"' not in body
            assert b'submission_revision"\r\n\r\n2' in body
            return httpx.Response(200, json={"id": 7, "kind": "knowledge", "file_sha256": "old",
                                             "knowledge_update": {"file_sha256": digest}})
        assert request.method == "POST" and request.url.path == "/api/v1/shares"
        assert request.headers["authorization"] == "Bearer isolated-test-bearer"
        body = await request.aread()
        assert b".neko-knowledge.zip" in body and raw in body
        message = BytesParser(policy=policy.default).parsebytes(
            b'Content-Type: ' + request.headers["content-type"].encode() + b'\r\n\r\n' + body)
        fields = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                  for part in message.iter_parts()}
        assert fields["client_request_id"].decode() == data["client_request_id"]
        events.append("publication")
        if reply["content"] is not None:
            return httpx.Response(reply["status"], content=reply["content"])
        return httpx.Response(reply["status"], json={"id": 7, "kind": "knowledge", "status": "pending_review",
                                         "file_sha256": digest, "revision": 1})

    app = FastAPI()
    app.include_router(publish.router)
    client = original_client(transport=httpx.ASGITransport(app=app), base_url="http://local.test")
    monkeypatch.setattr(publish.account, "_require_local_bridge_token_access", lambda _request: None)
    monkeypatch.setattr(publish.account, "_verify_token", lambda _token: None)
    monkeypatch.setattr(publish.account, "_OAUTH_TOKEN_FILE", tmp_path / "token.json")
    monkeypatch.setattr(publish.account, "_authenticated_market_token", market_token)
    monkeypatch.setattr(publish.account, "_main_server_port", lambda: 48911)
    monkeypatch.setattr(publish, "get_market_api_url", lambda: "https://market.test")
    monkeypatch.setattr(publish.httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(upstream), **kwargs))
    data = {"pack_id": "imp.example", "artifact_id": digest, "publish_confirmed": True,
            "client_request_id": str(uuid4()), "title": "Shared sample", "description": "Synthetic only"}
    try:
        async with client:
            yield client, data, events, reply
    finally:
        owners = tuple(getattr(publish, "_publication_owners", ()))
        for owner in owners:
            owner.cancel()
        await asyncio.gather(*owners, return_exceptions=True)


@pytest.mark.parametrize("status,can_resubmit", [
    ("rejected", True), ("withdrawn", True), ("pending_review", False), ("hidden", False),
])
async def test_missing_publication_target_checks_author_status(setup, status, can_resubmit):
    client, data, events, reply = setup
    reply.update(status=200, content={"id": 10, "kind": "knowledge", "status": status, "description": "private"})
    params = {"token": "test", "pack_id": data["pack_id"], "artifact_id": data["artifact_id"],
              "material_type": "knowledge", "created_id": 10}
    result = await client.get("/market/knowledge/publication-targets", params=params)
    assert result.json()["can_resubmit"] is can_resubmit
    assert events == ["account", "share"] and "private" not in result.text
    # An already listed work needs no extra detail request.
    result = await client.get("/market/knowledge/publication-targets", params={**params, "created_id": 7})
    assert result.status_code == 200 and events.count("share") == 1


@pytest.mark.parametrize("status,body,expected", [
    (404, {"detail": {"code": "share_not_found"}}, 200),
    (404, {"detail": "gateway"}, 503), (503, {}, 503), (401, {}, 401),
])
async def test_only_confirmed_deleted_publication_can_be_resubmitted(setup, status, body, expected):
    client, data, _, reply = setup
    reply.update(status=status, content=body)
    result = await client.get("/market/knowledge/publication-targets", params={
        "token": "test", "pack_id": data["pack_id"], "artifact_id": data["artifact_id"],
        "material_type": "knowledge", "created_id": 10})
    assert result.status_code == expected
    assert bool(result.json().get("can_resubmit")) == (expected == 200)


async def test_publication_matches_and_updates_existing_work(setup):
    client, data, _, _reply = setup
    result = await client.get("/market/knowledge/publication-targets", params={
        "token": "test", "pack_id": data["pack_id"], "artifact_id": data["artifact_id"]})
    assert [item["id"] for item in result.json()["items"]] == [7]
    data["update"] = {"id": 7, "revision": 2, "submission_revision": 2, "release_notes": "New edition"}
    result = await client.post("/market/knowledge/publish?token=test", json=data)
    assert result.json()["share"] == {"id": 7, "status": "pending_review"}
    data["update"]["release_notes"] = "a" * 501
    assert (await client.post("/market/knowledge/publish?token=test", json=data)).status_code == 400


@pytest.mark.parametrize("content,reason", [
    (b"<html>conflict</html>", "market_update_conflict"),
    (b'{"detail":{"code":"share_knowledge_unchanged"}}', "share_knowledge_unchanged"),
])
async def test_update_keeps_conflicts_distinct_from_lost_responses(setup, content, reason):
    client, data, _, reply = setup
    data["update"] = {"id": 7, "revision": 2, "submission_revision": 2, "release_notes": "New edition"}
    reply.update(status=409, content=content)
    result = await client.post("/market/knowledge/publish?token=test", json=data)
    assert result.status_code == 409 and result.json()["reason"] == reason


async def test_publication_streams_the_confirmed_artifact_to_existing_shares(setup):
    client, data, events, _reply = setup
    response = await client.post("/market/knowledge/publish?token=test", json=data)
    assert response.status_code == 200, response.text
    assert response.json()["share"]["id"] == 7
    assert events == ["account", "artifact", "publication"]
    assert "bearer" not in response.text


@pytest.mark.parametrize("lookup", [False, True])
async def test_publication_signs_only_the_local_artifact_hop(setup, monkeypatch, lookup):
    """Proxy deployments authenticate Main without disclosing proof to Market."""
    from utils import deployment, instance_access
    from utils.http import internal_client
    from starlette.requests import Request

    client, data, _events, _reply = setup
    monkeypatch.setattr(deployment, "is_behind_proxy", lambda: True)
    monkeypatch.setattr(instance_access, "instance_key", lambda: "isolated-signing-key")
    monkeypatch.setattr(internal_client, "_trusted_internal_service_ports", lambda: {48911})
    factory = publish.httpx.AsyncClient
    requests = []

    async def observe(request):
        requests.append(request)

    def observed_client(**kwargs):
        hooks = kwargs.setdefault("event_hooks", {})
        hooks["request"] = [*hooks.get("request", []), observe]
        return factory(**kwargs)

    monkeypatch.setattr(publish.httpx, "AsyncClient", observed_client)
    if lookup:
        response = await client.get("/market/knowledge/publication-targets", params={
            "token": "test", "pack_id": data["pack_id"], "artifact_id": data["artifact_id"]})
    else:
        response = await client.post("/market/knowledge/publish?token=test", json=data)
    assert response.status_code == 200, response.text
    local, market = reversed(requests) if lookup else requests
    header = instance_access.INTERNAL_SERVICE_HEADER
    assert local.url.host == "127.0.0.1" and local.headers[header]
    incoming = Request({"type": "http", "method": "GET", "path": local.url.path,
                        "headers": local.headers.raw, "client": ("127.0.0.1", 50123),
                        "server": ("127.0.0.1", 48911), "scheme": "http", "query_string": b""})
    assert instance_access._internal_service_identity(incoming, "isolated-signing-key") == "internal"
    assert market.url.host == "market.test" and header not in market.headers
    assert "authorization" not in local.headers
    assert market.headers["authorization"] == "Bearer isolated-test-bearer"


@pytest.mark.parametrize("market_base,no_proxy,proxied", [
    ("https://market.test", "", True),
    ("https://market.test", "market.test", False),
    ("http://127.0.0.1:8000", "", False),
    ("http://localhost:8000", "", False),
    ("http://[::1]:8000", "", False),
    ("https://localhost:8443", "", False),
    ("https://192.168.1.20", "", False),
    ("https://[fe80::1]:8443", "", False),
])
async def test_publication_uses_real_proxy_routing_only_for_remote_market(
    setup, tmp_path, monkeypatch, market_base, no_proxy, proxied,
):
    client, data, _events, _reply = setup
    raw = (tmp_path / "source.zip").read_bytes()
    connections, requests, tls_names = [], [], []

    class Stream(httpcore.AsyncNetworkStream):
        """Serve HTTP bytes below real HTTPX proxy selection and HTTP CONNECT."""
        def __init__(self, host):
            self.host, self.written = host, bytearray()

        async def write(self, buffer, timeout=None):
            self.written.extend(buffer)

        async def read(self, max_bytes, timeout=None):
            request = bytes(self.written)
            self.written.clear()
            if not request:
                return b""
            line = request.split(b"\r\n", 1)[0].decode()
            requests.append((self.host, line, request))
            if line.startswith("CONNECT "):
                return b"HTTP/1.1 200 Connection established\r\n\r\n"
            if line.startswith("GET "):
                assert self.host == "127.0.0.1" and "authorization:" not in request.decode(errors="replace").lower()
                content = raw
            else:
                assert line == "POST /api/v1/shares HTTP/1.1"
                assert b"Authorization: Bearer isolated-test-bearer" in request and raw in request
                content = json.dumps({"id": 7, "kind": "knowledge", "file_sha256": data["artifact_id"]}).encode()
            return b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(content)).encode() + b"\r\n\r\n" + content

        async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            tls_names.append(server_hostname)
            return self

        async def aclose(self):
            pass

        def get_extra_info(self, info):
            return None

    class Network(httpcore.AsyncNetworkBackend):
        async def connect_tcp(self, host, port, **kwargs):
            connections.append((host, port))
            if host == "market.test" and proxied:
                raise httpcore.ConnectError("synthetic market requires its configured proxy")
            return Stream(host)

    # Keep genuine client/env-mount and httpcore protocol behavior; replace
    # only the socket backend so no test network or external server is needed.
    real_client = type(client)
    created = []
    def make_client(**kwargs):
        created.append(kwargs)
        outbound = real_client(**kwargs)
        for transport in (outbound._transport, *outbound._mounts.values()):
            if transport is not None:
                transport._pool._network_backend = Network()
        return outbound

    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(key, raising=False)
        monkeypatch.delenv(key.lower(), raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://env-proxy.test:3128")
    monkeypatch.setenv("HTTPS_PROXY", "http://env-proxy.test:3128")
    monkeypatch.setenv("NO_PROXY", no_proxy)
    monkeypatch.setattr(publish.httpx, "AsyncClient", make_client)
    monkeypatch.setattr(publish, "get_market_api_url", lambda: market_base)
    response = await client.post("/market/knowledge/publish?token=test", json=data)
    assert response.status_code == 200, response.text
    assert connections[0] == ("127.0.0.1", 48911)
    assert requests[0][1].startswith("GET /api/public-knowledge/packs/artifacts?")
    if proxied:
        assert connections[1] == ("env-proxy.test", 3128)
        assert requests[1][1] == "CONNECT market.test:443 HTTP/1.1"
        assert b"isolated-test-bearer" not in requests[1][2]
        assert tls_names == ["market.test"]
    else:
        assert all(host != "env-proxy.test" for host, _port in connections)
        if market_base.startswith("https://") and market_base != "https://market.test":
            # A direct (non-public) market client keeps the user's CA configuration.
            assert created[-1]["trust_env"] is False and "verify" in created[-1]
    assert response.json()["share"]["id"] == 7


@pytest.mark.parametrize("url,proxied", [
    ("https://market.example", True),
    ("https://8.8.8.8/api", True),
    ("https://localhost:8443", False),
    ("https://dev.localhost", False),
    ("https://10.0.0.5", False),
    ("https://172.16.4.1", False),
    ("https://[fd00::1]", False),
    ("https://100.100.1.2", False),
    ("https://localhost.:8443", False),
    ("http://127.0.0.1:8000", False),
    ("http://market.example", False),
])
def test_publication_and_download_share_one_market_proxy_rule(url, proxied):
    from plugin.server.routes import knowledge_market, market_bridge

    assert market_bridge.market_uses_environment_proxy(url) is proxied
    # Subscription downloads select their transport with the same function.
    assert knowledge_market.market_uses_environment_proxy is market_bridge.market_uses_environment_proxy


def _self_signed_ca(path):
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic LAN Market CA")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now)
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True).sign(key, hashes.SHA256()))
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


@pytest.mark.parametrize("variable", ["SSL_CERT_FILE", "SSL_CERT_DIR"])
def test_direct_market_hops_keep_the_users_certificate_configuration(tmp_path, monkeypatch, variable):
    """Bypassing proxies must not also drop a self-hosted market's configured CA."""
    from plugin.server.routes import market_bridge

    ca = tmp_path / "ca" / "market.pem"
    ca.parent.mkdir()
    _self_signed_ca(ca)
    for key in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(variable, str(ca if variable == "SSL_CERT_FILE" else ca.parent))
    assert market_bridge.market_client_options("https://market.example") == {"trust_env": True}
    # Plain loopback HTTP never loads (or fails on) a CA configuration.
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "missing.pem"))
    assert market_bridge.market_client_options("http://127.0.0.1:8000") == {"trust_env": False}
    monkeypatch.setenv(variable, str(ca if variable == "SSL_CERT_FILE" else ca.parent))
    if variable == "SSL_CERT_DIR":
        monkeypatch.delenv("SSL_CERT_FILE")
    import ssl
    from unittest.mock import patch

    with patch.object(ssl, "create_default_context", wraps=ssl.create_default_context) as created:
        options = market_bridge.market_client_options("https://192.168.1.20")
    assert options["trust_env"] is False
    if variable == "SSL_CERT_FILE":
        subjects = [dict(item[0] for item in row["subject"]) for row in options["verify"].get_ca_certs()]
        assert {"commonName": "Synthetic LAN Market CA"} in subjects
    else:
        # OpenSSL loads a capath lazily. The default OS trust store on Windows
        # and macOS does not support get_ca_certs(), so check the chosen path
        # directly instead of comparing certificate counts with that store.
        assert created.call_args.kwargs["capath"] == str(ca.parent)
        assert options["verify"].get_ca_certs() == []


async def test_publication_confirmation_precedes_account_or_artifact_reads(setup):
    client, data, events, _reply = setup
    response = await client.post("/market/knowledge/publish?token=test", json={**data, "publish_confirmed": False})
    assert response.status_code == 400
    assert response.json()["reason"] == "market_publication_not_confirmed"
    assert events == []


async def test_a_different_pack_artifact_is_rejected_before_publication(setup):
    client, data, events, _reply = setup
    response = await client.post("/market/knowledge/publish?token=test", json={**data, "pack_id": "imp.other"})
    assert response.status_code == 409
    assert response.json()["reason"] == "market_identity_mismatch"
    assert "publication" not in events


async def test_publication_refuses_cleartext_remote_market_before_reading_artifact(setup, monkeypatch):
    client, data, events, _reply = setup
    monkeypatch.setattr(publish, "get_market_api_url", lambda: "http://market.test")
    response = await client.post("/market/knowledge/publish?token=test", json=data)
    assert response.status_code == 503 and response.json()["reason"] == "market_not_connected"
    assert "artifact" not in events


async def test_publication_scratch_creation_failure_is_a_structured_error(setup, monkeypatch):
    client, data, _events, _reply = setup
    def full_disk(**_kwargs):
        raise OSError("synthetic full scratch volume")
    monkeypatch.setattr(publish.tempfile, "mkdtemp", full_disk)
    response = await client.post("/market/knowledge/publish?token=test", json=data)
    assert response.status_code == 503 and response.json()["reason"] == "market_publication_failed"


async def test_publication_deadline_covers_artifact_download(setup, monkeypatch):
    client, data, _events, _reply = setup
    async def held_download(*_args):
        await asyncio.sleep(30)
    monkeypatch.setattr(publish, "_download", held_download)
    monkeypatch.setattr(publish, "_PUBLICATION_TIMEOUT_SECONDS", 0.01)
    response = await client.post("/market/knowledge/publish?token=test", json=data)
    assert response.status_code == 503 and response.json()["reason"] == "market_publication_failed"


async def test_publication_deadline_also_covers_account_refresh(setup, monkeypatch):
    client, data, _events, _reply = setup
    async def held_account():
        await asyncio.sleep(30)
    monkeypatch.setattr(publish.account, "_authenticated_market_token", held_account)
    monkeypatch.setattr(publish, "_PUBLICATION_TIMEOUT_SECONDS", 0.05)
    response = await asyncio.wait_for(client.post("/market/knowledge/publish?token=test", json=data), 5.0)
    assert response.status_code == 503 and response.json()["reason"] == "market_publication_failed"


async def test_expired_publication_returns_before_its_tracked_validator_finishes(setup, monkeypatch, tmp_path):
    from tests.fake_clock import patch_module_asyncio

    client, data, _events, _reply = setup
    started, release = threading.Event(), threading.Event()
    directory = tmp_path / "deadline-scratch"
    directory.mkdir()
    monkeypatch.setattr(publish.tempfile, "mkdtemp", lambda **_kwargs: str(directory))
    # Keep a generous real deadline until held_validator is actually entered,
    # then reschedule the active asyncio.Timeout to expire immediately so slow
    # disk/ASGI scheduling on Windows CI cannot expire before validation starts.
    monkeypatch.setattr(publish, "_PUBLICATION_TIMEOUT_SECONDS", 10.0)
    captured_timeouts: list[asyncio.Timeout] = []
    real_timeout = asyncio.timeout

    def _capture_timeout(delay):
        cm = real_timeout(delay)
        captured_timeouts.append(cm)
        return cm

    patch_module_asyncio(monkeypatch, publish, timeout=_capture_timeout)
    original = publish.validate_package
    def held_validator(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return original(*args, **kwargs)
    monkeypatch.setattr(publish, "validate_package", held_validator)
    task = asyncio.create_task(client.post("/market/knowledge/publish?token=test", json=data))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        assert captured_timeouts
        captured_timeouts[-1].reschedule(asyncio.get_running_loop().time())
        response = await asyncio.wait_for(asyncio.shield(task), 5.0)
        assert response.status_code == 503 and response.json()["reason"] == "market_publication_failed"
        assert directory.is_dir() and any(not owner.done() for owner in publish._publication_owners)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.gather(*tuple(getattr(publish, "_publication_owners", ())), return_exceptions=True)
    assert not directory.exists()


async def test_early_market_reply_closes_the_upload_generator_before_cleanup(setup, monkeypatch, tmp_path):
    client, data, _events, _reply = setup
    raw = (tmp_path / "source.zip").read_bytes()
    directory = tmp_path / "early-reply-scratch"
    directory.mkdir()
    handles, cleanup_closed = [], []
    original_open, original_rmtree = Path.open, publish.shutil.rmtree
    original_client = type(client)
    def record_open(path, *args, **kwargs):
        handle = original_open(path, *args, **kwargs)
        if path.name == "artifact.zip":
            handles.append(handle)
        return handle
    def record_cleanup(path):
        cleanup_closed.append(bool(handles) and all(handle.closed for handle in handles))
        original_rmtree(path)
    class EarlyReply(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if request.url.host == "127.0.0.1":
                return httpx.Response(200, content=raw)
            stream = request.stream.__aiter__()
            assert await anext(stream)  # multipart metadata
            assert await anext(stream)  # the first file chunk leaves the file open
            return httpx.Response(401)
    monkeypatch.setattr(publish.tempfile, "mkdtemp", lambda **_kwargs: str(directory))
    monkeypatch.setattr(Path, "open", record_open)
    monkeypatch.setattr(publish.shutil, "rmtree", record_cleanup)
    monkeypatch.setattr(publish.httpx, "AsyncClient", lambda **kwargs: original_client(transport=EarlyReply(), **kwargs))
    try:
        response = await client.post("/market/knowledge/publish?token=test", json=data)
        assert response.status_code == 401
        assert cleanup_closed == [True]
    finally:
        for handle in handles:
            handle.close()
        original_rmtree(directory, ignore_errors=True)


@pytest.mark.parametrize("raw", [b"", b"<html>Auth gateway</html>"])
async def test_refresh_success_with_non_json_body_uses_the_existing_invalid_response_error(monkeypatch, raw):
    account = publish.account
    original_client = httpx.AsyncClient
    async def fake_httpx():
        return SimpleNamespace(AsyncClient=lambda **kwargs: original_client(
            transport=httpx.MockTransport(lambda _request: httpx.Response(200, content=raw)), **kwargs),
            Timeout=httpx.Timeout, HTTPError=httpx.HTTPError, HTTPStatusError=httpx.HTTPStatusError)
    monkeypatch.setattr(account, "ensure_httpx", fake_httpx)
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as error:
        await account._refresh_oauth_token({"refresh_token": "isolated-refresh-token"})
    assert error.value.status_code == 502 and "响应无效" in str(error.value.detail)


@pytest.mark.parametrize("status,reason", [(401, "market_auth_required"), (502, "market_publication_failed")])
async def test_market_status_is_not_hidden_by_a_non_json_error_body(setup, status, reason):
    client, data, _events, reply = setup
    reply.update(status=status, content=b"<html>upstream gateway</html>")
    response = await client.post("/market/knowledge/publish?token=test", json=data)
    assert response.status_code == status and response.json()["reason"] == reason


@pytest.mark.parametrize("session_changed", [False, True])
async def test_publish_401_invalidates_only_the_rejected_sessions_cached_user(setup, monkeypatch, session_changed):
    client, data, _events, reply = setup
    account = publish.account
    token = dict(access_token="isolated-test-bearer", session_id="first", subject="test", subject_pending=False,
                 auth_url=account._normalized_base_url(account.NEKO_AUTH_URL), issuer=account._auth_issuer(),
                 client_id=account._OAUTH_CLIENT_ID, scope=account._OAUTH_SCOPE, refresh_generation=1,
                 user={"id": "test"}, market_user_verified_at=time.time(),
                 market_api_url_last_verified=account._normalized_base_url(account.MARKET_API_URL))
    async def credentials():
        return token
    monkeypatch.setattr(account, "_authenticated_market_token", credentials)
    current = dict(token, state_revision=2, session_id="second" if session_changed else "first")
    account._write_private_json(account._OAUTH_TOKEN_FILE, current)
    assert account._fresh_cached_market_user(current) == token["user"]
    reply.update(status=401, content=b"unauthorized")
    response = await client.post("/market/knowledge/publish?token=test", json=data)
    assert response.status_code == 401
    saved = account._read_json_file(account._OAUTH_TOKEN_FILE)
    assert account._fresh_cached_market_user(saved) == (token["user"] if session_changed else None)
    assert saved["session_id"] == current["session_id"]


async def test_cancelled_publication_drains_the_validator_before_scratch_cleanup(setup, monkeypatch, tmp_path):
    client, data, _events, _reply = setup
    started, release = threading.Event(), threading.Event()
    directory = tmp_path / "publication-scratch"
    directory.mkdir()
    monkeypatch.setattr(publish.tempfile, "mkdtemp", lambda **_kwargs: str(directory))
    original = publish.validate_package
    def held_validator(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(publish, "validate_package", held_validator)
    task = asyncio.create_task(client.post("/market/knowledge/publish?token=test", json=data))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(0.02)
        assert directory.exists() and not task.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not directory.exists()
