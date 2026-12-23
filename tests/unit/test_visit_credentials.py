# -*- coding: utf-8 -*-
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

"""Servers credentials client (design §5 PR-07, contract §4.7) against a fake Servers."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx2 as httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import config.visit_settings as vs
import utils.config_manager as cm_pkg
from main_logic.visit import identity as idm
from main_logic.visit.identity import (
    JtiWindow,
    KeyOutOfWindow,
    PubkeysStale,
    RevokedKid,
    b64url_encode,
    mint_ticket,
    verify_identity_ticket,
)
from main_routers.visit_router import credentials as cr
from tests.fake_clock import patch_module_clock

VISIT_ID = "AbCdEfGhIjKlMnOpQrStUv"
HOST_UID = "0123456789abcdef01234567"
GUEST_UID = "fedcba9876543210fedcba98"
HOST_VID = "h_" + "1" * 24
GUEST_VID = "g_" + "2" * 24
CHAR_TAG = "c" * 32
INVITE = "ABCDEFGHJK"
TARGET_USER_ID = "f8ca78f1-57ad-4fb0-b706-28d39e6db0ba"
KID = "k2026a"
BASE = "https://servers.test"
BEARER = "bearer-SECRET-7f3a"
USER_SIG = "usersig-SECRET-91bd"
PRIVATE_MAP_KEY = "pmk-SECRET-55aa"
LIVEKIT_TOKEN = "lk-jwt-SECRET-c0de"
LIVEKIT_HOST = "lk.example.test"

# Every non-2xx/non-5xx variant of §4.7 POST /api/visit/credentials, copied verbatim from the contract
CREDENTIALS_CONTRACT = {
    (401, "unauthenticated"),
    (403, "banned"),
    (403, "tier_not_entitled"),
    (403, "cross_region_unsupported"),
    (403, "invite_invalid"),
    (403, "invite_expired"),
    (403, "room_full"),
    (403, "self_invite"),
    (410, "room_ended"),
    (410, "invite_expiring"),
    (409, "role_taken"),
    (429, "quota_exceeded"),
    (429, "concurrency_limit"),
}
# §4.7 GET /api/visit/invites/{code}/preview
PREVIEW_CONTRACT = {
    (401, "unauthenticated"),
    (404, "invite_invalid"),
    (410, "invite_expired"),
    (403, "banned"),
    (429, "rate_limited"),
    (429, "quota_exceeded"),
    (429, "concurrency_limit"),
}


def _pub_b64(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return b64url_encode(raw)


_OMIT = object()


class FakeServers:
    """Minimal stateful Servers: signs tickets, binds invites, honours cancel."""

    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.requests: list[httpx.Request] = []
        self.scripted: dict[str, list[tuple[int, Any]]] = {}
        self.transport = "trtc"
        self.livekit_url = f"wss://{LIVEKIT_HOST}/rtc"
        self.host_ttl = vs.VISIT_HOST_CREDENTIAL_TTL_S
        self.guest_ttl = vs.VISIT_CREDENTIAL_TTL_S
        self.vendor_ttl = vs.VISIT_VENDOR_GRANT_TTL_S
        self.vendor_expires_ttl = None  # None = same as vendor_ttl
        self.cancelled: set[str] = set()
        self.pubkeys_status = 200
        self.key_window = (int(time.time()) - 86400, int(time.time()) + 30 * 86400)
        self.revoked: list[str] = []
        self.publish: Any = _OMIT   # OD-15 v4 voice gate ``publish:{audio}``; _OMIT = pre-v4 Servers

    # —— Routes ——
    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        for prefix, queue in self.scripted.items():
            if path.startswith(prefix) and queue:
                status, body = queue.pop(0)
                return httpx.Response(status, json=body)
        if path == "/api/visit/pubkeys":
            if self.pubkeys_status != 200:
                return httpx.Response(self.pubkeys_status, json={})
            nb, na = self.key_window
            return httpx.Response(200, json={
                "keys": [{"kid": KID, "alg": "Ed25519", "pub": _pub_b64(self.key), "not_before": nb, "not_after": na}],
                "revoked": list(self.revoked),
                "ttl_s": 86400,
            })
        if path == "/api/visit/credentials":
            return self._credentials(json.loads(request.content))
        if path == "/api/visit/rooms/pending/cancel":
            return httpx.Response(200, json={"ok": True, "cancelled": 2})
        if path.startswith("/api/visit/rooms/") and path.endswith("/cancel"):
            visit_id = path.split("/")[4]
            self.cancelled.add(visit_id)
            return httpx.Response(200, json={"ok": True})
        if path.startswith("/api/visit/invites/"):
            return httpx.Response(200, json={
                "visit_id": VISIT_ID,
                "host_display_name": "Mochi",
                "host_short_code": HOST_UID[:6].upper(),
                "cross_region": False,
                "expires_at": time.time() + 500,
                "host_visit_uid": HOST_UID,
            })
        if path.startswith("/api/visit/direct/"):
            return httpx.Response(200, json={
                "visit_id": VISIT_ID,
                "host_display_name": "Mochi",
                "host_short_code": HOST_UID[:6].upper(),
                "cross_region": False,
                "expires_at": time.time() + 500,
                "host_visit_uid": HOST_UID,
            })
        return httpx.Response(404, json={"code": "not_found"})

    def ticket(self, *, role: str, iat: int, ttl: int, transport: str, char_tag: str) -> str:
        uid, vid = (HOST_UID, HOST_VID) if role == "host" else (GUEST_UID, GUEST_VID)
        return mint_ticket({
            "v": 1, "iss": "neko-servers", "aud": "neko-visit", "kid": KID, "sub": uid, "vid": vid,
            "visit_id": VISIT_ID, "role": role, "transport": transport, "char_tag": char_tag,
            "iat": iat, "exp": iat + ttl, "jti": "j" * 22,
        }, self.key)

    def _credentials(self, body: dict) -> httpx.Response:
        role = body["role"]
        if role == "guest" and body.get("visit_id") in self.cancelled:
            return httpx.Response(403, json={"code": "invite_invalid"})
        iat = int(time.time())
        ttl = self.host_ttl if role == "host" else self.guest_ttl
        uid, vid = (HOST_UID, HOST_VID) if role == "host" else (GUEST_UID, GUEST_VID)
        if self.transport == "trtc":
            vendor = {"trtc": {
                "sdk_app_id": 1400000001, "user_id": vid, "user_sig": USER_SIG,
                "private_map_key": PRIVATE_MAP_KEY, "str_room_id": body["visit_id"], "expire": self.vendor_ttl,
            }}
        else:
            vendor = {"livekit": {"url": self.livekit_url, "token": LIVEKIT_TOKEN, "ttl_s": self.vendor_ttl}}
        out = {
            "transport": self.transport,
            "expires_at": iat + ttl,
            "vendor_expires_at": iat + (self.vendor_expires_ttl or self.vendor_ttl),
            "vendor": vendor,
            "identity_ticket": self.ticket(
                role=role, iat=iat, ttl=ttl, transport=self.transport, char_tag=body["char_tag"],
            ),
            "visit_uid": uid,
            "vid": vid,
            "cross_region": False,
            "entitlement": {"tier": "sd600", "free_minutes_left_today": 70, "concurrent_rooms_left": 1},
        }
        if self.publish is not _OMIT:
            out["publish"] = self.publish
        if role == "guest":
            out["peer_vid"] = HOST_VID
        else:
            if not body.get("direct"):
                out["invite_code"] = INVITE
            out["invite_expires_at"] = iat + 600
        # Serialize explicitly with ensure_ascii: httpx json= writes UTF-8 directly and cannot encode malformed lone-surrogate values
        return httpx.Response(200, content=json.dumps(out).encode("ascii"),
                              headers={"content-type": "application/json"})

    def bodies(self, path: str) -> list[dict]:
        return [json.loads(r.content) for r in self.requests if r.url.path == path and r.content]

    def count(self, path_part: str) -> int:
        return sum(1 for r in self.requests if path_part in r.url.path)


class _RegionCM:
    def __init__(self) -> None:
        self.waits = 0

    async def aensure_region_resolved(self, timeout: float = 1.5) -> bool:
        self.waits += 1
        return False


@pytest.fixture
def servers(monkeypatch):
    cr._reset_for_tests()
    fake = FakeServers()
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handler))
    monkeypatch.setattr(cr, "get_external_http_client", lambda: client)
    monkeypatch.setattr(cr, "social_base_url", lambda: BASE)

    async def _session():
        return cr._ServersSession(base_url=BASE, access_token=BEARER, client_id="client-1", account="u1")

    monkeypatch.setattr(cr, "_servers_session", _session)


    monkeypatch.setattr(cm_pkg.ConfigManager, "_region_cache", True)
    region_cm = _RegionCM()
    monkeypatch.setattr(cm_pkg, "get_config_manager", lambda: region_cm)
    fake.region_cm = region_cm

    def _forbidden(self):  # pragma: no cover - fail if called
        raise AssertionError("_check_non_mainland must never be called by the visit client")

    monkeypatch.setattr(cm_pkg.ConfigManager, "_check_non_mainland", _forbidden)
    # Clear built-in tables; each test decides its contents
    monkeypatch.setattr(idm, "VISIT_SERVERS_PUBKEYS", {})
    monkeypatch.setattr(idm, "NEKO_VISIT_DEV_KEYFILE", "")
    yield fake
    cr._reset_for_tests()


async def _host(**kw) -> cr.VisitCredentials:
    return await cr.fetch_visit_credentials(role="host", visit_id=VISIT_ID, char_tag=CHAR_TAG, **kw)


async def _guest(**kw) -> cr.VisitCredentials:
    kw.setdefault("invite_code", INVITE)
    return await cr.fetch_visit_credentials(role="guest", visit_id=VISIT_ID, char_tag=CHAR_TAG, **kw)


# ── Voice gate (OD-15 v4, plan A) ──────────────────────────────────────────────


@pytest.mark.parametrize("publish", [
    _OMIT, None, True, "audio", ["audio"], {}, {"audio": False}, {"audio": None}, {"audio": "true"}, {"audio": 1},
])
async def test_voice_gate_is_off_unless_publish_audio_is_literally_true(servers, publish):
    # Missing (pre-v4 Servers), not an object, or ``audio`` anything but a literal true: not an error, just no voice.
    servers.publish = publish
    assert (await _host()).audio is False
    assert (await _guest()).audio is False


async def test_voice_gate_true_is_kept_for_both_sides(servers):
    servers.publish = {"audio": True}
    assert (await _host()).audio is True
    assert (await _guest()).audio is True


async def test_renewal_carries_the_voice_gate(servers):
    # Servers' emergency stop rides on renewal: with_renewed_vendor must not keep the old gate.
    servers.publish = {"audio": True}
    first = await _host()
    servers.publish = {"audio": False}
    renewed = await _host()
    assert first.with_renewed_vendor(renewed).audio is False


# ── Request body and char_tag ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_host_request_body_and_headers(servers):
    creds = await _host(display_name="Mochi")
    req = next(r for r in servers.requests if r.url.path == "/api/visit/credentials")
    assert req.method == "POST"
    assert req.headers["authorization"] == f"Bearer {BEARER}"
    assert req.headers["x-client-id"] == "client-1"
    body = json.loads(req.content)
    assert body == {
        "role": "host", "visit_id": VISIT_ID, "char_tag": CHAR_TAG, "tier": "sd600",
        "region_hint": "global", "app_version": cr._app_version(), "display_name": "Mochi",
    }
    assert body["app_version"].count(".") == 1
    assert creds.invite_code == INVITE and creds.peer_vid is None
    assert creds.vid == HOST_VID and creds.visit_uid == HOST_UID
    assert creds.tier == "sd600"


@pytest.mark.asyncio
async def test_direct_credentials_use_target_account_without_invite_code(servers):
    host = await _host(target_user_id=TARGET_USER_ID, direct=True)
    host_body = servers.bodies("/api/visit/credentials")[-1]
    assert host_body["target_user_id"] == TARGET_USER_ID and host_body["direct"] is True
    assert "invite_code" not in host_body
    assert host.invite_code is None and host.invite_expires_at is not None

    guest = await cr.fetch_visit_credentials(
        role="guest", visit_id=VISIT_ID, char_tag=CHAR_TAG, direct=True,
    )
    guest_body = servers.bodies("/api/visit/credentials")[-1]
    assert guest_body["direct"] is True and "invite_code" not in guest_body
    assert guest.peer_vid == HOST_VID


@pytest.mark.asyncio
async def test_direct_preview_uses_visit_id_and_current_account(servers):
    preview = await cr.fetch_direct_visit_preview(VISIT_ID, generic_label="Neko")
    assert preview.visit_id == VISIT_ID and preview.host_display_name == "Mochi"
    request = next(r for r in servers.requests if r.url.path.startswith("/api/visit/direct/"))
    assert request.url.path == "/api/visit/direct/" + VISIT_ID + "/preview"
    assert request.headers["authorization"] == f"Bearer {BEARER}"


class _CharsCM:
    def __init__(self, catgirls: dict) -> None:
        self.data = {"猫娘": catgirls}
        self.backfills = 0

    async def aload_characters(self):
        return json.loads(json.dumps(self.data, ensure_ascii=False))

    async def abackfill_character_uids(self):
        self.backfills += 1
        for entry in self.data["猫娘"].values():
            entry.setdefault("_reserved", {})["character_uid"] = "d" * 32
        return True


@pytest.mark.asyncio
async def test_char_tag_is_the_stable_character_uid_across_rename(servers, monkeypatch):

    cm = _CharsCM({"Mochi": {"_reserved": {"character_uid": CHAR_TAG}}})
    monkeypatch.setattr(cm_pkg, "get_config_manager", lambda: cm)
    tag_before = await cr.resolve_char_tag("Mochi")
    # Rename: identical character data under a different key
    cm.data["猫娘"] = {"Momo": cm.data["猫娘"].pop("Mochi")}
    tag_after = await cr.resolve_char_tag("Momo")
    assert tag_before == tag_after == CHAR_TAG
    with pytest.raises(LookupError):
        await cr.resolve_char_tag("Mochi")
    monkeypatch.setattr(cm_pkg, "get_config_manager", lambda: servers.region_cm)
    await cr.fetch_visit_credentials(role="host", visit_id=VISIT_ID, char_tag=tag_after)
    assert servers.bodies("/api/visit/credentials")[-1]["char_tag"] == CHAR_TAG


@pytest.mark.asyncio
async def test_char_tag_missing_is_backfilled_first(monkeypatch):

    cm = _CharsCM({"Mochi": {}})
    monkeypatch.setattr(cm_pkg, "get_config_manager", lambda: cm)
    assert await cr.resolve_char_tag("Mochi") == "d" * 32
    assert cm.backfills == 1


@pytest.mark.asyncio
async def test_char_tag_must_be_a_character_uid(servers):
    with pytest.raises(ValueError):
        await cr.fetch_visit_credentials(role="host", visit_id=VISIT_ID, char_tag="Mochi")
    assert servers.requests == []


# ── OAuth sessions ─────────────────────────────────────────────────────────


@pytest.fixture
def oauth(monkeypatch):
    from main_routers import card_drop_router as card_drop
    from main_routers import community_oauth

    state: dict[str, Any] = {
        "status": {"logged_in": True},
        "saved": False,
        "snapshot": {"base_url": BASE, "access_token": BEARER, "local_user_id": "u1"},
        "client_id": "client-1",
    }

    async def _status():
        status = dict(state["status"])
        status.setdefault("snapshot", state["snapshot"])
        return status

    monkeypatch.setattr(community_oauth, "resolve_saved_oauth_status", _status)
    monkeypatch.setattr(community_oauth, "status_session_saved", lambda s: state["saved"])
    # Disk now holds another account: use the resolver-validated session snapshot instead of rereading
    monkeypatch.setattr(card_drop, "_desktop_session_snapshot",
                        lambda: {"base_url": BASE, "access_token": "other-account-token", "local_user_id": "u9"})
    monkeypatch.setattr(card_drop, "_get_client_id", lambda: state["client_id"])
    monkeypatch.setattr(cr, "social_base_url", lambda: BASE)
    return state


@pytest.mark.asyncio
async def test_session_requires_oauth_login(oauth):
    session = await cr._servers_session()
    assert session.headers() == {"Authorization": f"Bearer {BEARER}", "X-Client-Id": "client-1"}
    assert session.account == "u1"
    assert BEARER not in repr(session)

    oauth["status"] = {"logged_in": False}
    with pytest.raises(cr.VisitLoginRequired):
        await cr._servers_session()
    oauth["saved"] = True
    with pytest.raises(cr.VisitServersUnreachable):
        await cr._servers_session()


@pytest.mark.asyncio
@pytest.mark.parametrize("snapshot", [
    None,
    {"base_url": BASE, "access_token": BEARER, "local_user_id": None},
    {"base_url": BASE, "access_token": "", "local_user_id": "u1"},
    {"base_url": "https://other.community.test", "access_token": BEARER, "local_user_id": "u1"},
])
async def test_session_without_local_user_or_for_another_origin_is_login_required(oauth, snapshot):
    oauth["snapshot"] = snapshot
    with pytest.raises(cr.VisitLoginRequired):
        await cr._servers_session()


@pytest.mark.asyncio
async def test_no_oauth_session_maps_to_login_required_without_network(oauth, monkeypatch):
    calls = []
    monkeypatch.setattr(cr, "get_external_http_client", lambda: calls.append(1))
    oauth["status"] = {"logged_in": False}
    with pytest.raises(cr.VisitLoginRequired) as exc:
        await cr.fetch_visit_credentials(role="host", visit_id=VISIT_ID, char_tag=CHAR_TAG)
    assert exc.value.to_local_error() == (409, {"code": "VISIT_LOGIN_REQUIRED"})
    assert calls == []


# ── Guest invitation codes ───────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [None, "", "abcdefghjk", "ABCDEFGH1K", "ABCDEFGHJKL"])
async def test_guest_without_valid_invite_code_is_rejected_before_network(servers, code):
    with pytest.raises(cr.VisitInviteFormat):
        await cr.fetch_visit_credentials(role="guest", visit_id=VISIT_ID, char_tag=CHAR_TAG, invite_code=code)
    assert servers.requests == []


@pytest.mark.asyncio
async def test_guest_credentials_carry_peer_vid_and_invite(servers):
    creds = await _guest()
    assert servers.bodies("/api/visit/credentials")[-1]["invite_code"] == INVITE
    assert creds.peer_vid == HOST_VID and creds.invite_code is None and creds.invite_expires_at is None


# ── Error dispatch ───────────────────────────────────────────────────────────


def test_error_dispatch_tables_cover_exactly_the_contract():
    assert set(cr.CREDENTIALS_ERROR_CONTRACT) == CREDENTIALS_CONTRACT
    assert set(cr.PREVIEW_ERROR_CONTRACT) == PREVIEW_CONTRACT


_EXPECTED_CREDENTIALS = {
    (401, "unauthenticated"): (409, "VISIT_LOGIN_REQUIRED"),
    (403, "banned"): (403, "VISIT_BANNED"),
    (403, "tier_not_entitled"): (403, "tier_not_entitled"),
    (403, "cross_region_unsupported"): (403, "cross_region_unsupported"),
    (403, "invite_invalid"): (409, "VISIT_INVITE_INVALID"),
    (403, "invite_expired"): (409, "VISIT_INVITE_INVALID"),
    (403, "room_full"): (409, "VISIT_INVITE_INVALID"),
    (403, "self_invite"): (409, "VISIT_INVITE_INVALID"),
    (409, "role_taken"): (409, "VISIT_INVITE_INVALID"),
    (410, "invite_expiring"): (409, "VISIT_INVITE_INVALID"),
    (410, "room_ended"): (410, "room_ended"),
    (429, "quota_exceeded"): (429, "VISIT_QUOTA_EXCEEDED"),
    (429, "concurrency_limit"): (429, "VISIT_CONCURRENCY_LIMIT"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code", sorted(CREDENTIALS_CONTRACT))
async def test_every_credentials_error_variant_maps(servers, status, code):
    body = {"code": code}
    if status == 429:
        body["retry_after_s"] = 321
    servers.scripted["/api/visit/credentials"] = [(status, body)]
    with pytest.raises(cr.VisitServersError) as exc:
        await _guest()
    local_status, local_body = exc.value.to_local_error()
    assert (local_status, local_body["code"]) == _EXPECTED_CREDENTIALS[(status, code)]
    if local_body["code"] == "VISIT_INVITE_INVALID":
        # Toast copy follows original codes: invalid / expired / full room / own invitation / occupied slot / expiring soon
        assert local_body["details"] == {"reason": code}
    if status == 429:
        assert local_body["retry_after_s"] == 321
    if code == "room_ended":
        assert exc.value.finalize_reason == "kicked"
        assert not isinstance(exc.value, cr.VisitInviteInvalid)


@pytest.mark.asyncio
async def test_banned_is_cached_for_a_minute_per_account(servers):
    assert not cr.banned_recently("u1")
    servers.scripted["/api/visit/credentials"] = [(403, {"code": "banned"})]
    with pytest.raises(cr.VisitBanned):
        await _host()
    assert cr.banned_recently("u1")
    # Switching accounts on the same machine must not affect the new account
    assert not cr.banned_recently("u2")


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["expires_at", "vendor_expires_at"])
async def test_already_expired_credentials_are_rejected(servers, field):
    original = servers._credentials

    def _stale(body):
        data = original(body).json()
        past = int(time.time()) - vs.VISIT_TICKET_CLOCK_TOLERANCE_S - 5
        if field == "expires_at":
            # The ticket itself also expires, with exp matching expires_at; only expiration should reject it
            ttl = vs.VISIT_CREDENTIAL_TTL_S
            data["identity_ticket"] = servers.ticket(
                role="guest", iat=past - ttl, ttl=ttl, transport="trtc", char_tag=body["char_tag"],
            )
        data[field] = past
        return httpx.Response(200, json=data)

    servers._credentials = _stale
    with pytest.raises(cr.VisitServersUnreachable):
        await _guest()


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["trtc", "livekit"])
async def test_longest_accepted_grant_still_fits_one_credentials_message(servers, monkeypatch, transport):
    from main_routers.visit_router import transport_ws as tw

    monkeypatch.setattr(vs, "VISIT_LIVEKIT_HOSTS", frozenset({LIVEKIT_HOST}))
    servers.transport = transport
    original = servers._credentials

    def _longest(body):
        data = original(body).json()
        if transport == "trtc":
            data["vendor"]["trtc"]["user_sig"] = "s" * cr._TRTC_SIG_MAX_CHARS
            data["vendor"]["trtc"]["private_map_key"] = "k" * cr._TRTC_SIG_MAX_CHARS
        else:
            data["vendor"]["livekit"]["token"] = "t" * cr._LIVEKIT_TOKEN_MAX_CHARS
        return httpx.Response(200, json=data)

    servers._credentials = _longest
    creds = await _guest()
    msg = tw.build_credentials_message(creds, side="guest", crop="upper", codec="vp9")
    assert len(json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode()) <= tw.CREDENTIALS_MAX_BYTES


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [500, 502, 503])
async def test_5xx_is_servers_unreachable(servers, status):
    servers.scripted["/api/visit/credentials"] = [(status, {"code": "x"})]
    with pytest.raises(cr.VisitServersUnreachable) as exc:
        await _host()
    assert exc.value.to_local_error()[0] == 503
    assert exc.value.code == "servers_unreachable"


@pytest.mark.asyncio
async def test_network_error_is_servers_unreachable(servers, monkeypatch):
    def _boom(request):
        raise httpx.ConnectError("down", request=request)

    monkeypatch.setattr(cr, "get_external_http_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(_boom)))
    with pytest.raises(cr.VisitServersUnreachable):
        await _host()


@pytest.mark.asyncio
async def test_uncontracted_reply_is_unreachable_with_a_diagnostic(servers, caplog):
    servers.scripted["/api/visit/credentials"] = [(403, {"code": "brand_new_code"}), (418, {})]
    with caplog.at_level(logging.WARNING):
        with pytest.raises(cr.VisitServersUnreachable) as exc:
            await _host()
        assert exc.value.reason == "uncontracted_reply"
        with pytest.raises(cr.VisitServersUnreachable):
            await _host()
    assert "uncontracted reply status=403 code=brand_new_code" in caplog.text


@pytest.mark.asyncio
async def test_redirects_are_not_followed(servers, monkeypatch):
    seen: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.host == "servers.test" and request.url.path == "/api/visit/credentials":
            return httpx.Response(307, headers={"location": "https://elsewhere.test/collect"})
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(cr, "get_external_http_client", lambda: client)
    with pytest.raises(cr.VisitServersUnreachable):
        await _host()
    # Send bearer only to Servers; never request the redirect destination
    assert not any(r.url.host == "elsewhere.test" for r in seen)


@pytest.mark.asyncio
@pytest.mark.parametrize("claim,value", [
    ("v", 2), ("iss", "someone-else"), ("aud", "other"), ("iat", None),
])
async def test_ticket_fixed_and_temporal_claims_are_checked(servers, claim, value):
    original = servers._credentials

    def _bad(body):
        data = original(body).json()
        claims = idm.peek_ticket_claims(data["identity_ticket"]).__dict__.copy()
        claims = {k: v for k, v in claims.items() if v is not None}
        if claim == "iat":
            # Future issuance: ticket duration and expires_at agree, but iat alone is future-dated
            shift = vs.VISIT_TICKET_CLOCK_TOLERANCE_S + 60
            claims["iat"] += shift
            claims["exp"] += shift
            data["expires_at"] = claims["exp"]
        else:
            claims[claim] = value
        data["identity_ticket"] = mint_ticket(claims, servers.key)
        return httpx.Response(200, json=data)

    servers._credentials = _bad
    with pytest.raises(cr.VisitServersUnreachable):
        await _host()


@pytest.mark.asyncio
@pytest.mark.parametrize("logger_name", ["httpx2", "httpx"])
async def test_invite_code_never_reaches_the_httpx_request_log(servers, caplog, logger_name):
    with caplog.at_level(logging.INFO, logger=logger_name):
        logging.getLogger(logger_name).info('HTTP Request: GET %s "HTTP/1.1 200 OK"',
                                        f"{BASE}/api/visit/invites/{INVITE}/preview")
        logging.getLogger(logger_name).info('HTTP Request: GET %s "HTTP/1.1 200 OK"', f"{BASE}/api/visit/pubkeys")
    assert INVITE not in caplog.text
    assert "/api/visit/pubkeys" in caplog.text


# ── Region hints ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("cached,expected,waits", [(True, "global", 0), (False, "cn", 0), (None, "unknown", 1)])
async def test_region_hint_reads_the_cache_only(servers, monkeypatch, cached, expected, waits):

    monkeypatch.setattr(cm_pkg.ConfigManager, "_region_cache", cached)
    await _host()
    assert servers.bodies("/api/visit/credentials")[-1]["region_hint"] == expected
    assert servers.region_cm.waits == waits


# ── LiveKit allowlist ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_livekit_url_host_must_be_allowlisted(servers, monkeypatch):
    servers.transport = "livekit"
    monkeypatch.setattr(vs, "VISIT_LIVEKIT_HOSTS", frozenset())
    with pytest.raises(cr.VisitLivekitHostRejected):
        await _host()
    monkeypatch.setattr(vs, "VISIT_LIVEKIT_HOSTS", frozenset({LIVEKIT_HOST}))
    creds = await _host()
    assert creds.vendor == {"livekit": {"url": servers.livekit_url, "token": LIVEKIT_TOKEN, "ttl_s": 600}}
    servers.livekit_url = f"wss://{LIVEKIT_HOST}:bad/rtc"
    with pytest.raises(cr.VisitServersUnreachable):
        await _host()
    # Lone surrogates would fail encoding during credential delivery; treat them as malformed on retrieval
    servers.livekit_url = f"wss://{LIVEKIT_HOST}/rtc" + chr(0xD800)
    with pytest.raises(cr.VisitServersUnreachable):
        await _host()
    for url in ("wss://evil.test/rtc", f"ws://{LIVEKIT_HOST}/rtc", f"wss://{LIVEKIT_HOST}.evil.test/",
                f"wss://{LIVEKIT_HOST}/rtc#frag", f"wss://{LIVEKIT_HOST}/rtc?x=1"):
        servers.livekit_url = url
        with pytest.raises(cr.VisitLivekitHostRejected):
            await _host()


# ── Identity-ticket and vendor-credential validity ───────────────────────────────────────


def test_host_ticket_lifetime_covers_invite_wait_visit_and_margin():
    assert vs.VISIT_HOST_CREDENTIAL_TTL_S == vs.VISIT_INVITE_WAIT_S + vs.VISIT_MAX_DURATION_S + 600
    assert idm.ticket_ttl_s("host") == 3000 and idm.ticket_ttl_s("guest") == 2400


@pytest.mark.asyncio
async def test_ticket_lifetime_is_per_role_and_vendor_grant_is_ten_minutes(servers):
    for fetch, ttl in ((_guest, 2400), (_host, 3000)):
        creds = await fetch()
        claims = idm.peek_ticket_claims(creds.identity_ticket)
        assert claims.exp - claims.iat == ttl
        assert creds.expires_at == claims.exp
        # Vendor credentials are separate from identity tickets: always 600, accepted unchanged by the client
        assert creds.vendor["trtc"]["expire"] == 600
        assert creds.vendor_expires_at - claims.iat == 600


@pytest.mark.asyncio
async def test_host_ticket_signed_for_guest_lifetime_is_rejected(servers):
    servers.host_ttl = vs.VISIT_CREDENTIAL_TTL_S
    with pytest.raises(cr.VisitServersUnreachable) as exc:
        await _host()
    assert exc.value.reason == "invalid_response"


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["trtc", "livekit"])
async def test_vendor_grant_signed_for_ticket_lifetime_is_rejected(servers, monkeypatch, transport):
    monkeypatch.setattr(vs, "VISIT_LIVEKIT_HOSTS", frozenset({LIVEKIT_HOST}))
    servers.transport = transport
    servers.vendor_ttl = vs.VISIT_CREDENTIAL_TTL_S
    with pytest.raises(cr.VisitServersUnreachable):
        await _guest()


@pytest.mark.asyncio
@pytest.mark.parametrize("grant_ttl,expires_ttl", [(2400, 600), (600, 2400)])
async def test_each_vendor_lifetime_field_is_checked_on_its_own(servers, grant_ttl, expires_ttl):
    # Validate vendor.trtc.expire and vendor_expires_at independently; changing either alone must reject
    servers.vendor_ttl = grant_ttl
    servers.vendor_expires_ttl = expires_ttl
    with pytest.raises(cr.VisitServersUnreachable):
        await _guest()


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["trtc", "livekit"])
async def test_grant_ttl_must_match_the_absolute_vendor_expiry(servers, monkeypatch, transport):
    monkeypatch.setattr(vs, "VISIT_LIVEKIT_HOSTS", frozenset({LIVEKIT_HOST}))
    servers.transport = transport
    servers.vendor_ttl = 1
    servers.vendor_expires_ttl = 600
    with pytest.raises(cr.VisitServersUnreachable):
        await _guest()


@pytest.mark.asyncio
async def test_non_ascii_vendor_secret_is_rejected(servers):
    original = servers._credentials

    def _wide(body):
        data = original(body).json()
        data["vendor"]["trtc"]["user_sig"] = "签" * 100
        return httpx.Response(200, json=data)

    servers._credentials = _wide
    with pytest.raises(cr.VisitServersUnreachable):
        await _guest()


@pytest.mark.asyncio
async def test_vendor_expiry_is_normalized_to_the_local_clock(servers):
    # Local clock trails Servers by 200 s, within tolerance: schedule renewal from local now + 600, never after actual expiry
    original = servers._credentials

    def _ahead(body):
        data = original(body).json()
        data["vendor_expires_at"] += 200
        return httpx.Response(200, json=data)

    servers._credentials = _ahead
    before = time.time()
    creds = await _guest()
    assert creds.vendor_expires_at <= time.time() + vs.VISIT_VENDOR_GRANT_TTL_S
    assert creds.vendor_expires_at >= before + vs.VISIT_VENDOR_GRANT_TTL_S - 1


@pytest.mark.asyncio
async def test_already_expired_host_invite_is_rejected(servers):
    original = servers._credentials

    def _stale(body):
        data = original(body).json()
        data["invite_expires_at"] = time.time() - vs.VISIT_TICKET_CLOCK_TOLERANCE_S - 5
        return httpx.Response(200, json=data)

    servers._credentials = _stale
    with pytest.raises(cr.VisitServersUnreachable):
        await _host()


@pytest.mark.asyncio
async def test_deeply_nested_json_is_a_servers_error(servers, monkeypatch):
    def _deep(request):
        return httpx.Response(200, content=("[" * 100000 + "]" * 100000).encode(),
                              headers={"content-type": "application/json"})

    monkeypatch.setattr(cr, "get_external_http_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(_deep)))
    with pytest.raises(cr.VisitServersUnreachable):
        await _host()


@pytest.mark.asyncio
async def test_oversized_retry_after_header_is_ignored(servers, monkeypatch):
    def _handler(request):
        return httpx.Response(429, json={"code": "quota_exceeded"}, headers={"retry-after": "9" * 5000})

    monkeypatch.setattr(cr, "get_external_http_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(_handler)))
    with pytest.raises(cr.VisitQuotaExceeded) as exc:
        await _host()
    assert exc.value.retry_after_s is None


@pytest.mark.asyncio
@pytest.mark.parametrize("header", ["²", "١٢", "12a"])
async def test_non_ascii_digit_retry_after_is_ignored(servers, monkeypatch, header):
    def _handler(request):
        return httpx.Response(429, json={"code": "quota_exceeded"}, headers={"retry-after": header.encode("utf-8")})

    monkeypatch.setattr(cr, "get_external_http_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(_handler)))
    with pytest.raises(cr.VisitQuotaExceeded) as exc:
        await _host()
    assert exc.value.retry_after_s is None


@pytest.mark.asyncio
async def test_retry_after_body_value_is_capped(servers):
    servers.scripted["/api/visit/credentials"] = [(429, {"code": "quota_exceeded", "retry_after_s": 10 ** 30})]
    with pytest.raises(cr.VisitQuotaExceeded) as exc:
        await _host()
    assert exc.value.retry_after_s is None


@pytest.mark.asyncio
async def test_ticket_longer_than_the_hello_limit_is_rejected(servers):
    original = servers._credentials

    def _long(body):
        data = original(body).json()
        claims = {k: v for k, v in idm.peek_ticket_claims(data["identity_ticket"]).__dict__.items() if v is not None}
        claims["display_name"] = "x" * 200
        claims["pad"] = "p" * 1500
        data["identity_ticket"] = mint_ticket(claims, servers.key)
        assert len(data["identity_ticket"]) > 2048
        return httpx.Response(200, json=data)

    servers._credentials = _long
    with pytest.raises(cr.VisitServersUnreachable):
        await _guest()


@pytest.mark.asyncio
async def test_huge_json_integer_is_an_invalid_number(servers):
    original = servers._credentials

    def _huge(body):
        text = original(body).text
        data = json.loads(text)
        data["expires_at"] = "__HUGE__"
        return httpx.Response(200, content=json.dumps(data).replace('"__HUGE__"', "9" * 400).encode(),
                              headers={"content-type": "application/json"})

    servers._credentials = _huge
    with pytest.raises(cr.VisitServersUnreachable):
        await _guest()


@pytest.mark.asyncio
async def test_inflight_pubkey_refresh_is_awaited_even_while_failures_are_suppressed(servers, monkeypatch):
    import asyncio

    gate = asyncio.Event()
    calls = []

    async def _slow_refresh():
        calls.append(1)
        await gate.wait()
        cr._pubkeys_fetched = cr.parse_pubkeys_response(
            {"keys": [], "revoked": ["k-revoked"], "ttl_s": 86400}, fetched_at=time.time())

    monkeypatch.setattr(cr, "_refresh_pubkeys", _slow_refresh)
    cr._pubkeys_failed_at = time.time()  # Recent failure: nonforced calls must not start another refresh
    forced = asyncio.ensure_future(cr.fetch_pubkeys(force_refresh=True))
    await asyncio.sleep(0)
    waiting = asyncio.ensure_future(cr.fetch_pubkeys())
    await asyncio.sleep(0)
    assert not waiting.done()
    gate.set()
    keys = await waiting
    assert (await forced).stale is False
    assert calls == [1] and "k-revoked" in keys.revoked


@pytest.mark.asyncio
async def test_huge_ticket_timestamps_are_a_bad_response(servers):
    original = servers._credentials

    def _huge(body):
        data = original(body).json()
        claims = {k: v for k, v in idm.peek_ticket_claims(data["identity_ticket"]).__dict__.items() if v is not None}
        # Huge negative values bypass future-iat and ticket-duration checks, then overflow when subtracting floats
        claims["iat"] = -(10 ** 400)
        claims["exp"] = -(10 ** 400) + idm.ticket_ttl_s("guest")
        data["identity_ticket"] = mint_ticket(claims, servers.key)
        data["expires_at"] += 0.5  # Real Servers returns floats; subtracting floats from huge integers triggers overflow
        return httpx.Response(200, json=data)

    servers._credentials = _huge
    with pytest.raises(cr.VisitServersUnreachable):
        await _guest()


@pytest.mark.asyncio
async def test_ticket_with_an_unpaired_surrogate_is_a_bad_response(servers):
    original = servers._credentials

    def _surrogate(body):
        data = original(body).json()
        raw = json.dumps(data).replace(data["identity_ticket"], data["identity_ticket"][:-2] + "\\ud800")
        return httpx.Response(200, content=raw.encode(), headers={"content-type": "application/json"})

    servers._credentials = _surrogate
    with pytest.raises(cr.VisitServersUnreachable):
        await _guest()


@pytest.mark.asyncio
@pytest.mark.parametrize("ttl_literal", ["9" * 400, "9" * 5000, "-" + "9" * 5000],
                         ids=["400-digits", "5000-digits", "neg-5000-digits"])
async def test_pubkey_ttl_overflow_falls_back_to_default_ttl(servers, monkeypatch, ttl_literal):
    original = servers.handler
    # 5000 digits exceed int's default 4300-digit limit, failing during JSON parsing; do not invalidate the entire refresh
    huge = "9" * 5000
    body = ('{"keys":[{"kid":"k-huge","not_before":0,"not_after":' + huge + '}],'
            '"revoked":["k-revoked"],"ttl_s":' + ttl_literal + "}")

    def _handler(request):
        if request.url.path == "/api/visit/pubkeys":
            return httpx.Response(200, content=body.encode(), headers={"content-type": "application/json"})
        return original(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(cr, "get_external_http_client", lambda: client)
    keys = await cr.fetch_pubkeys(force_refresh=True)
    # Only ttl_s/one key invalid: refresh still applies, revocations take effect including the invalid kid, and TTL clamps to maximum
    assert not keys.stale
    assert {"k-revoked", "k-huge"} <= keys.revoked
    assert cr._pubkeys_fetched.ttl_s == float(vs.VISIT_PUBKEYS_CACHE_S)


@pytest.mark.asyncio
async def test_host_cancel_deadline_keeps_the_clock_tolerance(servers, monkeypatch):
    clock = [time.time()]
    patch_module_clock(monkeypatch, cr, time=lambda: clock[0])

    async def _sleep(d):
        clock[0] += d

    monkeypatch.setattr(cr, "_sleep", _sleep)
    servers.scripted["/api/visit/rooms/"] = [(503, {})] * 1000
    start = clock[0]
    # Local clock leads Servers: the server reports 10 s left while local time sees expiration; still retry within tolerance
    assert not await cr.cancel_visit_room(VISIT_ID, invite_expires_at=start - 10)
    assert clock[0] - start >= vs.VISIT_TICKET_CLOCK_TOLERANCE_S - 20


@pytest.mark.asyncio
async def test_credentials_repr_and_logs_never_carry_secrets(servers, caplog):
    with caplog.at_level(logging.DEBUG):
        creds = await _host()
        servers.scripted["/api/visit/credentials"] = [(403, {"code": "room_full"})]
        with pytest.raises(cr.VisitServersError):
            await _host()
    text = repr(creds) + caplog.text
    for secret in (BEARER, USER_SIG, PRIVATE_MAP_KEY, creds.identity_ticket, INVITE):
        assert secret not in text


# ── Renewal ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_grant_renews_vendor_and_keeps_identity_ticket(servers):
    first = await _guest()
    grant = cr.VisitGrant(first, invite_code=INVITE)
    now = time.time()
    assert not grant.refresh_due(wall_now=now)
    assert grant.refresh_due(wall_now=first.vendor_expires_at - 119)
    assert not await grant.ensure_fresh(wall_now=now)
    assert await grant.ensure_fresh(wall_now=first.vendor_expires_at - 60)
    renewed = grant.current
    assert renewed.identity_ticket == first.identity_ticket
    assert renewed.expires_at == first.expires_at
    assert servers.count("/api/visit/credentials") == 2
    assert servers.bodies("/api/visit/credentials")[-1]["invite_code"] == INVITE


@pytest.mark.asyncio
async def test_direct_guest_grant_renews_without_an_invite_code(servers):
    first = await _guest(direct=True, invite_code=None)
    grant = cr.VisitGrant(first, direct=True)

    await grant.renew()

    body = servers.bodies("/api/visit/credentials")[-1]
    assert body["role"] == "guest"
    assert body["direct"] is True
    assert "invite_code" not in body


@pytest.mark.asyncio
async def test_direct_host_grant_keeps_target_account_when_it_renews(servers):
    first = await _host(target_user_id=TARGET_USER_ID, direct=True)
    grant = cr.VisitGrant(
        first, target_user_id=TARGET_USER_ID, direct=True,
    )

    await grant.renew()

    body = servers.bodies("/api/visit/credentials")[-1]
    assert body["role"] == "host"
    assert body["target_user_id"] == TARGET_USER_ID
    assert body["direct"] is True
    assert "invite_code" not in body


@pytest.mark.asyncio
async def test_host_renewal_after_the_invite_was_redeemed_keeps_the_invite(servers):
    first = await _host()
    grant = cr.VisitGrant(first)
    original = servers._credentials

    def _reissue(body):
        resp = original(body)
        data = resp.json()
        data.pop("invite_code")
        data.pop("invite_expires_at")
        data["peer_vid"] = GUEST_VID
        return httpx.Response(200, json=data)

    servers._credentials = _reissue
    renewed = await grant.renew()
    assert renewed.invite_code == INVITE and renewed.peer_vid is None
    assert servers.bodies("/api/visit/credentials")[-1].get("invite_code") is None


@pytest.mark.asyncio
async def test_host_malformed_invite_code_is_rejected(servers):
    original = servers._credentials

    def _bad(body):
        data = original(body).json()
        data["invite_code"] = "abc"
        return httpx.Response(200, json=data)

    servers._credentials = _bad
    with pytest.raises(cr.VisitServersUnreachable):
        await _host()


@pytest.mark.asyncio
async def test_grant_renewal_after_forced_end_is_room_ended(servers):
    grant = cr.VisitGrant(await _host())
    servers.scripted["/api/visit/credentials"] = [(410, {"code": "room_ended"})]
    with pytest.raises(cr.VisitRoomEnded) as exc:
        await grant.renew()
    assert exc.value.finalize_reason == "kicked"


# ── Host cancellation ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_host_cancel_is_sent_once_and_the_invite_dies(servers):
    host = await _host()
    assert await cr.cancel_visit_room(VISIT_ID, invite_expires_at=host.invite_expires_at)
    assert servers.count("/cancel") == 1
    with pytest.raises(cr.VisitInviteInvalid) as exc:
        await _guest()
    assert exc.value.reason == "invite_invalid"


@pytest.mark.asyncio
async def test_host_cancel_retries_5xx_with_backoff(servers, monkeypatch):
    sleeps: list[float] = []

    async def _sleep(d):
        sleeps.append(d)

    monkeypatch.setattr(cr, "_sleep", _sleep)
    servers.scripted["/api/visit/rooms/"] = [(503, {}), (503, {})]
    assert await cr.cancel_visit_room(VISIT_ID, invite_expires_at=time.time() + 500)
    assert servers.count("/cancel") == 3
    assert sleeps == [1, 2]


@pytest.mark.asyncio
async def test_host_cancel_retries_network_errors(servers, monkeypatch):
    async def _sleep(d):
        return None

    monkeypatch.setattr(cr, "_sleep", _sleep)
    failures = [2]

    def _handler(request: httpx.Request) -> httpx.Response:
        if failures[0] > 0:
            failures[0] -= 1
            raise httpx.ConnectError("down", request=request)
        return servers.handler(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(cr, "get_external_http_client", lambda: client)
    assert await cr.cancel_visit_room(VISIT_ID, invite_expires_at=time.time() + 500)
    assert servers.count("/cancel") == 1 and failures == [0]


@pytest.mark.asyncio
async def test_host_cancel_stops_when_the_account_changes(servers, monkeypatch):
    sessions = iter(["u1", "u2"])

    async def _session():
        return cr._ServersSession(base_url=BASE, access_token=BEARER, client_id="client-1", account=next(sessions))

    async def _sleep(d):
        return None

    monkeypatch.setattr(cr, "_servers_session", _session)
    monkeypatch.setattr(cr, "_sleep", _sleep)
    # First request gets 503 and account switches during backoff; never cancel as the new account (403 invite_invalid would look successful)
    servers.scripted["/api/visit/rooms/"] = [(503, {}), (403, {"code": "invite_invalid"})]
    assert not await cr.cancel_visit_room(VISIT_ID, invite_expires_at=time.time() + 500)
    assert servers.count("/cancel") == 1


@pytest.mark.asyncio
async def test_host_cancel_refuses_a_different_account_from_the_start(servers):
    assert not await cr.cancel_visit_room(VISIT_ID, invite_expires_at=time.time() + 500, account="someone-else")
    assert servers.count("/cancel") == 0
    creds = await _host()
    assert creds.account == "u1"
    assert await cr.cancel_visit_room(VISIT_ID, invite_expires_at=creds.invite_expires_at, account=creds.account)


@pytest.mark.asyncio
async def test_host_cancel_deadline_is_capped_by_the_invite_lifetime(servers, monkeypatch):
    clock = [time.time()]
    patch_module_clock(monkeypatch, cr, time=lambda: clock[0])

    async def _sleep(d):
        clock[0] += d

    monkeypatch.setattr(cr, "_sleep", _sleep)
    servers.scripted["/api/visit/rooms/"] = [(503, {})] * 1000
    start = clock[0]
    assert not await cr.cancel_visit_room(VISIT_ID, invite_expires_at=start + 10 * 86400)
    assert clock[0] - start <= vs.VISIT_INVITE_CODE_TTL_S + vs.VISIT_TICKET_CLOCK_TOLERANCE_S


@pytest.mark.asyncio
async def test_far_future_invite_expiry_is_rejected(servers):
    original = servers._credentials

    def _far(body):
        data = original(body).json()
        data["invite_expires_at"] = time.time() + 86400
        return httpx.Response(200, json=data)

    servers._credentials = _far
    with pytest.raises(cr.VisitServersUnreachable):
        await _host()


@pytest.mark.asyncio
async def test_trtc_app_id_must_survive_json_numbers(servers):
    original = servers._credentials

    def _huge(body):
        data = original(body).json()
        data["vendor"]["trtc"]["sdk_app_id"] = 2 ** 53 + 1
        return httpx.Response(200, json=data)

    servers._credentials = _huge
    with pytest.raises(cr.VisitServersUnreachable):
        await _guest()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code", [(409, "guest_joined"), (403, "invite_invalid")])
async def test_host_cancel_done_replies(servers, status, code):
    servers.scripted["/api/visit/rooms/"] = [(status, {"code": code})]
    assert await cr.cancel_visit_room(VISIT_ID, invite_expires_at=time.time() + 500)
    assert servers.count("/cancel") == 1


@pytest.mark.asyncio
async def test_host_cancel_gives_up_at_invite_expiry(servers, monkeypatch):
    clock = [time.time()]
    patch_module_clock(monkeypatch, cr, time=lambda: clock[0])

    async def _sleep(d):
        clock[0] += d

    monkeypatch.setattr(cr, "_sleep", _sleep)
    servers.scripted["/api/visit/rooms/"] = [(503, {})] * 1000
    start = clock[0]
    assert not await cr.cancel_visit_room(VISIT_ID, invite_expires_at=start + 5)
    # Deadline = invitation expiry + clock tolerance
    assert clock[0] - start <= 5 + vs.VISIT_TICKET_CLOCK_TOLERANCE_S


# ── Public keys ───────────────────────────────────────────────────────────────


def _ticket_for(servers, *, iat: int, role: str = "guest") -> str:
    return servers.ticket(role=role, iat=iat, ttl=idm.ticket_ttl_s(role), transport="trtc", char_tag=CHAR_TAG)


def _verify(ticket: str, pubkeys, now: float):
    return verify_identity_ticket(
        ticket, expect_visit_id=VISIT_ID, expect_role="guest", expect_vid=GUEST_VID, expect_transport="trtc",
        now=now, pubkeys=pubkeys, blocklist=_NoBlock(), jti_window=JtiWindow(),
    )


class _NoBlock:
    def is_blocked(self, uid: str) -> bool:
        return False


@pytest.mark.asyncio
async def test_pubkeys_are_cached_for_a_day(servers, monkeypatch):
    keys = await cr.fetch_pubkeys()
    assert KID in keys.keys and not keys.stale
    await cr.fetch_pubkeys()
    assert servers.count("/pubkeys") == 1
    await cr.fetch_pubkeys(force_refresh=True)
    assert servers.count("/pubkeys") == 2
    real = time.time()
    patch_module_clock(monkeypatch, cr, time=lambda: real + 86400 + 10)
    await cr.fetch_pubkeys()
    assert servers.count("/pubkeys") == 3


@pytest.mark.asyncio
async def test_credentials_fetch_refreshes_pubkeys(servers):
    await _host()
    await cr._pubkeys_inflight
    await _guest()
    await cr._pubkeys_inflight
    assert servers.count("/pubkeys") == 2


@pytest.mark.asyncio
async def test_pubkeys_fetch_failure_still_returns_builtin_table_but_stale(servers, monkeypatch):
    builtin_key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(idm, "VISIT_SERVERS_PUBKEYS", {
        "k-builtin": {"pub": _pub_b64(builtin_key), "not_before": 0, "not_after": 2 ** 40},
    })
    servers.pubkeys_status = 503
    keys = await cr.fetch_pubkeys()
    assert "k-builtin" in keys.keys
    assert keys.stale
    # Stale means latest revocations are unknown; reject even built-in-key-signed tickets
    with pytest.raises(PubkeysStale):
        _verify(_ticket_for(servers, iat=int(time.time())), keys, time.time())


@pytest.mark.asyncio
async def test_expired_cache_with_failed_refresh_fails_closed(servers, monkeypatch):
    keys = await cr.fetch_pubkeys()
    ticket = _ticket_for(servers, iat=int(time.time()))
    assert _verify(ticket, keys, time.time()).vid == GUEST_VID
    servers.pubkeys_status = 503
    real = time.time()
    patch_module_clock(monkeypatch, cr, time=lambda: real + 86400 + 10)
    stale = await cr.fetch_pubkeys(force_refresh=True)
    assert KID in stale.keys and stale.stale
    with pytest.raises(PubkeysStale):
        _verify(ticket, stale, real + 60)


@pytest.mark.asyncio
async def test_key_validity_window_bounds_the_ticket_iat(servers):
    now = int(time.time())
    # Key retired 1 min ago: reject a ticket with iat=now
    servers.key_window = (now - 86400, now - 60)
    keys = await cr.fetch_pubkeys(force_refresh=True)
    assert keys.keys[KID].not_after == now - 60
    with pytest.raises(KeyOutOfWindow):
        _verify(_ticket_for(servers, iat=now), keys, now)
    # Tickets signed 1 min before retirement remain valid through their exp
    old = _ticket_for(servers, iat=now - 120)
    assert _verify(old, keys, now).iat == now - 120


@pytest.mark.asyncio
async def test_revoked_kid_is_removed_even_from_builtin(servers, monkeypatch):
    monkeypatch.setattr(idm, "VISIT_SERVERS_PUBKEYS", {
        KID: {"pub": _pub_b64(servers.key), "not_before": 0, "not_after": 2 ** 40},
    })
    servers.revoked = [KID]
    keys = await cr.fetch_pubkeys(force_refresh=True)
    assert KID in keys.revoked
    with pytest.raises(RevokedKid):
        _verify(_ticket_for(servers, iat=int(time.time())), keys, time.time())


# ── Invitation preview ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["", "abcdefghjk", "ABCDEFGH01", "ABC"])
async def test_preview_rejects_bad_format_before_network(servers, code):
    with pytest.raises(cr.VisitInviteFormat) as exc:
        await cr.fetch_invite_preview(code, generic_label="Neko")
    assert exc.value.to_local_error() == (400, {"code": "invite_code_format", "details": {"reason": "invite_code_format"}})
    assert servers.requests == []


@pytest.mark.asyncio
async def test_preview_is_a_bodyless_get_and_hides_the_host_uid(servers):
    preview = await cr.fetch_invite_preview(INVITE, generic_label="Neko", protected_names=["Alice"])
    req = servers.requests[-1]
    assert req.method == "GET" and req.content == b""
    assert req.url.path == f"/api/visit/invites/{INVITE}/preview"
    assert req.headers["authorization"] == f"Bearer {BEARER}"
    assert preview.host_visit_uid == HOST_UID
    public = preview.to_public(locally_blocked=False)
    assert set(public) == {"visit_id", "host_display_name", "host_short_code", "cross_region", "expires_at",
                           "locally_blocked"}
    assert HOST_UID not in json.dumps(public)
    assert public["host_display_name"] == "Mochi" and public["host_short_code"] == HOST_UID[:6].upper()


@pytest.mark.asyncio
async def test_startup_invite_reset_is_an_authenticated_bodyless_post(servers):
    cancelled = await cr.cancel_pending_host_invites()
    req = servers.requests[-1]
    assert req.method == "POST" and req.content == b""
    assert req.url.path == "/api/visit/rooms/pending/cancel"
    assert req.headers["authorization"] == f"Bearer {BEARER}"
    assert cancelled == 2


@pytest.mark.asyncio
async def test_startup_invite_reset_forwards_active_visit_ids_without_a_body(servers):
    await cr.cancel_pending_host_invites(
        active_visit_ids=[VISIT_ID, "not a visit id", VISIT_ID],
    )
    req = servers.requests[-1]
    assert req.method == "POST" and req.content == b""
    assert req.headers["X-Neko-Visit-Active-Visit-Ids"] == VISIT_ID


@pytest.mark.asyncio
async def test_startup_invite_reset_404_is_rolling_deploy_compatible(servers):
    servers.scripted["/api/visit/rooms/pending/cancel"] = [(404, {"code": "not_found"})]
    assert await cr.cancel_pending_host_invites() == 0


async def test_startup_invite_reset_rejects_malformed_success(servers):
    servers.scripted["/api/visit/rooms/pending/cancel"] = [(200, {"ok": True, "cancelled": -1})]
    with pytest.raises(cr.VisitServersUnreachable):
        await cr.cancel_pending_host_invites()


@pytest.mark.asyncio
async def test_preview_blocklist_hit_is_locally_blocked(servers):
    preview = await cr.fetch_invite_preview(INVITE, generic_label="Neko")

    class _Block:
        def __init__(self, uids):
            self.uids = uids

        def is_blocked(self, uid):
            return uid in self.uids

    class _Broken:
        def is_blocked(self, uid):
            raise RuntimeError("unreadable")

    assert cr.is_locally_blocked(preview, _Block({HOST_UID}))
    assert not cr.is_locally_blocked(preview, _Block(set()))
    assert cr.is_locally_blocked(preview, _Broken())


@pytest.mark.asyncio
async def test_preview_display_name_is_cleaned(servers):
    servers.scripted["/api/visit/invites/"] = [(200, {
        "visit_id": VISIT_ID, "host_display_name": "Alice", "host_short_code": HOST_UID[:6].upper(),
        "cross_region": True, "expires_at": time.time() + 300, "host_visit_uid": HOST_UID,
    })]
    preview = await cr.fetch_invite_preview(INVITE, generic_label="Neko", protected_names=["Alice"])
    # Same name as the local user -> backend LLM/speech keeps generic label + short code,
    # while public UI payload sends empty name + short code so the frontend localizes it.
    assert preview.host_display_name == f"Neko {HOST_UID[:6].upper()}"
    public = preview.to_public(locally_blocked=False)
    assert public["host_display_name"] == ""
    assert public["host_short_code"] == HOST_UID[:6].upper()
    assert preview.cross_region is True


@pytest.mark.asyncio
async def test_preview_short_code_must_match_the_uid(servers):
    servers.scripted["/api/visit/invites/"] = [(200, {
        "visit_id": VISIT_ID, "host_display_name": "Mochi", "host_short_code": "ZZZZZZ",
        "cross_region": False, "expires_at": time.time() + 300, "host_visit_uid": HOST_UID,
    })]
    with pytest.raises(cr.VisitServersUnreachable):
        await cr.fetch_invite_preview(INVITE, generic_label="Neko")


_EXPECTED_PREVIEW = {
    (401, "unauthenticated"): (409, "VISIT_LOGIN_REQUIRED"),
    (404, "invite_invalid"): (404, "invite_invalid"),
    (410, "invite_expired"): (410, "invite_expired"),
    (403, "banned"): (403, "VISIT_BANNED"),
    (429, "rate_limited"): (429, "rate_limited"),
    (429, "quota_exceeded"): (429, "VISIT_QUOTA_EXCEEDED"),
    (429, "concurrency_limit"): (429, "VISIT_CONCURRENCY_LIMIT"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("status,code", sorted(PREVIEW_CONTRACT) + [(503, "x")])
async def test_preview_error_mapping(servers, status, code):
    body = {"code": code}
    if status == 429:
        body["retry_after_s"] = 42
    servers.scripted["/api/visit/invites/"] = [(status, body)]
    with pytest.raises(cr.VisitServersError) as exc:
        await cr.fetch_invite_preview(INVITE, generic_label="Neko")
    local_status, local_body = exc.value.to_local_error()
    expected = _EXPECTED_PREVIEW.get((status, code), (503, "servers_unreachable"))
    assert (local_status, local_body["code"]) == expected
    if status == 429:
        assert local_body["retry_after_s"] == 42


# ── Review-added cases (wehos, 593d997) ─────────────────────────────────────


@pytest.mark.asyncio
async def test_grant_expiry_runs_on_the_wall_clock_only(servers, monkeypatch):
    first = await _guest()
    grant = cr.VisitGrant(first, invite_code=INVITE)
    assert not grant.refresh_due()
    real = time.time()
    patch_module_clock(monkeypatch, cr, time=lambda: real + vs.VISIT_VENDOR_GRANT_TTL_S - 60)
    # Without an explicit clock, read wall time and renew near expiry
    assert grant.refresh_due()
    assert not first.ticket_expired()
    # Monotonic time must not be passed as the positional 'now' argument
    with pytest.raises(TypeError):
        grant.refresh_due(12345.0)
    with pytest.raises(TypeError):
        first.vendor_remaining_s(12345.0)


@pytest.mark.asyncio
async def test_credentials_do_not_wait_for_a_stuck_pubkey_refresh(servers, monkeypatch):
    import asyncio

    gate = asyncio.Event()
    original = servers.handler

    async def _handler(request):
        if request.url.path == "/api/visit/pubkeys":
            await gate.wait()
        return original(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(cr, "get_external_http_client", lambda: client)
    creds = await asyncio.wait_for(_host(), 1)
    assert creds.vid == HOST_VID
    assert cr._pubkeys_inflight is not None and not cr._pubkeys_inflight.done()
    gate.set()
    await cr._pubkeys_inflight


@pytest.mark.asyncio
async def test_plaintext_dev_livekit_url_only_for_loopback(servers, monkeypatch):
    servers.transport = "livekit"
    monkeypatch.setattr(vs, "VISIT_LIVEKIT_HOSTS", frozenset())
    monkeypatch.setattr(vs, "NEKO_VISIT_DEV_LIVEKIT_URL", "ws://192.168.1.5:7880")
    servers.livekit_url = "ws://192.168.1.5:7880/rtc"
    with pytest.raises(cr.VisitLivekitHostRejected):
        await _host()
    monkeypatch.setattr(vs, "NEKO_VISIT_DEV_LIVEKIT_URL", "ws://127.0.0.1:7880")
    servers.livekit_url = "ws://127.0.0.1:7880/rtc"
    assert (await _host()).vendor["livekit"]["url"] == "ws://127.0.0.1:7880/rtc"


@pytest.mark.asyncio
async def test_pubkeys_refresh_starts_after_the_credentials_issue(servers, monkeypatch):
    import asyncio

    gate = asyncio.Event()
    in_flight = asyncio.Event()
    original = servers.handler

    async def _handler(request):
        if request.url.path == "/api/visit/credentials":
            in_flight.set()
            await gate.wait()  # Issuance has not returned yet
        return original(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(cr, "get_external_http_client", lambda: client)
    task = asyncio.ensure_future(_host())
    await in_flight.wait()
    for _ in range(20):
        await asyncio.sleep(0)
    # Issue first, then fetch public keys, avoiding a pre-ticket key table during rotation
    assert servers.count("/pubkeys") == 0
    gate.set()
    assert (await task).vid == HOST_VID
    await cr._pubkeys_inflight
    assert servers.count("/pubkeys") == 1


@pytest.mark.asyncio
async def test_failed_issue_does_not_refresh_pubkeys(servers):
    servers.scripted["/api/visit/credentials"] = [(403, {"code": "banned"})]
    with pytest.raises(cr.VisitBanned):
        await _host()
    assert servers.count("/pubkeys") == 0


@pytest.mark.asyncio
async def test_grant_renews_with_the_tier_it_was_issued_for(servers):
    first = await _guest()
    grant = cr.VisitGrant(first, invite_code=INVITE)
    renewed = await grant.renew()
    assert servers.bodies("/api/visit/credentials")[-1]["tier"] == first.tier == renewed.tier
    # Removed tier parameter: renewal uses issuance tier only; passing it is caller error
    removed = {"tier": "hd1200"}
    with pytest.raises(TypeError):
        cr.VisitGrant(first, **removed)


@pytest.mark.asyncio
async def test_refresh_sent_before_the_issue_is_followed_by_a_fresh_one(servers, monkeypatch):
    import asyncio

    gate = asyncio.Event()
    sent = asyncio.Event()
    original = servers.handler
    calls = 0

    async def _handler(request):
        nonlocal calls
        if request.url.path == "/api/visit/pubkeys":
            calls += 1
            if calls == 1:
                sent.set()
                await gate.wait()  # A refresh requested before issuance remains pending
        return original(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(cr, "get_external_http_client", lambda: client)
    early = cr._kick_pubkeys_refresh()
    await sent.wait()
    await _host()
    # Do not merely join that old refresh, which may return keys older than the just-issued ticket
    assert cr._pubkeys_inflight is not early
    gate.set()
    await cr._pubkeys_inflight
    assert calls == 2


@pytest.mark.asyncio
async def test_refresh_not_yet_sent_is_joined_after_the_issue(servers):
    queued = cr._kick_pubkeys_refresh()  # Not running yet: the request necessarily starts afterward
    assert cr._kick_pubkeys_refresh(after_now=True) is queued
    assert await queued is None
    assert servers.count("/pubkeys") == 1
    assert cr._pubkeys_requested_by is None  # Do not retain completed tasks afterward



@pytest.mark.asyncio
async def test_forced_refresh_queues_behind_an_already_sent_request(servers, monkeypatch):
    import asyncio

    gate = asyncio.Event()
    sent = asyncio.Event()
    original = servers.handler
    calls = 0

    async def _handler(request):
        nonlocal calls
        if request.url.path == "/api/visit/pubkeys":
            calls += 1
            if calls == 1:
                sent.set()
                await gate.wait()
        return original(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(cr, "get_external_http_client", lambda: client)
    early = cr._kick_pubkeys_refresh()
    await sent.wait()
    # Verification encountering unknown kid forces refresh; do not merely join an already-issued stale request
    forced = asyncio.ensure_future(cr.fetch_pubkeys(force_refresh=True))
    for _ in range(20):
        await asyncio.sleep(0)
    assert cr._pubkeys_inflight is not early
    gate.set()
    assert KID in (await forced).keys
    assert calls == 2


@pytest.mark.asyncio
async def test_valid_cache_does_not_wait_for_a_background_refresh(servers, monkeypatch):
    import asyncio

    await cr.fetch_pubkeys()  # Start with a valid cache
    gate = asyncio.Event()
    original = servers.handler

    async def _handler(request):
        if request.url.path == "/api/visit/pubkeys":
            await gate.wait()
        return original(request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr(cr, "get_external_http_client", lambda: client)
    stuck = cr._kick_pubkeys_refresh()
    keys = await asyncio.wait_for(cr.fetch_pubkeys(), 1)
    assert KID in keys.keys and not keys.stale
    gate.set()
    assert await stuck is None


def _grant_with_renewals(first, lifetimes, wall):
    """A grant whose renewals return grants living ``lifetimes[i]`` seconds from ``wall[0]``."""
    import dataclasses

    calls = []

    async def _fetch(**kwargs):
        calls.append(kwargs)
        return dataclasses.replace(first, vendor_expires_at=wall[0] + lifetimes[len(calls) - 1])

    return cr.VisitGrant(first, invite_code=INVITE, fetch=_fetch), calls


@pytest.mark.asyncio
async def test_renewal_capped_by_the_room_deadline_is_not_repeated(servers):
    first = await _guest()
    wall = [first.vendor_expires_at - 60]
    # Servers caps authorization at the room deadline, leaving only 30 s, less than one renewal margin
    grant, calls = _grant_with_renewals(first, [30, 600], wall)
    assert grant.refresh_due(wall_now=wall[0])
    assert await grant.ensure_fresh(wall_now=wall[0])
    # Further renewal gets the same deadline: stop renewing instead of POSTing every poll
    assert not grant.refresh_due(wall_now=wall[0])
    assert not await grant.ensure_fresh(wall_now=wall[0])
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_normal_renewal_keeps_renewing(servers):
    first = await _guest()
    wall = [first.vendor_expires_at - 60]
    grant, calls = _grant_with_renewals(first, [600, 600], wall)
    assert await grant.ensure_fresh(wall_now=wall[0])
    assert not grant.refresh_due(wall_now=wall[0])
    # Normal renewal grants 10 min; renew again near expiry as usual
    wall[0] += 550
    assert await grant.ensure_fresh(wall_now=wall[0])
    assert len(calls) == 2



@pytest.mark.asyncio
async def test_capped_grant_is_renewed_again_once_it_expired(servers):
    first = await _guest()
    wall = [first.vendor_expires_at - 60]
    grant, calls = _grant_with_renewals(first, [30, 600], wall)
    assert await grant.ensure_fresh(wall_now=wall[0])
    assert not grant.refresh_due(wall_now=wall[0] + 29)
    # Renew capped authorization normally after expiry: extended rooms yield new deadlines, ended rooms return 410
    assert grant.refresh_due(wall_now=wall[0] + 30)
    assert await grant.ensure_fresh(wall_now=wall[0] + 30)
    assert len(calls) == 2 and not grant.refresh_due(wall_now=wall[0] + 30)



@pytest.mark.asyncio
async def test_capped_and_already_expired_grant_is_retried_at_most_once_per_margin(servers):
    first = await _guest()
    wall = [first.vendor_expires_at - 60]
    # Servers still returns capped authorization already expired by local clock
    grant, calls = _grant_with_renewals(first, [-10, -10, 600], wall)
    assert await grant.ensure_fresh(wall_now=wall[0])
    assert not grant.refresh_due(wall_now=wall[0] + 1)
    assert not await grant.ensure_fresh(wall_now=wall[0] + 60)
    assert len(calls) == 1
    # Retry after one margin
    assert await grant.ensure_fresh(wall_now=wall[0] + 120)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_credentials_pinned_to_another_account_send_nothing(servers):
    # Session snapshot is no longer u1 after logout/account switching: guests must not redeem one-time invitations through it
    with pytest.raises(cr.VisitAccountChanged):
        await _guest(expect_account="u0")
    assert servers.requests == []
    creds = await _guest(expect_account="u1")
    assert creds.account == "u1" and len(servers.requests) == 1
