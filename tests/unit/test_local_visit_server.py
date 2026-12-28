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

"""Smoke/contract tests for ``scripts/local_visit_server.py`` (dev Servers stand-in).

The responses are fed through the production client parsers and the production
ticket verifier, so a shape drift in the script fails here instead of only when
two real N.E.K.O instances try to visit each other.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib.util
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import config.visit_settings as visit_settings
from main_logic.visit.identity import (
    JtiWindow,
    PubkeySet,
    parse_pubkeys_response,
    peek_ticket_claims,
    verify_identity_ticket,
)
from main_routers.visit_router import credentials as cr

ROOT = Path(__file__).resolve().parents[2]


def _load_script():
    name = "local_visit_server_under_test"
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "local_visit_server.py")
    module = importlib.util.module_from_spec(spec)
    # dataclasses with ``from __future__ import annotations`` need the module
    # registered while it executes.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


lvs = _load_script()

HOST_TOKEN = "token-host"
GUEST_TOKEN = "token-guest"
HOST_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
GUEST_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
USERS = {
    HOST_TOKEN: {"id": HOST_ID, "name": "Mochi"},
    GUEST_TOKEN: {"id": GUEST_ID, "name": "Mint"},
}
VISIT_ID = "AbCdEfGhIjKlMnOpQrStUv"
VISIT_ID_B = "BbCdEfGhIjKlMnOpQrStUv"
VISIT_ID_C = "CbCdEfGhIjKlMnOpQrStUv"
VISIT_ID_D = "DbCdEfGhIjKlMnOpQrStUv"
HOST_CHAR_TAG = "c" * 32
GUEST_CHAR_TAG = "d" * 32


class _Blocklist:
    available = True

    def is_blocked(self, uid: str) -> bool:
        return False


def _headers(token: str, client_id: str = "test-client") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Client-Id": client_id}


def _cred_body(role: str, visit_id: str = VISIT_ID, **extra) -> dict:
    body = {
        "role": role,
        "visit_id": visit_id,
        "char_tag": HOST_CHAR_TAG if role == "host" else GUEST_CHAR_TAG,
        "tier": "sd600",
        "region_hint": "global",
        "app_version": "1.0",
    }
    body.update(extra)
    return body


def _host(client, token: str = HOST_TOKEN, visit_id: str = VISIT_ID, client_id: str = "test-client", **extra):
    return client.post(
        "/api/visit/credentials",
        headers=_headers(token, client_id),
        json=_cred_body("host", visit_id, display_name="Mochi", **extra),
    )


def _guest(
    client, invite_code: str, token: str = GUEST_TOKEN, visit_id: str = VISIT_ID,
    client_id: str = "test-client",
):
    return client.post(
        "/api/visit/credentials",
        headers=_headers(token, client_id),
        json=_cred_body("guest", visit_id, invite_code=invite_code, display_name="Mint"),
    )


@pytest.fixture(autouse=True)
def _allow_dev_livekit_host(monkeypatch):
    # The credentials parser only accepts a plain ws:// URL for the host named
    # by NEKO_VISIT_DEV_LIVEKIT_URL; set it the way a developer would.
    monkeypatch.setattr(visit_settings, "NEKO_VISIT_DEV_LIVEKIT_URL", "ws://127.0.0.1:7880")


@pytest.fixture
def server(tmp_path):
    app = lvs.create_app(lvs.ServerConfig(data_dir=tmp_path / "data", users=USERS))
    with TestClient(app) as client:
        yield client, app.state.visit


# ── /api/users/me ───────────────────────────────────────────────────────────


def test_users_me_matches_what_card_drop_router_requires(server):
    client, _state = server
    resp = client.get("/api/users/me", headers=_headers(HOST_TOKEN))
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["auth_source"] == "oauth"
    assert payload["user"]["name"] == "Mochi"
    # _lookup_cloud_identity: user.id must parse as UUID, auth_source in {oauth, legacy}
    assert uuid.UUID(payload["user"]["id"]) == uuid.UUID(HOST_ID)
    # no / wrong bearer is a rejected session, never a 2xx or 5xx
    assert client.get("/api/users/me").status_code == 401
    assert client.get("/api/users/me", headers=_headers("not-a-token")).status_code == 401


# ── /api/visit/pubkeys ──────────────────────────────────────────────────────


def test_pubkeys_are_accepted_by_production_parser_and_builder(server):
    client, state = server
    resp = client.get("/api/visit/pubkeys")
    assert resp.status_code == 200
    raw = resp.json()
    assert raw["revoked"] == [] and raw["ttl_s"] == 86400
    now = time.time()
    fetched = parse_pubkeys_response(raw, fetched_at=now)
    assert set(fetched.keys) == {state.kid}
    entry = fetched.keys[state.kid]
    assert len(entry.raw_bytes()) == 32
    assert entry.not_before <= int(now) <= entry.not_after
    assert entry.raw_bytes() == base64.urlsafe_b64decode(
        raw["keys"][0]["pub"] + "=" * (-len(raw["keys"][0]["pub"]) % 4)
    )
    pubkeys = PubkeySet.build(now=now, fetched=fetched, builtin={})
    assert not pubkeys.is_stale_at(now)
    # the key and the account ids survive a restart on the same data dir
    state.close()
    other = lvs.VisitState(lvs.ServerConfig(data_dir=state.data_dir, users=USERS))
    try:
        assert other.public_key_b64url() == state.public_key_b64url()
        assert other.visit_uid_for(HOST_ID) == state.visit_uid_for(HOST_ID)
        assert other.key_file.exists()
    finally:
        other.close()


# ── credentials / preview ───────────────────────────────────────────────────


def test_credentials_host_then_guest_pass_client_validators(server):
    client, _state = server
    host_resp = _host(client)
    assert host_resp.status_code == 200
    host_payload = host_resp.json()
    now = time.time()
    host = cr._parse_credentials(
        host_payload, role="host", visit_id=VISIT_ID, char_tag=HOST_CHAR_TAG, now=now,
    )
    assert host.transport == "livekit" and host.role == "host"
    # Default is a one-machine setup: no TTS relay (each instance plays only its own
    # character's local TTS, so one line is never played twice on shared speakers).
    assert host.audio is False
    assert host.peer_vid is None
    assert host.tier == "sd600"
    assert re.fullmatch(r"[A-Z2-7]{10}", host.invite_code)
    assert host.invite_expires_at is not None and host.invite_expires_at > now
    assert host.vendor_expires_at <= now + 600 + 1
    # the dedicated LiveKit parser accepts the vendor block as is (dev host allow-list)
    assert cr._parse_livekit(host_payload["vendor"]["livekit"]) == {
        "url": "ws://127.0.0.1:7880",
        "token": host_payload["vendor"]["livekit"]["token"],
        "ttl_s": 600,
    }
    assert "publish" not in host_payload
    assert host_payload["entitlement"] == {
        "tier": "sd600", "free_minutes_left_today": 120, "concurrent_rooms_left": 2,
    }
    claims = peek_ticket_claims(host_payload["identity_ticket"])
    assert claims.v == 1 and claims.iss == "neko-servers" and claims.aud == "neko-visit"
    assert claims.kid == "local1" and claims.role == "host" and claims.transport == "livekit"
    assert claims.visit_id == VISIT_ID and claims.vid == host.vid == host_payload["vid"]
    assert claims.sub == host.visit_uid and len(host.visit_uid) == 24
    assert claims.char_tag == HOST_CHAR_TAG and claims.display_name == "Mochi"
    assert claims.exp - claims.iat == 3000
    assert re.fullmatch(r"h_[0-9a-f]{24}", host.vid)

    guest_resp = _guest(client, host.invite_code)
    assert guest_resp.status_code == 200
    guest_payload = guest_resp.json()
    guest = cr._parse_credentials(
        guest_payload, role="guest", visit_id=VISIT_ID, char_tag=GUEST_CHAR_TAG, now=time.time(),
    )
    assert guest.role == "guest" and guest.audio is False
    assert "publish" not in guest_payload
    assert guest.peer_vid == host.vid
    assert guest.vid != host.vid and guest.vid.startswith("g_")
    assert guest.visit_uid != host.visit_uid
    assert guest.invite_code is None and host_payload["invite_code"] == host.invite_code
    assert guest_payload["cross_region"] is False
    guest_claims = peek_ticket_claims(guest_payload["identity_ticket"])
    assert guest_claims.exp - guest_claims.iat == 2400
    assert guest_claims.vid == guest.vid and guest_claims.sub == guest.visit_uid
    assert guest_claims.display_name == "Mint"

    # renewals keep vid/visit_uid and drop the already consumed invite on the host side
    host_renew = _host(client)
    assert host_renew.status_code == 200
    host_renewed = cr._parse_credentials(
        host_renew.json(), role="host", visit_id=VISIT_ID, char_tag=HOST_CHAR_TAG, now=time.time(),
    )
    assert (host_renewed.vid, host_renewed.visit_uid) == (host.vid, host.visit_uid)
    assert "invite_code" not in host_renew.json()
    guest_renew = _guest(client, host.invite_code)
    assert guest_renew.status_code == 200
    guest_renewed = cr._parse_credentials(
        guest_renew.json(), role="guest", visit_id=VISIT_ID, char_tag=GUEST_CHAR_TAG, now=time.time(),
    )
    assert (guest_renewed.vid, guest_renewed.visit_uid) == (guest.vid, guest.visit_uid)


def test_preview_passes_client_parser_and_survives_guest_binding(server):
    client, _state = server
    host = cr._parse_credentials(
        _host(client).json(), role="host", visit_id=VISIT_ID, char_tag=HOST_CHAR_TAG, now=time.time(),
    )
    # preview before the code is redeemed
    resp = client.get(
        f"/api/visit/invites/{host.invite_code}/preview", headers=_headers(GUEST_TOKEN),
    )
    assert resp.status_code == 200
    preview = cr._parse_preview(resp.json(), protected_names=(), generic_label="Neko")
    assert preview.visit_id == VISIT_ID
    assert preview.host_visit_uid == host.visit_uid
    assert preview.host_short_code == host.visit_uid[:6].upper()
    assert preview.host_display_name == "Mochi"
    assert preview.cross_region is False
    assert preview.expires_at > time.time()
    # preview is read-only: the same code still redeems
    assert _guest(client, host.invite_code).status_code == 200
    # and is still readable by the guest after redemption (until invite expiry)
    again = client.get(
        f"/api/visit/invites/{host.invite_code}/preview", headers=_headers(GUEST_TOKEN),
    )
    assert again.status_code == 200 and again.json()["visit_id"] == VISIT_ID

    assert client.get(
        "/api/visit/invites/ZZZZZZZZZZ/preview", headers=_headers(GUEST_TOKEN),
    ).status_code == 404
    assert client.get(
        "/api/visit/invites/not-a-code/preview", headers=_headers(GUEST_TOKEN),
    ).status_code == 404
    assert client.get(
        f"/api/visit/invites/{host.invite_code}/preview",
    ).status_code == 401


# ── identity tickets ────────────────────────────────────────────────────────


def test_identity_tickets_verify_with_production_verifier(server):
    client, _state = server
    host_payload = _host(client).json()
    host = cr._parse_credentials(
        host_payload, role="host", visit_id=VISIT_ID, char_tag=HOST_CHAR_TAG, now=time.time(),
    )
    guest_payload = _guest(client, host.invite_code).json()
    guest = cr._parse_credentials(
        guest_payload, role="guest", visit_id=VISIT_ID, char_tag=GUEST_CHAR_TAG, now=time.time(),
    )
    now = time.time()
    fetched = parse_pubkeys_response(
        client.get("/api/visit/pubkeys").json(), fetched_at=now,
    )
    pubkeys = PubkeySet.build(now=now, fetched=fetched, builtin={})

    host_claims = verify_identity_ticket(
        host_payload["identity_ticket"],
        expect_visit_id=VISIT_ID, expect_role="host", expect_vid=host.vid,
        expect_transport="livekit", now=now, pubkeys=pubkeys,
        blocklist=_Blocklist(), jti_window=JtiWindow(),
    )
    assert host_claims.sub == host.visit_uid and host_claims.display_name == "Mochi"
    assert host_claims.exp - host_claims.iat == 3000

    guest_claims = verify_identity_ticket(
        guest_payload["identity_ticket"],
        expect_visit_id=VISIT_ID, expect_role="guest", expect_vid=guest.vid,
        expect_transport="livekit", now=now, pubkeys=pubkeys,
        blocklist=_Blocklist(), jti_window=JtiWindow(),
    )
    assert guest_claims.sub == guest.visit_uid and guest_claims.display_name == "Mint"
    assert guest_claims.exp - guest_claims.iat == 2400
    # claims bind the room, the vendor identity and the requested char_tag
    assert guest_claims.visit_id == VISIT_ID and guest_claims.vid == guest.vid
    assert guest_claims.char_tag == GUEST_CHAR_TAG


# ── self invite / cancel ────────────────────────────────────────────────────


def test_self_invite_is_rejected_and_leaves_the_code_redeemable(server):
    client, _state = server
    host_payload = _host(client).json()
    code = host_payload["invite_code"]
    # the host account tries to redeem its own invitation as guest
    self_resp = _guest(client, code, token=HOST_TOKEN)
    assert self_resp.status_code == 403
    assert self_resp.json() == {"code": "self_invite"}
    # no guest was bound, no credentials were handed out, and the invite still works
    other = _guest(client, code, token=GUEST_TOKEN)
    assert other.status_code == 200
    # the host account cannot take the guest seat of its own room either
    third = _guest(client, code, token=HOST_TOKEN)
    assert third.status_code == 403 and third.json() == {"code": "room_full"}


def test_cancel_pending_invite_invalidates_code_and_ends_room(server):
    client, _state = server
    host_payload = _host(client).json()
    code = host_payload["invite_code"]
    cancel = client.post(f"/api/visit/rooms/{VISIT_ID}/cancel", headers=_headers(HOST_TOKEN))
    assert cancel.status_code == 200 and cancel.json() == {"ok": True}
    # invite code is gone (guest redemption 403 invite_invalid, preview 404 invite_invalid)
    guest_resp = _guest(client, code)
    assert guest_resp.status_code == 403 and guest_resp.json() == {"code": "invite_invalid"}
    preview = client.get(
        f"/api/visit/invites/{code}/preview", headers=_headers(GUEST_TOKEN),
    )
    assert preview.status_code == 404 and preview.json() == {"code": "invite_invalid"}
    # re-issuing credentials for the ended room -> 410 room_ended
    renew = _host(client)
    assert renew.status_code == 410 and renew.json() == {"code": "room_ended"}
    # a non-host cannot cancel it (client treats 403 invite_invalid as "done, nothing left")
    other = client.post(f"/api/visit/rooms/{VISIT_ID}/cancel", headers=_headers(GUEST_TOKEN))
    assert other.status_code == 403 and other.json() == {"code": "invite_invalid"}
    # a second cancel is idempotent for the client
    second = client.post(f"/api/visit/rooms/{VISIT_ID}/cancel", headers=_headers(HOST_TOKEN))
    assert second.status_code == 403 and second.json() == {"code": "invite_invalid"}


def test_cancel_after_guest_credentials_ends_room(server):
    client, _state = server
    host_payload = _host(client).json()
    code = host_payload["invite_code"]
    assert _guest(client, code).status_code == 200
    # Issuing credentials is not proof of a LiveKit join; the host keeps the
    # right to cancel and the room ends for credential renewals.
    resp = client.post(f"/api/visit/rooms/{VISIT_ID}/cancel", headers=_headers(HOST_TOKEN))
    assert resp.status_code == 200 and resp.json() == {"ok": True}
    renew = _guest(client, code)
    assert renew.status_code == 410 and renew.json() == {"code": "room_ended"}


def test_pending_cancel_is_scoped_to_account_and_client_id(server):
    client, _state = server
    # Room A: host account, client-a, no guest yet (the only one pending cancel may touch)
    unbound_code = _host(client, client_id="client-a").json()["invite_code"]
    # Room B: host account, client-a, guest already bound
    bound_code = _host(client, visit_id=VISIT_ID_B, client_id="client-a").json()["invite_code"]
    assert _guest(client, bound_code, visit_id=VISIT_ID_B).status_code == 200
    # Room C: host account, another local installation (X-Client-Id)
    other_code = _host(client, visit_id=VISIT_ID_C, client_id="client-b").json()["invite_code"]
    # Room D: another account, client-a
    foreign_code = _host(
        client, token=GUEST_TOKEN, visit_id=VISIT_ID_D, client_id="client-a",
    ).json()["invite_code"]

    # a different local installation (X-Client-Id) of the same account cancels nothing
    none = client.post(
        "/api/visit/rooms/pending/cancel", headers=_headers(HOST_TOKEN, "client-other"),
    )
    assert none.status_code == 200 and none.json() == {"ok": True, "cancelled": 0}

    resp = client.post("/api/visit/rooms/pending/cancel", headers=_headers(HOST_TOKEN, "client-a"))
    assert resp.status_code == 200 and resp.json() == {"ok": True, "cancelled": 2}
    # Credentials were issued for B but no join event exists, so this
    # account/client's rooms A and B both end; other client/account rooms stay.
    assert _guest(client, unbound_code).status_code == 403
    assert _guest(client, bound_code, visit_id=VISIT_ID_B).status_code == 410
    assert _guest(client, bound_code, visit_id=VISIT_ID_B).json() == {"code": "room_ended"}
    for code in (other_code, foreign_code):
        assert client.get(
            f"/api/visit/invites/{code}/preview", headers=_headers(GUEST_TOKEN),
        ).status_code == 200
    # idempotent
    again = client.post("/api/visit/rooms/pending/cancel", headers=_headers(HOST_TOKEN, "client-a"))
    assert again.json() == {"ok": True, "cancelled": 0}
    assert client.post("/api/visit/rooms/pending/cancel").status_code == 401


def test_pending_cancel_uses_occupancy_probe_not_client_assertions(server):
    client, state = server
    active_code = _host(client, visit_id=VISIT_ID, client_id="client-a").json()["invite_code"]
    assert _guest(client, active_code, visit_id=VISIT_ID).status_code == 200
    pending_code = _host(
        client, visit_id=VISIT_ID_B, client_id="client-a",
    ).json()["invite_code"]
    unoccupied_code = _host(
        client, visit_id=VISIT_ID_C, client_id="client-a",
    ).json()["invite_code"]
    assert _guest(client, unoccupied_code, visit_id=VISIT_ID_C).status_code == 200
    state.config.guest_joined_probe = (
        lambda targets: {visit_id for visit_id, _guest_vid in targets if visit_id == VISIT_ID}
    )

    # A caller-supplied "active" list cannot preserve its own unused invites.
    headers = {
        **_headers(HOST_TOKEN, "client-a"),
        "X-Neko-Visit-Active-Visit-Ids": f"{VISIT_ID_B},{VISIT_ID_C}",
    }
    resp = client.post(
        "/api/visit/rooms/pending/cancel", headers=headers,
        json={"active_visit_ids": [VISIT_ID_B, VISIT_ID_C]},
    )
    assert resp.status_code == 200 and resp.json() == {"ok": True, "cancelled": 2}
    assert _guest(client, active_code, visit_id=VISIT_ID).status_code == 200
    assert _guest(client, pending_code, visit_id=VISIT_ID_B).status_code == 403
    assert _guest(client, unoccupied_code, visit_id=VISIT_ID_C).status_code == 410


def test_single_cancel_rejects_occupied_room_and_latches_join_evidence(server):
    client, state = server
    payload = _host(client, visit_id=VISIT_ID, client_id="client-a").json()
    assert _guest(client, payload["invite_code"], visit_id=VISIT_ID).status_code == 200
    state.config.guest_joined_probe = (
        lambda targets: {visit_id for visit_id, _guest_vid in targets if visit_id == VISIT_ID}
    )

    resp = client.post(f"/api/visit/rooms/{VISIT_ID}/cancel", headers=_headers(HOST_TOKEN, "client-a"))
    assert resp.status_code == 409 and resp.json() == {"code": "guest_joined"}
    assert _guest(client, payload["invite_code"], visit_id=VISIT_ID).status_code == 200

    # A room already proven joined by its guest stays non-cancellable even if a
    # later probe sees no matching participant (a transient disconnect).
    state.config.guest_joined_probe = lambda targets: set()
    resp = client.post(f"/api/visit/rooms/{VISIT_ID}/cancel", headers=_headers(HOST_TOKEN, "client-a"))
    assert resp.status_code == 409 and resp.json() == {"code": "guest_joined"}


def test_single_cancel_rechecks_room_end_after_probe(server, monkeypatch):
    client, state = server
    payload = _host(client, visit_id=VISIT_ID, client_id="client-a").json()

    async def race(_state, rooms):
        for room in rooms:
            room.ended_at = 101.0
            room.end_reason = "cancelled"

    monkeypatch.setattr(lvs, "_refresh_join_evidence", race)
    resp = client.post(
        f"/api/visit/rooms/{VISIT_ID}/cancel", headers=_headers(HOST_TOKEN, "client-a"),
    )
    assert resp.status_code == 403 and resp.json() == {"code": "invite_invalid"}
    assert state.rooms[VISIT_ID].ended_at == 101.0
    assert payload["invite_code"]


def test_pending_cancel_skips_room_ended_during_probe(server, monkeypatch):
    client, state = server
    assert _host(client, visit_id=VISIT_ID, client_id="client-a").status_code == 200
    assert _host(client, visit_id=VISIT_ID_B, client_id="client-a").status_code == 200

    async def race(_state, _rooms):
        state.rooms[VISIT_ID_B].ended_at = 101.0
        state.rooms[VISIT_ID_B].end_reason = "cancelled"

    monkeypatch.setattr(lvs, "_refresh_join_evidence", race)
    resp = client.post(
        "/api/visit/rooms/pending/cancel", headers=_headers(HOST_TOKEN, "client-a"),
    )
    assert resp.status_code == 200 and resp.json() == {"ok": True, "cancelled": 1}
    assert state.rooms[VISIT_ID_B].ended_at == 101.0
    assert state.rooms[VISIT_ID].ended_at is not None


def test_pending_cancel_rechecks_guest_issued_during_probe(server, monkeypatch):
    client, state = server
    assert _host(client, visit_id=VISIT_ID, client_id="client-a").status_code == 200
    pending = _host(client, visit_id=VISIT_ID_B, client_id="client-a").json()
    pending_code = pending["invite_code"]

    async def issue_guest_during_probe(_state, _rooms):
        # This room had no guest when the candidate snapshot/probe targets
        # were taken, so the LiveKit probe did not include it.  A concurrent
        # credentials request binds its guest while the probe is awaiting.
        room = state.rooms[VISIT_ID_B]
        uid = state.visit_uid_for(GUEST_ID)
        room.guest_uid = uid
        room.guest_account = GUEST_ID
        room.guest_vid = lvs._vid("guest", uid, room.visit_id)
        room.guest_display_name = "Mint"
        room.guest_client_id = "client-a"
        room.guest_issued_at = state.clock()
        return set()

    monkeypatch.setattr(lvs, "_refresh_join_evidence", issue_guest_during_probe)
    resp = client.post(
        "/api/visit/rooms/pending/cancel", headers=_headers(HOST_TOKEN, "client-a"),
    )
    assert resp.status_code == 503
    assert resp.json() == {"code": "cleanup_incomplete", "cancelled": 1}
    assert state.rooms[VISIT_ID].ended_at is not None
    assert state.rooms[VISIT_ID_B].ended_at is None
    # The freshly bound guest's credentials remain renewable.
    assert _guest(client, pending_code, visit_id=VISIT_ID_B).status_code == 200


def test_cancel_returns_503_when_livekit_probe_fails(server):
    client, state = server
    payload = _host(client, visit_id=VISIT_ID, client_id="client-a").json()
    assert _guest(client, payload["invite_code"], visit_id=VISIT_ID).status_code == 200

    def fail(targets):
        raise RuntimeError("livekit offline")

    state.config.guest_joined_probe = fail
    single = client.post(
        f"/api/visit/rooms/{VISIT_ID}/cancel", headers=_headers(HOST_TOKEN, "client-a"),
    )
    assert single.status_code == 503 and single.json() == {"code": "livekit_unavailable"}
    pending = client.post(
        "/api/visit/rooms/pending/cancel", headers=_headers(HOST_TOKEN, "client-a"),
    )
    assert pending.status_code == 503
    assert pending.json() == {"code": "livekit_unavailable", "cancelled": 0, "unknown": 1}
    # The unknown room was not mutated.
    assert state.rooms[VISIT_ID].ended_at is None
    assert _guest(client, payload["invite_code"], visit_id=VISIT_ID).status_code == 200


def test_pending_cancel_probes_per_room_and_keeps_unknown(server):
    client, state = server
    guest_room = _host(client, visit_id=VISIT_ID, client_id="client-a").json()
    assert _guest(client, guest_room["invite_code"], visit_id=VISIT_ID).status_code == 200
    pending_room = _host(client, visit_id=VISIT_ID_B, client_id="client-a").json()

    def fail(targets):
        raise RuntimeError("livekit offline")

    state.config.guest_joined_probe = fail
    resp = client.post(
        "/api/visit/rooms/pending/cancel", headers=_headers(HOST_TOKEN, "client-a"),
    )
    assert resp.status_code == 503
    assert resp.json() == {"code": "livekit_unavailable", "cancelled": 1, "unknown": 1}
    assert state.rooms[VISIT_ID].ended_at is None
    assert state.rooms[VISIT_ID_B].ended_at is not None
    assert _guest(client, pending_room["invite_code"], visit_id=VISIT_ID_B).status_code == 403


def test_livekit_probe_marks_only_failed_room_unknown(tmp_path, monkeypatch):
    config = lvs.ServerConfig(data_dir=tmp_path / "data", livekit_url="ws://127.0.0.1:7880")
    room_a = lvs._livekit_room_name(config.data_dir, VISIT_ID)
    room_b = lvs._livekit_room_name(config.data_dir, VISIT_ID_B)
    monkeypatch.setattr(
        lvs, "_livekit_room_counts", lambda _config, _names: {room_a: 2, room_b: 1},
    )

    def participants(_config, room):
        if room == room_b:
            raise RuntimeError("room-b participant query failed")
        return [{"identity": "guest-a"}]

    monkeypatch.setattr(lvs, "_livekit_participants", participants)
    result = lvs._livekit_joined_guests(
        config, [(VISIT_ID, "guest-a"), (VISIT_ID_B, "guest-b")],
    )
    assert set(result) == {VISIT_ID}
    assert result.unknown == {VISIT_ID_B}


def test_pending_cancel_requires_exact_nonempty_client_scope(server):
    client, _state = server
    legacy_code = _host(client, visit_id=VISIT_ID, client_id="").json()["invite_code"]
    matching_code = _host(
        client, visit_id=VISIT_ID_B, client_id="client-a",
    ).json()["invite_code"]

    no_scope = client.post(
        "/api/visit/rooms/pending/cancel", headers={"Authorization": f"Bearer {HOST_TOKEN}"},
    )
    assert no_scope.status_code == 200 and no_scope.json() == {"ok": True, "cancelled": 0}
    scoped = client.post(
        "/api/visit/rooms/pending/cancel", headers=_headers(HOST_TOKEN, "client-a"),
    )
    assert scoped.status_code == 200 and scoped.json() == {"ok": True, "cancelled": 1}
    assert _guest(client, matching_code, visit_id=VISIT_ID_B).status_code == 403
    assert _guest(client, legacy_code, visit_id=VISIT_ID).status_code == 200


def test_pending_cancel_stays_within_contract_limit(server):
    client, state = server
    now = state.clock()
    for index in range(101):
        visit_id = "V" + f"{index:021d}"
        state.rooms[visit_id] = lvs.Room(
            visit_id=visit_id,
            host_uid="a" * 24,
            host_account=HOST_ID,
            host_vid="h_" + "a" * 24,
            host_display_name="Mochi",
            host_client_id="client-a",
            created_at=now,
            invite_expires_at=now + 1000.0,
        )

    first = client.post(
        "/api/visit/rooms/pending/cancel", headers=_headers(HOST_TOKEN, "client-a"),
    )
    assert first.status_code == 503
    assert first.json() == {"code": "cleanup_incomplete", "cancelled": 100}
    second = client.post(
        "/api/visit/rooms/pending/cancel", headers=_headers(HOST_TOKEN, "client-a"),
    )
    assert second.status_code == 200 and second.json() == {"ok": True, "cancelled": 1}


# ── LiveKit JWT ─────────────────────────────────────────────────────────────


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _decode_and_verify_jwt(token: str, secret: str) -> tuple[dict, dict]:
    header_seg, payload_seg, sig_seg = token.split(".")
    header = json.loads(_b64url_decode(header_seg))
    payload = json.loads(_b64url_decode(payload_seg))
    signing_input = f"{header_seg}.{payload_seg}".encode("ascii")
    expected = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    assert hmac.compare_digest(expected, _b64url_decode(sig_seg))
    return header, payload


def test_livekit_jwt_is_hs256_with_room_grants(server):
    client, state = server
    host_payload = _host(client).json()
    host = cr._parse_credentials(
        host_payload, role="host", visit_id=VISIT_ID, char_tag=HOST_CHAR_TAG, now=time.time(),
    )
    guest_payload = _guest(client, host_payload["invite_code"]).json()
    guest = cr._parse_credentials(
        guest_payload, role="guest", visit_id=VISIT_ID, char_tag=GUEST_CHAR_TAG, now=time.time(),
    )
    for payload, creds, name in (
        (host_payload, host, "Mochi"), (guest_payload, guest, "Mint"),
    ):
        header, claims = _decode_and_verify_jwt(payload["vendor"]["livekit"]["token"], "secret")
        assert header == {"alg": "HS256", "typ": "JWT"}
        assert claims["iss"] == "devkey"
        assert claims["sub"] == creds.vid
        assert claims["name"] == name
        now = time.time()
        assert claims["nbf"] <= now + 1
        assert claims["exp"] - claims["nbf"] == 600
        assert now < claims["exp"] <= now + 601
        for key in ("video", "grants"):
            grants = claims[key]
            assert grants["room"] == state.livekit_room_name(VISIT_ID)
            assert grants["roomJoin"] is True
            expected_sources = ["camera"] if creds.role == "guest" else []
            assert grants["canPublish"] is bool(expected_sources)
            assert grants["canPublishSources"] == expected_sources
            assert grants["canSubscribe"] is True
            assert grants["canPublishData"] is True


def test_livekit_jwt_uses_configured_key_and_secret(tmp_path):
    app = lvs.create_app(lvs.ServerConfig(
        data_dir=tmp_path / "data", users=USERS,
        livekit_api_key="my-key", livekit_api_secret="my-secret",
    ))
    with TestClient(app) as client:
        payload = _host(client).json()
    header, claims = _decode_and_verify_jwt(payload["vendor"]["livekit"]["token"], "my-secret")
    assert header["alg"] == "HS256" and claims["iss"] == "my-key"


def test_parallel_data_dirs_namespace_livekit_rooms(tmp_path):
    first_app = lvs.create_app(lvs.ServerConfig(
        data_dir=tmp_path / "first-data", users=USERS,
    ))
    second_app = lvs.create_app(lvs.ServerConfig(
        data_dir=tmp_path / "second-data", users=USERS,
    ))
    with TestClient(first_app) as first, TestClient(second_app) as second:
        first_payload = _host(first, visit_id=VISIT_ID, client_id="client-a").json()
        second_payload = _host(second, visit_id=VISIT_ID, client_id="client-a").json()
    _, first_claims = _decode_and_verify_jwt(
        first_payload["vendor"]["livekit"]["token"], "secret",
    )
    _, second_claims = _decode_and_verify_jwt(
        second_payload["vendor"]["livekit"]["token"], "secret",
    )
    first_room = first_app.state.visit.livekit_room_name(VISIT_ID)
    second_room = second_app.state.visit.livekit_room_name(VISIT_ID)
    assert first_room != second_room
    assert first_room.endswith("-" + VISIT_ID)
    assert second_room.endswith("-" + VISIT_ID)
    assert first_claims["video"]["room"] == first_room
    assert second_claims["video"]["room"] == second_room


def test_livekit_room_namespace_uses_persisted_server_secret(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    secret_one = bytes.fromhex("11" * 32)
    (data / lvs.SERVER_SECRET_FILENAME).write_text("11" * 32 + "\n", encoding="ascii")
    assert lvs._livekit_room_namespace(data) == lvs._livekit_namespace_from_secret(secret_one)
    secret_two = bytes.fromhex("22" * 32)
    (data / lvs.SERVER_SECRET_FILENAME).write_text("22" * 32 + "\n", encoding="ascii")
    assert lvs._livekit_room_namespace(data) == lvs._livekit_namespace_from_secret(secret_two)
    assert lvs._livekit_namespace_from_secret(secret_one) != lvs._livekit_namespace_from_secret(
        secret_two)

    state = lvs.VisitState(lvs.ServerConfig(data_dir=tmp_path / "state-data", users=USERS))
    try:
        assert state.livekit_namespace == lvs._livekit_namespace_from_secret(state.server_secret)
        assert state.config.livekit_room_namespace == state.livekit_namespace
        assert state.livekit_room_name(VISIT_ID) == lvs._livekit_room_name(
            state.data_dir, VISIT_ID)
    finally:
        state.close()


# ── invite expiry / room deadlines (injected clock) ─────────────────────────


class _Clock:
    def __init__(self) -> None:
        self.t = time.time()

    def __call__(self) -> float:
        return self.t


def test_invite_expiry_rejects_guest_and_ends_host_room(tmp_path):
    clock = _Clock()
    app = lvs.create_app(lvs.ServerConfig(data_dir=tmp_path / "data", users=USERS, clock=clock))
    with TestClient(app) as client:
        host_payload = _host(client).json()
        code = host_payload["invite_code"]
        # < 60 s before expiry: preview is fine, redemption is refused (invite_expiring)
        clock.t += 541
        assert client.get(
            f"/api/visit/invites/{code}/preview", headers=_headers(GUEST_TOKEN),
        ).status_code == 200
        expiring = _guest(client, code)
        assert expiring.status_code == 410 and expiring.json() == {"code": "invite_expiring"}
        # past expiry: preview 410 invite_expired, guest 403 invite_expired, host 410 room_ended
        clock.t += 60
        preview = client.get(
            f"/api/visit/invites/{code}/preview", headers=_headers(GUEST_TOKEN),
        )
        assert preview.status_code == 410 and preview.json() == {"code": "invite_expired"}
        guest = _guest(client, code)
        assert guest.status_code == 403 and guest.json() == {"code": "invite_expired"}
        renew = _host(client)
        assert renew.status_code == 410 and renew.json() == {"code": "room_ended"}


def test_guest_hard_deadline_ends_room_after_40_minutes(tmp_path):
    clock = _Clock()
    app = lvs.create_app(lvs.ServerConfig(data_dir=tmp_path / "data", users=USERS, clock=clock))
    with TestClient(app) as client:
        host_payload = _host(client).json()
        code = host_payload["invite_code"]
        assert _guest(client, code).status_code == 200
        clock.t += 2401
        guest_renew = _guest(client, code)
        assert guest_renew.status_code == 410 and guest_renew.json() == {"code": "room_ended"}
        host_renew = _host(client)
        assert host_renew.status_code == 410 and host_renew.json() == {"code": "room_ended"}


# ── fallback endpoints ──────────────────────────────────────────────────────


def test_transcripts_history_details_reports_are_harmless(server):
    client, _state = server
    host_payload = _host(client).json()
    assert _guest(client, host_payload["invite_code"]).status_code == 200

    history = client.get("/api/visit/history", headers=_headers(GUEST_TOKEN))
    assert history.status_code == 200
    items = history.json()["items"]
    assert [item["visit_id"] for item in items] == [VISIT_ID]
    assert items[0]["role"] == "guest" and items[0]["peer_display_name"] == "Mochi"
    assert items[0]["peer_short_code"] == items[0]["peer_short_code"].upper()

    details = client.get(f"/api/visit/details/{VISIT_ID}", headers=_headers(HOST_TOKEN))
    assert details.status_code == 200
    body = details.json()
    assert body["visit_id"] == VISIT_ID and body["requester_role"] == "host"
    assert body["transport"] == "livekit" and body["lines"] == []
    assert body["uploaded"] == {"host": False, "guest": False}
    assert client.get(
        "/api/visit/details/ZZZZZZZZZZZZZZZZZZZZZZ", headers=_headers(HOST_TOKEN),
    ).status_code == 404

    transcript = {
        "visit_id": VISIT_ID, "role": "host", "started_at": 1.0, "ended_at": 2.0,
        "finalized_reason": "recall",
        "usage": {
            "duration_s": 1, "llm_input_tokens": 0, "llm_output_tokens": 0,
            "tts_requests": 0, "tts_chars": 0,
        },
        "lines": [], "anomalies": 0, "app_version": "1.0",
    }
    first = client.post("/api/visit/transcripts", headers=_headers(HOST_TOKEN), json=transcript)
    assert first.status_code == 201 and first.json() == {"ok": True}
    duplicate = client.post("/api/visit/transcripts", headers=_headers(HOST_TOKEN), json=transcript)
    assert duplicate.status_code == 200 and duplicate.json() == {"ok": True, "duplicate": True}
    # chunked upload: every receipt carries accepted_parts + complete
    chunk = dict(transcript, role="guest", parts=2)
    part0 = client.post(
        "/api/visit/transcripts", headers=_headers(GUEST_TOKEN), json=dict(chunk, part=0),
    )
    assert part0.status_code == 201
    assert part0.json() == {"ok": True, "accepted_parts": [0], "complete": False}
    part0_again = client.post(
        "/api/visit/transcripts", headers=_headers(GUEST_TOKEN), json=dict(chunk, part=0),
    )
    assert part0_again.status_code == 200 and part0_again.json()["duplicate"] is True
    part1 = client.post(
        "/api/visit/transcripts", headers=_headers(GUEST_TOKEN), json=dict(chunk, part=1),
    )
    assert part1.status_code == 201
    assert part1.json() == {"ok": True, "accepted_parts": [0, 1], "complete": True}
    uploaded = client.get(f"/api/visit/details/{VISIT_ID}", headers=_headers(HOST_TOKEN)).json()
    assert uploaded["uploaded"] == {"host": True, "guest": True}
    # the wrong role for this account is refused
    wrong_role = client.post(
        "/api/visit/transcripts", headers=_headers(GUEST_TOKEN), json=transcript,
    )
    assert wrong_role.status_code == 403 and wrong_role.json() == {"code": "not_participant"}
    assert client.post("/api/visit/transcripts", json=transcript).status_code == 401

    report = {
        "visit_id": VISIT_ID, "reason": "spam", "include_transcript": True,
        "anomalies": 0, "app_version": "1.0",
    }
    created = client.post("/api/visit/reports", headers=_headers(HOST_TOKEN), json=report)
    assert created.status_code == 201 and created.json()["report_id"]
    reported_again = client.post("/api/visit/reports", headers=_headers(HOST_TOKEN), json=report)
    assert reported_again.status_code == 200
    assert reported_again.json()["duplicate"] is True
    assert reported_again.json()["report_id"] == created.json()["report_id"]


# ── session helper ──────────────────────────────────────────────────────────


def test_audio_bridge_is_opt_in(tmp_path):
    """--audio-bridge re-enables publish.audio for two machines / two audio devices."""
    app = lvs.create_app(lvs.ServerConfig(data_dir=tmp_path / "data", users=USERS, audio_bridge=True))
    with TestClient(app) as client:
        host_resp = _host(client)
        assert host_resp.status_code == 200
        payload = host_resp.json()
        assert payload["publish"] == {"audio": True}
        parsed = cr._parse_credentials(
            payload, role="host", visit_id=VISIT_ID, char_tag=HOST_CHAR_TAG, now=time.time(),
        )
        assert parsed.audio is True
        _header, host_claims = _decode_and_verify_jwt(
            payload["vendor"]["livekit"]["token"], "secret",
        )
        assert host_claims["video"]["canPublish"] is True
        assert host_claims["video"]["canPublishSources"] == ["microphone"]
        guest_resp = _guest(client, payload["invite_code"])
        assert guest_resp.status_code == 200
        guest_payload = guest_resp.json()
        guest = cr._parse_credentials(
            guest_payload, role="guest", visit_id=VISIT_ID, char_tag=GUEST_CHAR_TAG,
            now=time.time(),
        )
        assert guest.audio is True
        _header, guest_claims = _decode_and_verify_jwt(
            guest_payload["vendor"]["livekit"]["token"], "secret",
        )
        assert guest_claims["video"]["canPublishSources"] == ["microphone", "camera"]


def test_session_record_matches_what_the_backend_reads():
    record = lvs.session_record(USERS[HOST_TOKEN], HOST_TOKEN, "http://127.0.0.1:48990/")
    assert record == {
        "schema_version": 2,
        "baseUrl": "http://127.0.0.1:48990",
        "token": HOST_TOKEN,
        "access_token": HOST_TOKEN,
        "local_user_id": HOST_ID,
        "auth_source": "oauth",
    }
    # defaults resolve to two distinct accounts with distinct visit_uids
    assert set(lvs.default_users()) == {"local-dev-1", "local-dev-2"}
    default_ids = {spec["id"] for spec in lvs.default_users().values()}
    assert len(default_ids) == 2
    with pytest.raises(ValueError):
        lvs.resolve_user_specs({"t": {"id": "not-a-uuid"}})
    with pytest.raises(ValueError):
        lvs.resolve_user_specs({})


def test_session_config_helper_is_read_only_and_handles_unknown_root(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    import utils.config_manager as cm

    monkeypatch.setattr(cm, "peek_app_docs_dir", lambda: None)

    def boom(*args, **kwargs):
        raise AssertionError("must not construct the config manager")

    monkeypatch.setattr(cm, "get_config_manager", boom)
    assert lvs._legacy_social_session_path() is None

    docs = tmp_path / "docs-root"
    monkeypatch.setattr(cm, "peek_app_docs_dir", lambda: docs)
    assert lvs._legacy_social_session_path() == docs / "social_session.json"

    monkeypatch.setattr(cm, "peek_app_docs_dir", lambda: None)
    user_data = tmp_path / "userdata"
    user_data.mkdir()
    monkeypatch.setenv("NEKO_USER_DATA_DIR", str(user_data))
    args = SimpleNamespace(
        print_session_config=HOST_TOKEN, port=48990, public_url=None,
        livekit_url="ws://127.0.0.1:7880", write_session=True,
    )
    assert lvs.print_session_config(args, USERS) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["paths"]["legacy"] is None
    assert info["paths"]["primary"] == str(user_data / "social_session.json")
    assert (user_data / "social_session.json").is_file()


def test_role_fields_must_be_strings(tmp_path):
    app = lvs.create_app(lvs.ServerConfig(data_dir=tmp_path / "data", users=USERS))
    with TestClient(app) as client:
        for bad in ([], {}, 5):
            response = client.post(
                "/api/visit/credentials", headers=_headers(HOST_TOKEN), json={"role": bad},
            )
            assert response.status_code == 400
        assert _host(client).status_code == 200
        for bad in ([], {}, 5):
            response = client.post(
                "/api/visit/transcripts", headers=_headers(HOST_TOKEN),
                json={"visit_id": VISIT_ID, "role": bad, "parts": 1, "part": 0, "lines": []},
            )
            assert response.status_code == 400


def test_history_and_details_keep_stable_end_time_for_expired_room(tmp_path):
    now = [1000.0]
    app = lvs.create_app(lvs.ServerConfig(
        data_dir=tmp_path / "data", users=USERS, clock=lambda: now[0],
    ))
    with TestClient(app) as client:
        payload = _host(client).json()
        assert _guest(client, payload["invite_code"]).status_code == 200
        now[0] += 3000  # past the guest ticket TTL (2400 s)
        history1 = client.get("/api/visit/history", headers=_headers(HOST_TOKEN)).json()["items"]
        details1 = client.get(f"/api/visit/details/{VISIT_ID}", headers=_headers(HOST_TOKEN)).json()
        assert len(history1) == 1
        assert history1[0]["ended_at"] == details1["ended_at"]
        # guest bound at t=1000.0; the guest ticket TTL is 2400 s.
        assert details1["ended_at"] == 3400.0
        assert details1["duration_s"] == int(history1[0]["ended_at"] - history1[0]["started_at"])
        now[0] += 5000
        history2 = client.get("/api/visit/history", headers=_headers(HOST_TOKEN)).json()["items"]
        details2 = client.get(f"/api/visit/details/{VISIT_ID}", headers=_headers(HOST_TOKEN)).json()
        assert history2[0]["ended_at"] == history1[0]["ended_at"]
        assert details2["ended_at"] == details1["ended_at"]
        assert details2["duration_s"] == details1["duration_s"]


def test_private_visit_files_are_owner_only_on_posix(tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX file modes only")
    data_dir = tmp_path / "data"
    data_dir.mkdir(mode=0o755)
    state = lvs.VisitState(lvs.ServerConfig(data_dir=data_dir, users=USERS))
    assert data_dir.stat().st_mode & 0o777 == 0o700
    state.visit_uid_for(HOST_ID)  # persists visit_accounts.json
    for path in (
        state.key_file,
        data_dir / lvs.SERVER_SECRET_FILENAME,
        data_dir / lvs.ACCOUNTS_FILENAME,
    ):
        assert path.stat().st_mode & 0o777 == 0o600

    # A pre-existing loose key is tightened before the server keeps using it.
    state.key_file.chmod(0o644)
    state.close()
    reopened = lvs.VisitState(lvs.ServerConfig(data_dir=data_dir, users=USERS))
    try:
        assert state.key_file.stat().st_mode & 0o777 == 0o600
    finally:
        reopened.close()


def test_private_write_does_not_replace_target_when_mode_tightening_fails(tmp_path, monkeypatch):
    target = tmp_path / "secret.txt"
    target.write_text("old", encoding="utf-8")

    def failing_chmod(path, mode):
        raise OSError("chmod denied")

    monkeypatch.setattr(lvs.os, "chmod", failing_chmod)
    with pytest.raises(OSError):
        lvs._write_private_text(target, "new")
    assert target.read_text(encoding="utf-8") == "old"
    assert not list(tmp_path.glob(".secret.txt.*.tmp"))


def test_restart_rejects_reused_visit_id_for_old_receipts(tmp_path):
    first = lvs.create_app(lvs.ServerConfig(data_dir=tmp_path / "data", users=USERS))
    with TestClient(first) as client:
        assert _host(client, visit_id=VISIT_ID, client_id="client-a").status_code == 200

    second = lvs.create_app(lvs.ServerConfig(data_dir=tmp_path / "data", users=USERS))
    with TestClient(second) as client:
        retry = _host(client, visit_id=VISIT_ID, client_id="client-a")
        assert retry.status_code == 409 and retry.json() == {"code": "role_taken"}
        old_receipt = client.post(
            "/api/visit/transcripts", headers=_headers(HOST_TOKEN, "client-a"),
            json={"visit_id": VISIT_ID, "role": "host", "parts": 1, "part": 0, "lines": []},
        )
        assert old_receipt.status_code == 404 and old_receipt.json() == {"code": "unknown_visit"}
        assert _host(client, visit_id=VISIT_ID_B, client_id="client-a").status_code == 200


def test_host_creation_fails_closed_when_visit_id_cannot_be_persisted(tmp_path, monkeypatch):
    app = lvs.create_app(lvs.ServerConfig(data_dir=tmp_path / "data", users=USERS))
    original = lvs._write_private_text

    def fail(path, text):
        raise OSError("disk full")

    monkeypatch.setattr(lvs, "_write_private_text", fail)
    with TestClient(app) as client:
        failed = _host(client)
        assert failed.status_code == 503 and failed.json() == {"code": "storage_unavailable"}
        state = app.state.visit
        assert VISIT_ID not in state.rooms
        assert state.invite_index == {}
        assert VISIT_ID not in state.seen_visit_ids
        monkeypatch.setattr(lvs, "_write_private_text", original)
        retry = _host(client)
        assert retry.status_code == 200 and retry.json()["invite_code"]


@pytest.mark.parametrize("content", [
    "",
    "{broken",
    json.dumps([]),
    json.dumps({"wrong": []}),
    json.dumps(["not-a-visit-id"]),
    json.dumps({"visit_ids": "bad"}),
])
def test_corrupt_visit_seen_file_stops_startup(tmp_path, content, capsys):
    data = tmp_path / "data"
    data.mkdir()
    seen = data / "visit_seen_rooms.json"
    seen.write_text(content, encoding="utf-8")
    assert lvs.main(["--data-dir", str(data)]) == 2
    assert seen.read_text(encoding="utf-8") == content
    assert "visit id file" in capsys.readouterr().err


def test_second_server_for_same_data_dir_is_rejected(tmp_path, capsys):
    config = lvs.ServerConfig(data_dir=tmp_path / "data", users=USERS)
    first = lvs.create_app(config)
    with TestClient(first) as client:
        assert client.get("/health").json() == {"ok": True}
        with pytest.raises(OSError, match="already in use"):
            lvs.create_app(lvs.ServerConfig(data_dir=tmp_path / "data", users=USERS))
        assert lvs.main(["--data-dir", str(tmp_path / "data")]) == 2
        assert "already in use" in capsys.readouterr().err
    second = lvs.create_app(lvs.ServerConfig(data_dir=tmp_path / "data", users=USERS))
    with TestClient(second) as client:
        assert client.get("/health").json() == {"ok": True}


def test_announce_does_not_print_bearer_tokens(tmp_path, capsys):
    from types import SimpleNamespace

    custom_token = "custom-secret-token-123"
    unnamed_token = "unnamed-secret-token-456"
    app = lvs.create_app(lvs.ServerConfig(
        data_dir=tmp_path / "data",
        users={
            custom_token: {"id": HOST_ID, "name": "Custom"},
            unnamed_token: {"id": GUEST_ID},
        },
    ))
    lvs._announce(app.state.visit, SimpleNamespace(port=48990))
    app.state.visit.close()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert custom_token not in captured.err and unnamed_token not in captured.err
    assert HOST_ID in captured.err and "Custom" in captured.err
    assert "Local user " in captured.err


def test_announce_warns_only_for_public_dev_livekit_credentials(tmp_path, capsys):
    from types import SimpleNamespace

    app = lvs.create_app(lvs.ServerConfig(data_dir=tmp_path / "public", users=USERS))
    lvs._announce(app.state.visit, SimpleNamespace(port=48990))
    app.state.visit.close()
    err = capsys.readouterr().err
    assert "public livekit-server --dev credentials" in err
    assert "instance-wide" in err

    custom = lvs.create_app(lvs.ServerConfig(
        data_dir=tmp_path / "custom", users=USERS,
        livekit_api_key="my-key", livekit_api_secret="my-secret",
    ))
    lvs._announce(custom.state.visit, SimpleNamespace(port=48990))
    custom.state.visit.close()
    assert "public livekit-server --dev credentials" not in capsys.readouterr().err


def test_livekit_guest_probe_checks_participant_identity(tmp_path, monkeypatch):
    calls = []
    config = lvs.ServerConfig(
        data_dir=tmp_path / "data", users=USERS, livekit_url="ws://127.0.0.1:7880",
    )
    room_a = lvs._livekit_room_name(config.data_dir, VISIT_ID)
    room_b = lvs._livekit_room_name(config.data_dir, VISIT_ID_B)
    room_c = lvs._livekit_room_name(config.data_dir, VISIT_ID_C)

    class Response:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(self.payload).encode("utf-8")

    def make_opener():
        class Opener:
            def open(self, request, timeout):
                headers = {k.lower(): v for k, v in request.header_items()}
                calls.append({
                    "url": request.full_url,
                    "headers": headers,
                    "body": json.loads(request.data.decode("utf-8")),
                })
                if request.full_url.endswith("/ListRooms"):
                    return Response({"rooms": [
                        {"name": room_a, "num_participants": 2},
                        {"name": room_b, "num_participants": 1},
                    ]})
                if request.full_url.endswith("/ListParticipants"):
                    body = calls[-1]["body"]
                    participants = (
                        [{"identity": "host-a"}, {"identity": "guest-a"}]
                        if body["room"] == room_a else [{"identity": "host-b"}]
                    )
                    return Response({"participants": participants})
                raise AssertionError(request.full_url)
        return Opener()

    monkeypatch.setattr(lvs, "_LOCAL_OPENER", make_opener())
    joined = lvs._livekit_joined_guests(
        config,
        [(VISIT_ID, "guest-a"), (VISIT_ID_B, "guest-b"), (VISIT_ID_C, "guest-c")],
    )
    assert joined == {VISIT_ID}
    assert calls[0]["url"] == "http://127.0.0.1:7880/twirp/livekit.RoomService/ListRooms"
    assert calls[0]["body"] == {"names": [room_a, room_b, room_c]}
    _, list_rooms_claims = _decode_and_verify_jwt(
        calls[0]["headers"]["authorization"].split(" ", 1)[1], "secret",
    )
    assert list_rooms_claims["video"] == {"roomList": True}
    participant_calls = [call for call in calls if call["url"].endswith("/ListParticipants")]
    assert {call["body"]["room"] for call in participant_calls} == {room_a, room_b}
    for call in participant_calls:
        _, claims = _decode_and_verify_jwt(
            call["headers"]["authorization"].split(" ", 1)[1], "secret",
        )
        assert claims["video"]["roomAdmin"] is True
        assert claims["video"]["room"] == call["body"]["room"]
