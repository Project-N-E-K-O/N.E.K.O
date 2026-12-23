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

"""``/api/visit`` runtime endpoints: rooms / join / accept / route end / state / transcript / invite preview (§4.6)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from urllib.parse import parse_qs

import httpx2 as httpx
import pytest
from fastapi import FastAPI

import config.visit_settings as visit_settings
from main_logic.visit import local_chars
from main_logic.visit.forget import ClearingSentinels
from main_logic.visit.limits import Blocklist
from main_logic.visit.spool import VisitSpool
from main_logic.visit.subjects import derive_pair_id, derive_peer_char_id
from main_routers.system_router import AUTOSTART_CSRF_TOKEN
from main_routers.visit_router import accounts, background, display_socket, http, memory_routes, persona, transport_ws
from main_routers.visit_router import credentials as cr
from main_routers.visit_router import router as visit_router
from main_routers.visit_router import runtime as rtm
from main_routers.visit_router import transcript_upload as tu
from main_routers.visit_router.local_context import CharacterContext
from main_routers.visit_router.persona import PersonaGate
from tests.unit.visit_runtime_harness import (
    GUEST_CHAR_UID,
    HOST_CHAR_UID,
    HOST_UID,
    HOST_VID,
    INVITE,
    NOW,
    VISIT_ID,
    FakeClock,
    Wire,
    make_side,
    settle,
    teardown,
    through_gate,
)
from tests.unit.visit_servers_fake import BASE, FakeServers
from utils import visit_route_state

ORIGIN = "http://testserver"
UA = "Mozilla/5.0 NEKO-test"
GOOD = {"Origin": ORIGIN, "X-CSRF-Token": AUTOSTART_CSRF_TOKEN, "User-Agent": UA}
OWN = "a" * 24
OTHER_OWN = "e" * 24


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for module in (rtm, transport_ws, visit_route_state, http, cr, tu, display_socket):
        module._reset_for_tests()
    rtm.register_visit_route_kind()
    monkeypatch.setattr(visit_settings, "VISIT_ENABLED", True)
    monkeypatch.setattr(visit_settings, "NEKO_VISIT_ALLOW_NONLOCAL", False)
    monkeypatch.delenv("NEKO_BEHIND_PROXY", raising=False)
    yield
    for module in (rtm, transport_ws, visit_route_state, http, cr, tu, display_socket):
        module._reset_for_tests()


class Env:
    """Both sides (harness runtimes, files under ``tmp_path``), a fake Servers and an ASGI client."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        self.clock, self.wall = FakeClock(1000.0), FakeClock(NOW)
        self.host = make_side(tmp_path, "host", clock=self.clock, wall=self.wall)
        self.guest = make_side(tmp_path, "guest", clock=self.clock, wall=self.wall)
        self.servers = FakeServers()
        self.preview_mode = "ok"
        self.preview_visit_id = VISIT_ID
        self.preview_expires = NOW + 600
        self.preview_display_name = "Mimi"
        self.preview_calls: list[str] = []
        self.account: str | None = "acct"     # Same community account as fixture-issued credentials.
        self.own_uid: str | None = OWN
        self.gate = PersonaGate(ok=True, state="ok", text="一只活泼的猫娘。")
        self.gate_wait: asyncio.Event | None = None
        self.gate_entered = asyncio.Event()
        self.uids = {"Host": HOST_CHAR_UID, "Guest": GUEST_CHAR_UID}
        self.app = FastAPI()
        self.app.include_router(visit_router)
        self._patch(monkeypatch)
        self.use(self.host)

    def _patch(self, monkeypatch) -> None:
        env = self
        outbound = httpx.AsyncClient(transport=httpx.MockTransport(self._handler))
        monkeypatch.setattr(cr, "get_external_http_client", lambda: outbound)

        async def session():
            if env.account is None:
                raise cr.VisitLoginRequired()
            return cr._ServersSession(base_url=BASE, access_token="bearer-x", client_id="c1", account=env.account)

        async def gate(name):
            env.gate_entered.set()
            if env.gate_wait is not None:
                await env.gate_wait.wait()
            return PersonaGate(ok=env.gate.ok, state=env.gate.state, character_uid=env.uids.get(name),
                               text=env.gate.text)

        async def local_account():
            return env.account

        async def lookup_visit_uid(account):
            return env.own_uid if account is not None and account == env.account else None

        async def resolve_uid(name):
            return env.uids.get(name)

        async def context():
            return CharacterContext(family_names=("小明",), cards={"Host": "card", "Guest": "card"})

        real_start = rtm.start_visit

        async def start(name, side, **kwargs):
            s = env.host if side == "host" else env.guest
            rt = await real_start(name, side, host=s.host, deps=s.deps, clock=env.clock, wall=env.wall, **kwargs)
            s.rt = rt
            return rt

        monkeypatch.setattr(cr, "_servers_session", session)
        monkeypatch.setattr(persona, "persona_gate", gate)
        monkeypatch.setattr(rtm, "_local_account", local_account)
        monkeypatch.setattr(rtm, "start_visit", start)
        monkeypatch.setattr(accounts, "local_account", local_account)
        monkeypatch.setattr(accounts, "lookup_visit_uid", lookup_visit_uid)
        monkeypatch.setattr(local_chars, "resolve_char_uid", resolve_uid)
        monkeypatch.setattr(http, "load_character_context", context)
        monkeypatch.setattr(http, "prompt_lang", lambda: "zh")
        monkeypatch.setattr(tu, "is_live", lambda _v: False)

    def _handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/api/visit/invites/") and path.endswith("/preview"):
            self.preview_calls.append(path.split("/")[-2])
            replies = {
                "404": (404, {"code": "invite_invalid"}), "410": (410, {"code": "invite_expired"}),
                "403": (403, {"code": "banned"}), "429": (429, {"code": "rate_limited", "retry_after_s": 9}),
                "quota": (429, {"code": "quota_exceeded", "retry_after_s": 3600}),
                "concurrency": (429, {"code": "concurrency_limit", "retry_after_s": 60}),
                "401": (401, {"code": "unauthenticated"}),
            }
            if self.preview_mode == "503":
                return httpx.Response(503)
            if self.preview_mode in replies:
                status, body = replies[self.preview_mode]
                return httpx.Response(status, json=body)
            return httpx.Response(200, json={
                "visit_id": self.preview_visit_id, "host_visit_uid": HOST_UID,
                "host_short_code": HOST_UID[:6].upper(), "cross_region": False, "expires_at": self.preview_expires,
                "host_display_name": self.preview_display_name,
            })
        return self.servers.handler(request)

    def use(self, side) -> None:
        """Endpoints read the config dir of the runtime deps: point them at ``side``'s."""
        rtm.set_runtime_deps(side.deps)

    def client(self, addr=("127.0.0.1", 50000)) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=self.app, client=addr)
        return httpx.AsyncClient(transport=transport, base_url=ORIGIN)


@pytest.fixture
async def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    yield e
    await teardown(e.host, e.guest, clock=e.clock)


async def _rooms(env, catgirl="Host", **over):
    async with env.client() as c:
        return await c.post("/api/visit/rooms", headers=GOOD, json={"catgirl": catgirl, **over})


async def _join(env, visit_id=VISIT_ID, **over):
    body = {"catgirl": "Guest", "invite_code": INVITE, "confirm": True, **over}
    env.use(env.guest)
    async with env.client() as c:
        return await c.post(f"/api/visit/rooms/{visit_id}/join", headers=GOOD, json=body)


def _no_slot(name="Host") -> bool:
    return visit_route_state.get_visit_route_state(name) is None and rtm.get_runtime(name) is None


# ── Master gate and local origin ──

START_CALLS = [
    ("POST", "/api/visit/rooms", {"catgirl": "Host"}),
    ("GET", "/api/visit/rooms/current?catgirl=Host", None),
    ("POST", f"/api/visit/rooms/{VISIT_ID}/join", {"catgirl": "Guest", "invite_code": INVITE, "confirm": True}),
    ("POST", f"/api/visit/rooms/{VISIT_ID}/accept", {"catgirl": "Host", "accept": True}),
    ("POST", "/api/visit/route/cat-action", {"visit_id": VISIT_ID, "kind": "greet"}),
    ("GET", f"/api/visit/invites/{INVITE}/preview", None),
]
DATA_CALLS = [
    ("POST", "/api/visit/route/end", {"lanlan_name": "Host", "visit_id": VISIT_ID, "reason": "route_end"}),
    ("GET", "/api/visit/state?catgirl=Host", None),
    ("GET", f"/api/visit/transcript?visit_id={VISIT_ID}", None),
]


async def _call(client, method, path, body, headers=GOOD):
    if method == "GET":
        return await client.get(path, headers=headers)
    return await client.post(path, headers=headers, json=body)


async def test_release_switch_closes_start_and_join_but_not_ending_state_or_export(env, monkeypatch):
    monkeypatch.setattr(visit_settings, "VISIT_ENABLED", False)
    async with env.client() as c:
        for method, path, body in START_CALLS:
            resp = await _call(c, method, path, body)
            assert resp.status_code == 404 and resp.json() == {"detail": "Not Found"}, path
        # After rollback disables the gate, still allow ending active visits, status queries, and transcript exports; 404 here comes from endpoints themselves.
        for method, path, body in DATA_CALLS:
            assert (await _call(c, method, path, body)).json() != {"detail": "Not Found"}, path
        assert (await c.get("/api/visit/state?catgirl=Host", headers=GOOD)).status_code == 200
    assert env.preview_calls == [] and _no_slot()


@pytest.mark.parametrize("method,path,body", START_CALLS + DATA_CALLS)
async def test_every_endpoint_requires_the_local_gate(env, method, path, body):
    async with env.client() as c:
        no_token = {"Origin": ORIGIN, "User-Agent": UA}
        assert (await _call(c, method, path, body, headers=no_token)).status_code == 403
        forwarded = {**GOOD, "X-Forwarded-For": "127.0.0.1"}
        assert (await _call(c, method, path, body, headers=forwarded)).status_code == 403
    for addr in (("172.17.0.2", 5000), ("192.168.1.20", 5000)):
        async with env.client(addr) as c:
            resp = await _call(c, method, path, body)
            assert resp.status_code == 403 and resp.json()["code"] == "VISIT_E_UNAUTHORIZED"
    assert env.preview_calls == [] and _no_slot() and _no_slot("Guest")


# ── Room creation ──


async def test_rooms_answers_202_with_the_visit_id_and_selected_mode(env):
    resp = await _rooms(env, cat_asset="yui_neko")
    assert resp.status_code == 202
    body = resp.json()
    assert set(body) == {"visit_id", "phase", "visit_mode"}
    assert body["phase"] == "pending" and body["visit_mode"] == "model"
    rt = rtm.get_runtime("Host")
    assert (rt is not None and rt.visit_id == body["visit_id"] and rt.side == "host"
            and rt.cat_asset == "yui_neko")
    await settle()
    assert env.host.host.frames_of("visit_state_change", "pending")
    assert env.host.creds_calls == []   # Never contact Servers before capability gates.


@pytest.mark.parametrize("visit_mode,cat_requested", [("model", False), ("cat", True)])
async def test_room_mode_is_selected_per_visit_even_when_cat_feature_is_enabled(
    env, monkeypatch, visit_mode, cat_requested,
):
    monkeypatch.setattr(http, "VISIT_CAT_SCENE_ENABLED", True)
    monkeypatch.setattr(rtm, "VISIT_CAT_SCENE_ENABLED", True)
    fields = {"visit_mode": visit_mode}
    if cat_requested:
        fields["target_user_id"] = "22222222-2222-4222-8222-222222222222"
    resp = await _rooms(env, **fields)
    assert resp.status_code == 202 and resp.json()["visit_mode"] == visit_mode
    rt = rtm.get_runtime("Host")
    assert rt is not None and rt.cat_scene_requested is cat_requested


async def test_cat_mode_requires_a_direct_friend_target(env, monkeypatch):
    monkeypatch.setattr(http, "VISIT_CAT_SCENE_ENABLED", True)
    monkeypatch.setattr(rtm, "VISIT_CAT_SCENE_ENABLED", True)
    resp = await _rooms(env, visit_mode="cat")
    assert resp.status_code == 400
    assert resp.json()["code"] == "cat_visit_requires_target"
    assert _no_slot() and env.host.creds_calls == []


async def test_cat_mode_refuses_explicitly_while_release_gate_is_off(env, monkeypatch):
    monkeypatch.setattr(http, "VISIT_CAT_SCENE_ENABLED", False)
    resp = await _rooms(env, visit_mode="cat")
    assert resp.status_code == 409
    assert resp.json()["code"] == "VISIT_CAT_SCENE_UNAVAILABLE"
    assert _no_slot()


async def test_user_switch_off_refuses_rooms_and_join_without_going_online(env):
    # Disabled visitEnabled rejects creating/joining rooms without reservation/credentials/forwarded previews.
    env.host.settings["visitEnabled"] = False
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["code"] == "VISIT_DISABLED"
    assert _no_slot() and env.host.creds_calls == []
    env.guest.settings.pop("visitEnabled")   # Missing means disabled.
    join = await _join(env)
    assert join.status_code == 409 and join.json()["code"] == "VISIT_DISABLED"
    assert env.preview_calls == [] and _no_slot("Guest") and env.guest.creds_calls == []
    # Enable and allow normally.
    env.host.settings["visitEnabled"] = True
    env.use(env.host)
    assert (await _rooms(env)).status_code == 202


async def test_user_switch_is_checked_by_the_runtime_too(env):
    # start_visit also checks independently of HTTP, preventing caller bypasses.
    env.host.settings["visitEnabled"] = False
    with pytest.raises(rtm.VisitRefused) as refused:
        await rtm.start_visit("Host", "host")   # Fixture wrapper injects host-side deps.
    assert refused.value.status == 409 and refused.value.body["code"] == "VISIT_DISABLED"
    assert _no_slot() and env.host.creds_calls == []


async def test_rooms_rejects_bad_fields_before_reserving(env):
    assert (await _rooms(env, catgirl="")).status_code == 400
    assert (await _rooms(env, crop="giant")).json()["code"] == "crop_format"
    assert (await _rooms(env, visit_mode="tiger")).json()["code"] == "visit_mode_format"
    assert _no_slot()


@pytest.mark.parametrize("visit_mode", [[], {}, ["cat"]])
async def test_unhashable_visit_modes_are_format_errors(env, visit_mode):
    rooms = await _rooms(env, visit_mode=visit_mode)
    env.use(env.guest)
    async with env.client() as c:
        direct = await c.post(f"/api/visit/rooms/{VISIT_ID}/join-direct", headers=GOOD, json={
            "catgirl": "Guest", "confirm": True, "crop": "full", "visit_mode": visit_mode,
        })
    assert [response.status_code for response in (rooms, direct)] == [400, 400]
    assert [response.json()["code"] for response in (rooms, direct)] == [
        "visit_mode_format", "visit_mode_format",
    ]
    assert _no_slot() and _no_slot("Guest")


async def test_all_room_entry_paths_reject_an_unknown_cat_asset(env):
    host = await _rooms(env, cat_asset="pc-guessed-cat")
    guest = await _join(env, cat_asset="pc-guessed-cat")
    env.use(env.guest)
    async with env.client() as c:
        direct = await c.post(f"/api/visit/rooms/{VISIT_ID}/join-direct", headers=GOOD, json={
            "catgirl": "Guest", "confirm": True, "crop": "full", "cat_asset": "pc-guessed-cat",
        })
    assert [response.status_code for response in (host, guest, direct)] == [400, 400, 400]
    assert [response.json()["code"] for response in (host, guest, direct)] == [
        "cat_asset_format", "cat_asset_format", "cat_asset_format",
    ]
    assert env.preview_calls == [] and _no_slot() and _no_slot("Guest")


async def test_cached_preflight_failure_refuses_synchronously(env, monkeypatch):
    class Session:
        lanlan_name, visit_id = "Nobody", VISIT_ID

    # Settings/previous room checks failed in this page environment; transport WS retains the conclusion.
    transport_ws._record_preflight(Session(), {"ua": UA, "reason": "no_webrtc"}, False)
    resp = await _rooms(env)
    assert resp.status_code == 409
    assert resp.json()["code"] == "VISIT_UNSUPPORTED_ON_THIS_MACHINE" and resp.json()["reason"] == "no_webrtc"
    assert _no_slot() and env.host.creds_calls == []
    join = await _join(env)
    assert join.status_code == 409 and join.json()["code"] == "VISIT_UNSUPPORTED_ON_THIS_MACHINE"
    assert env.preview_calls == [] and _no_slot("Guest")
    # Other page environments remain unaffected.
    async with env.client() as c:
        other = await c.post("/api/visit/rooms", headers={**GOOD, "User-Agent": "Other/1.0"},
                             json={"catgirl": "Host"})
    assert other.status_code == 202


async def test_preflight_cache_expires_and_a_pass_clears_it(env, monkeypatch):
    transport_ws.remember_preflight(UA, False, "foreign_websocket")
    monkeypatch.setattr(transport_ws, "VISIT_CAPS_CACHE_TTL_S", -1)
    assert (await _rooms(env)).status_code == 202
    await teardown(env.host, clock=env.clock)
    monkeypatch.setattr(transport_ws, "VISIT_CAPS_CACHE_TTL_S", 600)
    transport_ws.remember_preflight(UA, False, "foreign_websocket")
    transport_ws.remember_preflight(UA, True, None)
    assert transport_ws.cached_preflight_failure(UA) is None


async def _unsettled_spool(config_dir, visit_id="visitunsettled00000001", size=4096):
    spool_dir = config_dir / "visit_spool"
    spool_dir.mkdir(parents=True, exist_ok=True)
    (spool_dir / f"{visit_id}.jsonl").write_bytes(b"x" * size)


async def test_upload_backlog_counts_unsettled_spools_and_refuses(env, monkeypatch):
    monkeypatch.setattr(tu, "VISIT_UPLOAD_PENDING_CAP_BYTES", 4096)
    # Unsettled spools alone, upload already succeeded but memory_server unavailable, still count toward admission quotas.
    await _unsettled_spool(env.host.config_dir)
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["code"] == "VISIT_UPLOAD_BACKLOG"
    assert _no_slot() and env.host.creds_calls == []
    await _unsettled_spool(env.guest.config_dir)
    join = await _join(env)
    assert join.status_code == 409 and join.json()["code"] == "VISIT_UPLOAD_BACKLOG"
    assert env.preview_calls == [] and _no_slot("Guest")


async def test_forget_in_progress_refuses_rooms_and_join_before_the_slot(env):
    await ClearingSentinels(env.host.config_dir).find_or_create(
        own_uid=OWN, scope="chars", own_char_uids=[HOST_CHAR_UID])
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["code"] == "VISIT_FORGET_IN_PROGRESS"
    assert "reason" not in resp.json()
    assert _no_slot()
    await ClearingSentinels(env.guest.config_dir).find_or_create(
        own_uid=OWN, scope="person", own_char_uids=[GUEST_CHAR_UID], peer_uid=HOST_UID)
    join = await _join(env)
    assert join.status_code == 409 and join.json()["code"] == "VISIT_FORGET_IN_PROGRESS"
    assert _no_slot("Guest") and env.guest.creds_calls == []


async def test_forget_of_another_character_or_account_does_not_block(env):
    sentinels = ClearingSentinels(env.host.config_dir)
    await sentinels.find_or_create(own_uid=OWN, scope="chars", own_char_uids=[GUEST_CHAR_UID])
    await sentinels.find_or_create(own_uid=OTHER_OWN, scope="chars", own_char_uids=[HOST_CHAR_UID])
    assert (await _rooms(env)).status_code == 202


async def test_unknown_account_counts_every_accounts_forget(env):
    env.own_uid = None
    await ClearingSentinels(env.host.config_dir).find_or_create(
        own_uid=OTHER_OWN, scope="chars", own_char_uids=[HOST_CHAR_UID])
    assert (await _rooms(env)).json()["code"] == "VISIT_FORGET_IN_PROGRESS"


def _break_log(config_dir, name="0" * 32):
    logs = config_dir / "visit_revocations"
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / f"{name}.json"
    path.write_text("{broken", encoding="utf-8")
    return path


async def test_unreadable_revocation_log_fails_closed(env):
    _break_log(env.host.config_dir)
    resp = await _rooms(env)
    assert resp.status_code == 409
    # Same legacy-frontend error code plus reason identifying unreadable blockers, without filenames/uids.
    assert resp.json() == {"ok": False, "code": "VISIT_FORGET_IN_PROGRESS", "reason": "forget_record_unreadable"}
    assert _no_slot()
    _break_log(env.guest.config_dir)
    join = await _join(env)
    assert join.status_code == 409
    assert join.json() == {"ok": False, "code": "VISIT_FORGET_IN_PROGRESS", "reason": "forget_record_unreadable"}
    assert _no_slot("Guest") and env.guest.creds_calls == []


async def test_unreadable_sentinel_without_scope_is_labelled_too(env):
    logs = env.host.config_dir / "visit_revocations"
    logs.mkdir(parents=True)
    (logs / f"clearing-{'0' * 32}.json").write_text("{torn", encoding="utf-8")
    assert (await _rooms(env)).json()["reason"] == "forget_record_unreadable"


async def test_unlistable_record_directory_refuses_without_offering_discard(env):
    # Unlistable directory also rejects fail-closed, without reason because discard endpoints face the same error.
    (env.host.config_dir / "visit_revocations").write_text("not a directory", encoding="utf-8")
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json() == {"ok": False, "code": "VISIT_FORGET_IN_PROGRESS"}
    assert _no_slot()
    memory_routes.configure_memory_routes(config_dir=lambda: env.host.config_dir)
    try:
        async with env.client() as c:
            discard = await c.post("/api/visit/memory/forget/discard_unreadable", headers=GOOD,
                                   json={"confirm": True})
    finally:
        memory_routes.configure_memory_routes(config_dir=memory_routes._default_config_dir)
    assert discard.status_code == 503 and discard.json()["code"] == "discard_failed"


async def test_real_open_log_is_the_plain_refusal_even_beside_a_damaged_one(env):
    from main_logic.visit.forget_runner import open_person_log
    from tests.unit.visit_memory_test_helpers import seed_roster

    await seed_roster(env.host.config_dir, own_uid=OWN, own_char="Host")
    await open_person_log(env.host.config_dir, own_uid=OWN, own_char="Host", own_char_uid=HOST_CHAR_UID,
                          peer_uid="1" * 24)
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json() == {"ok": False, "code": "VISIT_FORGET_IN_PROGRESS"}
    # Real clearing takes priority as cause: discarding corrupt records cannot help, so never recommend it.
    _break_log(env.host.config_dir)
    assert "reason" not in (await _rooms(env)).json()
    assert _no_slot()


async def test_discarding_unreadable_records_lets_admission_through(env):
    broken = _break_log(env.host.config_dir)
    assert (await _rooms(env)).json()["reason"] == "forget_record_unreadable"
    memory_routes.configure_memory_routes(config_dir=lambda: env.host.config_dir)
    try:
        async with env.client() as c:
            resp = await c.post("/api/visit/memory/forget/discard_unreadable", headers=GOOD,
                                json={"confirm": True})
    finally:
        memory_routes.configure_memory_routes(config_dir=memory_routes._default_config_dir)
    assert resp.json() == {"ok": True, "discarded": 1}
    assert not broken.exists()
    assert (await _rooms(env)).status_code == 202


async def test_rooms_waits_for_a_clearing_holding_the_admission_lock(env):
    held, release = asyncio.Event(), asyncio.Event()

    async def clearing():
        # Clearing acquires the same admission lock before writing sentinels, exposed through memory_routes' admission_lock hook.
        async with http.char_admission_lock(HOST_CHAR_UID):
            held.set()
            await release.wait()
            await ClearingSentinels(env.host.config_dir).find_or_create(
                own_uid=OWN, scope="chars", own_char_uids=[HOST_CHAR_UID])

    task = asyncio.ensure_future(clearing())
    await held.wait()
    request = asyncio.ensure_future(_rooms(env))
    await settle(60)
    assert not request.done()
    release.set()
    await task
    resp = await request
    assert resp.json()["code"] == "VISIT_FORGET_IN_PROGRESS" and _no_slot()


async def test_admission_lock_is_held_until_the_runtime_is_registered(env):
    env.gate_wait = asyncio.Event()
    request = asyncio.ensure_future(_rooms(env))
    await asyncio.wait_for(env.gate_entered.wait(), 5)   # Room creation holds locks and pauses in persona gates.

    async def clearing_sees_visit():
        async with http.char_admission_lock(HOST_CHAR_UID):
            return rtm.is_visit_route_active("Host")

    probe = asyncio.ensure_future(clearing_sees_visit())
    await settle(60)
    assert not probe.done()        # Clearing cannot acquire locks while room creation remains inside persona gates.
    env.gate_wait.set()
    assert (await request).status_code == 202
    assert await probe is True     # When clearing acquires locks, this visit is already registered active.


def test_forget_endpoints_share_the_admission_lock():
    # Package import gives clearing endpoints the same lock, effective before PR-09b since both belong here.
    import importlib

    importlib.reload(importlib.import_module("main_routers.visit_router"))
    try:
        assert memory_routes._hooks.admission_lock is http.char_admission_lock
    finally:
        memory_routes.configure_memory_routes(admission_lock=http.char_admission_lock)


async def test_runtime_refusals_pass_through_and_release_the_slot(env):
    env.gate = PersonaGate(ok=False, state="unreviewed")
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["code"] == "VISIT_PERSONA_UNREVIEWED"
    assert resp.json()["state"] == "unreviewed" and _no_slot()
    env.gate = PersonaGate(ok=True, state="ok", text="猫娘")
    env.account = None
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["code"] == "VISIT_LOGIN_REQUIRED" and _no_slot()
    env.account = "acct"
    env.host.host.precondition = "voice_session_active"
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "voice_session_active" and _no_slot()


async def test_character_changed_during_admission_is_refused(env):
    real = local_chars.resolve_char_uid

    async def stale(name):
        return "9" * 32        # Clearing checks resolve a different character after rename/name reuse.

    local_chars.resolve_char_uid = stale
    try:
        resp = await _rooms(env)
    finally:
        local_chars.resolve_char_uid = real
    assert resp.status_code == 409 and resp.json()["reason"] == "busy"
    rt = env.host.rt
    assert rt is not None and rt.finalize_reason == "busy"


# ── Cloud snapshots hand names to new characters: no visits until original rename migration finishes ──


def _handed_over(env_side, name, *, owner_uid="e" * 32, new="Moved"):
    """A cloudsave rename of another character that handed ``name`` over to this one, not yet migrated."""
    marker = {"old": name, "new": new, "uid": owner_uid, "source": "cloudsave", "handed_over": [name]}
    (env_side.config_dir / "visit_peers.json").write_text(
        json.dumps({"pending_rename": marker}), encoding="utf-8")
    return marker


class _TmpConfig:
    """Config-manager stand-in: never the real runtime directory."""

    def __init__(self, root):
        self.root = root

    def get_config_path(self, name):
        return self.root / name

    def get_runtime_config_path(self, name):
        return self.root / name


def _configured(monkeypatch, uid_of, root=None):
    async def readable(*_a, **_kw):
        return None

    if root is not None:
        monkeypatch.setattr(local_chars, "get_config_manager", lambda: _TmpConfig(root))

    async def load():
        return dict(uid_of)

    monkeypatch.setattr(local_chars, "ensure_characters_file_readable", readable)
    monkeypatch.setattr(local_chars, "load_local_characters", load)


async def test_a_handed_over_name_refuses_rooms_and_join_while_its_rename_cannot_settle(env, monkeypatch):
    async def busy(*_a, **_k):
        raise OSError("spool locked")

    monkeypatch.setattr(VisitSpool, "rename_own_char", busy)
    _configured(monkeypatch, {"Host": HOST_CHAR_UID, "Guest": GUEST_CHAR_UID, "Moved": "e" * 32}, env.host.config_dir)
    host_marker = _handed_over(env.host, "Host")
    # Original entries remain under Host; new visits would migrate to the original character. Omitting checks must fail mutations.
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "handover_pending"
    assert _no_slot() and env.host.creds_calls == []
    peers = json.loads((env.host.config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    assert peers["pending_rename"] == {**host_marker, "migrated": True}
    _handed_over(env.guest, "Guest")
    join = await _join(env)
    assert join.status_code == 409 and join.json()["reason"] == "handover_pending"
    assert _no_slot("Guest") and env.guest.creds_calls == []


async def test_a_handed_over_name_is_admitted_once_its_rename_settles(env, monkeypatch):
    _configured(monkeypatch, {"Host": HOST_CHAR_UID, "Moved": "e" * 32}, env.host.config_dir)
    _handed_over(env.host, "Host")
    # Reconcile at admission first, then create normally when migration finishes; always-reject/no-reconcile mutations must fail.
    assert (await _rooms(env)).status_code == 202
    peers = json.loads((env.host.config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    assert "pending_rename" not in peers


async def test_a_handed_over_name_waits_for_the_startup_recovery_without_reconciling(env, monkeypatch):
    from main_routers.visit_router import background

    running = {"v": True}
    monkeypatch.setattr(background, "startup_recovery_running", lambda: running["v"])
    _configured(monkeypatch, {"Host": HOST_CHAR_UID, "Moved": "e" * 32}, env.host.config_dir)
    marker = _handed_over(env.host, "Host")
    # Startup reconciliation migrates under renamed-character guards without config locks; admission must not reconcile concurrently,
    # risking marker-clear failure that delays all startup clear replay/backfill until next restart. Reject directly; reconciliation mutations fail.
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "handover_pending" and _no_slot()
    peers = json.loads((env.host.config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    assert peers["pending_rename"] == marker
    # After startup reconciliation ends unfinished, admission resumes reconciliation and allows completed migrations.
    running["v"] = False
    assert (await _rooms(env)).status_code == 202


async def test_a_name_handed_over_to_another_character_does_not_block(env, monkeypatch):
    async def unread():
        raise AssertionError("the character config is not read when nothing is handed over to this character")

    monkeypatch.setattr(local_chars, "load_local_characters", unread)
    _handed_over(env.host, "Other")
    # Different handed-off names: create normally without reading character configuration or taking config locks.
    assert (await _rooms(env)).status_code == 202


async def test_a_handed_over_name_with_a_missing_character_config_refuses(env, monkeypatch, tmp_path):
    seed = tmp_path / "seed" / "characters.json"
    seed.parent.mkdir()
    seed.write_text(json.dumps({"猫娘": {"Host": {"_reserved": {"character_uid": HOST_CHAR_UID}}}}), encoding="utf-8")

    class Config:
        def get_config_path(self, name):
            # Missing runtime files fall back to bundled seed files, matching real ConfigManager.
            return seed

        def get_runtime_config_path(self, name):
            return tmp_path / "missing" / name

        async def aload_characters(self):
            # Seed fallback has only Host, not the original character uid e….
            return {"猫娘": {"Host": {"_reserved": {"character_uid": HOST_CHAR_UID}}}}

    monkeypatch.setattr(local_chars, "get_config_manager", lambda: Config())
    _handed_over(env.host, "Host")
    # Handoff markers prove prior characters: missing files cannot mean fresh installs and justify default-seed reconciliation,
    # which mistakes originals for deleted and removes markers without migration. Reject unresolved cases; missing/seed-file mutations fail.
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "handover_pending" and _no_slot()
    peers = json.loads((env.host.config_dir / "visit_peers.json").read_text(encoding="utf-8"))
    assert "pending_rename" in peers


async def test_a_handed_over_name_with_an_unreadable_character_config_refuses(env, monkeypatch):
    async def broken(*_a, **_kw):
        raise OSError("characters.json unreadable")

    monkeypatch.setattr(local_chars, "ensure_characters_file_readable", broken)
    monkeypatch.setattr(local_chars, "get_config_manager", lambda: _TmpConfig(env.host.config_dir))
    _handed_over(env.host, "Host")
    # Reconciliation needs readable character configuration: defer on read failure, never infer no handoff.
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "handover_pending" and _no_slot()


async def test_a_failed_handover_check_refuses(env, monkeypatch):
    from main_logic.visit import char_lifecycle

    async def broken(*_a, **_k):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(char_lifecycle, "handover_blocks_visit", broken)
    _handed_over(env.host, "Host")
    # Failed checks mean unknown; reject for now, never infer no handoff. Fail-open mutations must fail.
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "handover_pending" and _no_slot()


# ── Invitation preview and joining ──


async def _preview(env, code=INVITE):
    env.use(env.guest)
    async with env.client() as c:
        return await c.get(f"/api/visit/invites/{code}/preview", headers=GOOD)


async def test_preview_returns_the_dialog_fields_without_the_host_uid(env):
    resp = await _preview(env)
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"visit_id": VISIT_ID, "host_display_name": "Mimi", "host_short_code": HOST_UID[:6].upper(),
                    "cross_region": False, "expires_at": NOW + 600, "locally_blocked": False}
    assert HOST_UID not in resp.text
    # Read-only: no reservations/iframes/credentials, leaving the same invitation joinable afterward.
    assert _no_slot("Guest") and env.guest.creds_calls == []
    assert (await _join(env)).status_code == 202


async def test_preview_keeps_a_peer_card_name_that_is_also_installed_locally(env):
    env.preview_display_name = "Host"
    body = (await _preview(env)).json()
    assert body["host_display_name"] == "Host"
    assert body["host_short_code"] == HOST_UID[:6].upper()


async def test_preview_marks_a_locally_blocked_host(env):
    await Blocklist(env.guest.config_dir).ablock(HOST_UID, display_name_at_block="Mimi")
    body = (await _preview(env)).json()
    assert body["locally_blocked"] is True and "host_visit_uid" not in body


@pytest.mark.parametrize("mode,status,code", [
    ("404", 404, "invite_invalid"), ("410", 410, "invite_expired"), ("403", 403, "VISIT_BANNED"),
    ("429", 429, "rate_limited"), ("401", 409, "VISIT_LOGIN_REQUIRED"), ("503", 503, "servers_unreachable"),
    ("quota", 429, "VISIT_QUOTA_EXCEEDED"),
    ("concurrency", 429, "VISIT_CONCURRENCY_LIMIT"),
])
async def test_preview_maps_servers_errors(env, mode, status, code):
    env.preview_mode = mode
    resp = await _preview(env)
    assert resp.status_code == status and resp.json()["code"] == code
    if mode == "429":
        assert resp.json()["retry_after_s"] == 9
    assert _no_slot("Guest")


async def test_preview_rejects_a_malformed_code_before_any_network(env):
    resp = await _preview(env, code="abcdefghij")
    assert resp.status_code == 400 and resp.json()["code"] == "invite_code_format"
    assert env.preview_calls == []


async def test_join_answers_202_and_reuses_a_recent_preview(env):
    await _preview(env)
    resp = await _join(env, cat_asset="yui_neko")
    assert resp.status_code == 202
    assert resp.json() == {"ok": True, "visit_id": VISIT_ID, "phase": "pending"}
    assert env.preview_calls == [INVITE]      # Reuse previews within sixty seconds.
    rt = rtm.get_runtime("Guest")
    assert (rt is not None and rt.side == "guest" and rt.invite_code == INVITE
            and rt.cat_asset == "yui_neko")


async def test_join_fetches_the_preview_when_none_is_recent(env, monkeypatch):
    await _preview(env)
    monkeypatch.setattr(http, "VISIT_INVITE_PREVIEW_REUSE_S", -1)
    assert (await _join(env)).status_code == 202
    assert env.preview_calls == [INVITE, INVITE]


async def test_join_refuses_a_blocked_host_before_the_slot_and_credentials(env):
    await Blocklist(env.guest.config_dir).ablock(HOST_UID, display_name_at_block="Mimi")
    resp = await _join(env)
    assert resp.status_code == 409
    assert resp.json()["code"] == "VISIT_INVITE_INVALID" and resp.json()["details"] == {"reason": "peer_blocked"}
    assert _no_slot("Guest") and env.guest.creds_calls == []


async def test_join_with_a_reused_preview_still_reads_the_current_blocklist(env):
    await _preview(env)
    await Blocklist(env.guest.config_dir).ablock(HOST_UID, display_name_at_block="Mimi")
    assert (await _join(env)).json()["details"] == {"reason": "peer_blocked"}


async def test_join_refuses_a_preview_of_another_visit(env):
    env.preview_visit_id = "ZzZzZzZzZzZzZzZzZzZzZz"
    resp = await _join(env)
    assert resp.status_code == 409 and resp.json()["details"] == {"reason": "invite_invalid"}
    assert _no_slot("Guest")


@pytest.mark.parametrize("mode,status,reason", [
    ("404", 409, "invite_invalid"), ("410", 409, "invite_expired"), ("503", 503, None), ("403", 403, None),
])
async def test_join_maps_preview_failures(env, mode, status, reason):
    env.preview_mode = mode
    resp = await _join(env)
    assert resp.status_code == status
    if reason:
        assert resp.json()["code"] == "VISIT_INVITE_INVALID" and resp.json()["details"] == {"reason": reason}
    assert _no_slot("Guest") and env.guest.creds_calls == []


@pytest.mark.parametrize("bad", ["..%2F..%2Fvisit_blocklist", "a.b.c.d.e.f.g.h.i.j.k.l", "short", "x" * 23])
async def test_join_rejects_a_malformed_visit_id_without_touching_disk(env, bad):
    before = sorted(p.name for p in env.guest.config_dir.rglob("*"))
    resp = await _join(env, visit_id=bad)
    assert resp.status_code in (400, 404)
    assert sorted(p.name for p in env.guest.config_dir.rglob("*")) == before
    assert env.preview_calls == [] and _no_slot("Guest")


async def test_join_format_gates(env):
    assert (await _join(env, invite_code="abc")).json()["code"] == "invite_code_format"
    assert (await _join(env, confirm=False)).json()["code"] == "confirm_required"
    body = {"catgirl": "Guest", "invite_code": INVITE}
    env.use(env.guest)
    async with env.client() as c:
        resp = await c.post(f"/api/visit/rooms/{VISIT_ID}/join", headers=GOOD, json=body)
    assert resp.status_code == 400 and resp.json()["code"] == "confirm_required"
    assert env.preview_calls == [] and _no_slot("Guest")


async def test_join_applies_the_guest_crop_preference(env):
    resp = await _join(env, crop="upper")
    assert resp.status_code == 202
    runtime = rtm.get_runtime("Guest")
    assert runtime is not None and runtime.side == "guest"
    assert runtime.crop == "upper"


async def test_join_rejects_an_unknown_crop_before_preview(env):
    resp = await _join(env, crop="giant")
    assert resp.status_code == 400 and resp.json()["code"] == "crop_format"
    assert env.preview_calls == [] and _no_slot("Guest")


# ── Invitation codes never enter logs ──


async def test_invite_code_is_redacted_on_both_log_hops(env, caplog):
    from uvicorn.logging import AccessFormatter

    caplog.set_level(logging.INFO, logger="httpx2")
    caplog.set_level(logging.INFO, logger="uvicorn.access")
    await _preview(env)   # Outbound httpx request logs contain Servers preview URLs.
    # Inbound uvicorn access-log paths are argument three.
    logging.getLogger("uvicorn.access").info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", "GET",
                                             f"/api/visit/invites/{INVITE}/preview", "1.1", 200)
    hops = {r.name for r in caplog.records if "/invites/***/preview" in r.getMessage()}
    assert hops == {"httpx2", "uvicorn.access"}
    assert INVITE not in caplog.text
    access = [r for r in caplog.records if r.name == "uvicorn.access"][-1]
    # uvicorn positional formatting retains argument count and remains valid after rewriting.
    assert "/invites/***/preview" in AccessFormatter('%(request_line)s %(status_code)s').format(access)
    # Probes/typos without /preview still carry redeemable invitation codes; redact too.
    logging.getLogger("uvicorn.access").info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", "GET",
                                             f"/api/visit/invites/{INVITE}", "1.1", 404)
    assert any(r.getMessage().endswith('/invites/*** HTTP/1.1" 404') for r in caplog.records)
    assert INVITE not in caplog.text


# ── Reception / ending ──


async def test_accept_forwards_to_the_matching_host_runtime(env):
    calls = []

    class Stub:
        visit_id, creds, admitted_account = VISIT_ID, None, "acct"

        async def accept(self, accept):
            calls.append(accept)
            return 200, {"ok": True}

    rtm._runtimes["Host"] = Stub()
    try:
        async with env.client() as c:
            ok = await c.post(f"/api/visit/rooms/{VISIT_ID}/accept", headers=GOOD,
                              json={"catgirl": "Host", "accept": False})
            other = await c.post("/api/visit/rooms/ZzZzZzZzZzZzZzZzZzZzZz/accept", headers=GOOD,
                                 json={"catgirl": "Host", "accept": True})
            bad = await c.post(f"/api/visit/rooms/{VISIT_ID}/accept", headers=GOOD,
                               json={"catgirl": "Host", "accept": "yes"})
    finally:
        del rtm._runtimes["Host"]
    assert ok.status_code == 200 and calls == [False]
    assert other.status_code == 404 and other.json()["error"] == "no_pending_invite"
    assert bad.status_code == 400


async def test_accept_true_is_refused_once_the_user_switch_is_off(env):
    # Visit permission disabled before shutdown hooks end this visit: reject reception, still allow declining.
    calls = []

    class Stub:
        visit_id, creds, admitted_account = VISIT_ID, None, "acct"

        async def accept(self, accept):
            calls.append(accept)
            return 200, {"ok": True}

    env.host.settings["visitEnabled"] = False
    rtm._runtimes["Host"] = Stub()
    try:
        async with env.client() as c:
            refused = await c.post(f"/api/visit/rooms/{VISIT_ID}/accept", headers=GOOD,
                                   json={"catgirl": "Host", "accept": True})
            declined = await c.post(f"/api/visit/rooms/{VISIT_ID}/accept", headers=GOOD,
                                    json={"catgirl": "Host", "accept": False})
    finally:
        del rtm._runtimes["Host"]
    assert refused.status_code == 409 and refused.json()["code"] == "VISIT_DISABLED"
    assert declined.status_code == 200 and calls == [False]


async def test_accept_before_the_guest_arrived_is_404(env):
    visit_id = (await _rooms(env)).json()["visit_id"]
    async with env.client() as c:
        resp = await c.post(f"/api/visit/rooms/{visit_id}/accept", headers=GOOD,
                            json={"catgirl": "Host", "accept": True})
    assert resp.status_code == 404 and resp.json()["error"] == "no_pending_invite"


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"kind": "greet"}, "visit_id_format"),
        ({"visit_id": "../x", "kind": "greet"}, "visit_id_format"),
        ({"visit_id": VISIT_ID}, "invalid_action"),
        ({"visit_id": VISIT_ID, "kind": "eat"}, "invalid_action"),
        ({"visit_id": VISIT_ID, "kind": True}, "invalid_action"),
        ({"visit_id": VISIT_ID, "kind": []}, "invalid_action"),
        ({"visit_id": VISIT_ID, "kind": "greet", "actor": "self"}, "invalid_fields"),
        ({"visit_id": VISIT_ID, "kind": "greet", "actor_side": "host"}, "invalid_fields"),
        ({"visit_id": VISIT_ID, "kind": "greet", "seed": 7}, "invalid_fields"),
        ({"visit_id": VISIT_ID, "kind": "greet", "unknown": 1}, "invalid_fields"),
    ],
)
async def test_cat_action_accepts_only_visit_id_and_kind(env, body, code):
    async with env.client() as c:
        resp = await c.post("/api/visit/route/cat-action", headers=GOOD, json=body)
    assert resp.status_code == 400 and resp.json()["code"] == code


async def test_cat_action_uses_owned_runtime_and_preserves_body_csrf(env):
    calls = []

    class Stub:
        creds, admitted_account = None, "acct"

        async def request_cat_action(self, kind):
            calls.append(kind)
            return 202, {"ok": True, "queued": kind}

    rtm._by_visit[VISIT_ID] = Stub()
    try:
        async with env.client() as c:
            response = await c.post(
                "/api/visit/route/cat-action",
                headers={"Origin": ORIGIN, "User-Agent": UA},
                json={"visit_id": VISIT_ID, "kind": "play", "_csrf_token": AUTOSTART_CSRF_TOKEN},
            )
    finally:
        rtm._by_visit.pop(VISIT_ID, None)
    assert response.status_code == 202
    assert response.json() == {"ok": True, "queued": "play"}
    assert calls == ["play"]


async def test_cat_action_accepts_move_as_an_owner_authored_action(env):
    calls = []

    class Stub:
        creds, admitted_account = None, "acct"

        async def request_cat_action(self, kind):
            calls.append(kind)
            return 202, {"ok": True, "queued": kind}

    rtm._by_visit[VISIT_ID] = Stub()
    try:
        async with env.client() as c:
            response = await c.post(
                "/api/visit/route/cat-action",
                headers=GOOD,
                json={"visit_id": VISIT_ID, "kind": "move"},
            )
    finally:
        rtm._by_visit.pop(VISIT_ID, None)
    assert response.status_code == 202
    assert response.json() == {"ok": True, "queued": "move"}
    assert calls == ["move"]


async def test_cat_action_hides_unknown_and_another_accounts_visits(env):
    calls = []

    class Stub:
        creds, admitted_account = None, "acct"

        async def request_cat_action(self, kind):
            calls.append(kind)
            return 200, {"ok": True}

    async with env.client() as c:
        unknown = await c.post("/api/visit/route/cat-action", headers=GOOD,
                               json={"visit_id": VISIT_ID, "kind": "rest"})
        rtm._by_visit[VISIT_ID] = Stub()
        try:
            env.account = "someone-else"
            other = await c.post("/api/visit/route/cat-action", headers=GOOD,
                                 json={"visit_id": VISIT_ID, "kind": "rest"})
        finally:
            rtm._by_visit.pop(VISIT_ID, None)
    assert unknown.status_code == 404 and unknown.json()["code"] == "unknown_visit"
    assert other.status_code == 404 and other.json()["code"] == "unknown_visit"
    assert calls == []


async def test_cat_action_passes_runtime_refusal_through(env):
    class Stub:
        creds, admitted_account = None, "acct"

        async def request_cat_action(self, kind):
            assert kind == "greet"
            return 409, {"ok": False, "code": "CAT_ACTION_BUSY"}

    rtm._by_visit[VISIT_ID] = Stub()
    try:
        async with env.client() as c:
            response = await c.post("/api/visit/route/cat-action", headers=GOOD,
                                    json={"visit_id": VISIT_ID, "kind": "greet"})
    finally:
        rtm._by_visit.pop(VISIT_ID, None)
    assert response.status_code == 409
    assert response.json() == {"ok": False, "code": "CAT_ACTION_BUSY"}


_CAT_POSE_BODY = {
    "visit_id": VISIT_ID, "phase": "sample", "motion_id": 1, "sample_seq": 1,
    "x_q16": 1000, "y_q16": 2000, "mode": "walk", "facing": "right",
    "tier": "cat1", "slot": "movement.cat1.walking",
}


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"actor": "self"}, "invalid_fields"),
        ({"actor_side": "host"}, "invalid_fields"),
        ({"url": "/cat.gif"}, "invalid_fields"),
        ({"x": 10}, "invalid_fields"),
        ({"phase": "move"}, "invalid_phase"),
        ({"motion_id": True}, "invalid_pose"),
        ({"sample_seq": 0}, "invalid_pose"),
        ({"x_q16": 65536}, "invalid_pose"),
        ({"mode": "teleport"}, "invalid_pose"),
        ({"mode": []}, "invalid_pose"),
        ({"facing": []}, "invalid_pose"),
        ({"slot": []}, "invalid_pose"),
        ({"tier": "cat2", "slot": "movement.cat1.walking"}, "invalid_pose"),
        ({"slot": "https://example.test/cat.gif"}, "invalid_pose"),
    ],
)
async def test_cat_pose_has_a_strict_normalized_allowlist(env, change, code):
    async with env.client() as c:
        response = await c.post(
            "/api/visit/route/cat-pose", headers=GOOD, json={**_CAT_POSE_BODY, **change},
        )
    assert response.status_code == 400 and response.json()["code"] == code


async def test_cat_pose_uses_owned_runtime_and_preserves_body_csrf(env):
    calls = []

    class Stub:
        creds, admitted_account = None, "acct"

        async def request_cat_pose(self, phase, pose):
            calls.append((phase, pose))
            return 202, {"ok": True, "phase": phase}

    rtm._by_visit[VISIT_ID] = Stub()
    try:
        async with env.client() as c:
            response = await c.post(
                "/api/visit/route/cat-pose",
                headers={"Origin": ORIGIN, "User-Agent": UA},
                json={**_CAT_POSE_BODY, "_csrf_token": AUTOSTART_CSRF_TOKEN},
            )
    finally:
        rtm._by_visit.pop(VISIT_ID, None)
    assert response.status_code == 202 and response.json() == {"ok": True, "phase": "sample"}
    assert calls == [("sample", {
        key: value for key, value in _CAT_POSE_BODY.items() if key not in {"visit_id", "phase"}
    })]


async def test_cat_pose_hides_unknown_and_another_accounts_visits(env):
    calls = []

    class Stub:
        creds, admitted_account = None, "acct"

        async def request_cat_pose(self, phase, pose):
            calls.append((phase, pose))
            return 202, {"ok": True}

    async with env.client() as c:
        unknown = await c.post("/api/visit/route/cat-pose", headers=GOOD, json=_CAT_POSE_BODY)
        rtm._by_visit[VISIT_ID] = Stub()
        try:
            env.account = "someone-else"
            other = await c.post("/api/visit/route/cat-pose", headers=GOOD, json=_CAT_POSE_BODY)
        finally:
            rtm._by_visit.pop(VISIT_ID, None)
    assert unknown.status_code == 404 and unknown.json()["code"] == "unknown_visit"
    assert other.status_code == 404 and other.json()["code"] == "unknown_visit"
    assert calls == []


_CAT_WORLD_INTENT_BODY = {
    "visit_id": VISIT_ID, "intent_id": 1, "kind": "yarn_grab",
    "x_q16": 1000, "y_q16": 2000,
}
_CAT_WORLD_STATE_BODY = {
    "visit_id": VISIT_ID, "phase": "commit", "world_seq": 1,
    "yarn_active": True, "yarn_x_q16": 1000, "yarn_y_q16": 2000,
    "yarn_vx_q12": 2, "yarn_vy_q12": -3, "yarn_holder": "guest",
    "question_active": False, "question_x_q16": 3000,
    "question_y_q16": 4000, "collision_seq": 0,
}


@pytest.mark.parametrize(("path", "body", "change", "code"), [
    ("cat-world-intent", _CAT_WORLD_INTENT_BODY, {"actor": "self"}, "invalid_fields"),
    ("cat-world-intent", _CAT_WORLD_INTENT_BODY, {"kind": "move"}, "invalid_intent"),
    ("cat-world-intent", _CAT_WORLD_INTENT_BODY, {"kind": []}, "invalid_intent"),
    ("cat-world-pointer", _CAT_WORLD_INTENT_BODY, {"kind": None}, "invalid_fields"),
    ("cat-world-pointer", {k: v for k, v in _CAT_WORLD_INTENT_BODY.items() if k != "kind"},
     {"x_q16": 65536}, "invalid_pointer"),
    ("cat-world-state", _CAT_WORLD_STATE_BODY, {"window_width": 100}, "invalid_fields"),
    ("cat-world-state", _CAT_WORLD_STATE_BODY, {"yarn_vx_q12": 4096}, "invalid_state"),
    ("cat-world-state", _CAT_WORLD_STATE_BODY, {"yarn_holder": "self"}, "invalid_state"),
    ("cat-world-state", _CAT_WORLD_STATE_BODY, {"yarn_holder": []}, "invalid_state"),
])
async def test_cat_world_http_has_strict_fixed_normalized_fields(env, path, body, change, code):
    async with env.client() as c:
        response = await c.post(
            f"/api/visit/route/{path}", headers=GOOD, json={**body, **change},
        )
    assert response.status_code == 400 and response.json()["code"] == code


async def test_cat_world_http_forwards_owned_inputs_and_host_only_refusal(env):
    calls = []

    class Stub:
        creds, admitted_account = None, "acct"

        async def request_cat_world_intent(self, intent):
            calls.append(("intent", intent))
            return 202, {"ok": True, "intent_id": intent["intent_id"]}

        async def request_cat_world_pointer(self, pointer):
            calls.append(("pointer", pointer))
            return 202, {"ok": True, "intent_id": pointer["intent_id"]}

        async def request_cat_world_state(self, phase, state):
            calls.append(("state", phase, state))
            return 409, {"ok": False, "code": "VISIT_CAT_WORLD_HOST_ONLY"}

    rtm._by_visit[VISIT_ID] = Stub()
    try:
        async with env.client() as c:
            intent = await c.post("/api/visit/route/cat-world-intent", headers=GOOD,
                                  json=_CAT_WORLD_INTENT_BODY)
            pointer = await c.post("/api/visit/route/cat-world-pointer", headers=GOOD, json={
                key: value for key, value in _CAT_WORLD_INTENT_BODY.items() if key != "kind"
            })
            state = await c.post("/api/visit/route/cat-world-state", headers=GOOD,
                                 json=_CAT_WORLD_STATE_BODY)
    finally:
        rtm._by_visit.pop(VISIT_ID, None)
    assert intent.status_code == pointer.status_code == 202
    assert state.status_code == 409 and state.json()["code"] == "VISIT_CAT_WORLD_HOST_ONLY"
    assert calls[0] == ("intent", {k: v for k, v in _CAT_WORLD_INTENT_BODY.items()
                                   if k != "visit_id"})
    assert calls[1] == ("pointer", {k: v for k, v in _CAT_WORLD_INTENT_BODY.items()
                                    if k not in {"visit_id", "kind"}})
    assert calls[2][0:2] == ("state", "commit")
    assert calls[2][2] == {k: v for k, v in _CAT_WORLD_STATE_BODY.items()
                            if k not in {"visit_id", "phase"}}


async def test_route_end_ends_a_waiting_visit_and_validates_its_body(env):
    visit_id = (await _rooms(env)).json()["visit_id"]
    async with env.client() as c:
        for body, code in (
            ({"lanlan_name": "Host", "visit_id": "../x", "reason": "recall"}, "visit_id_format"),
            ({"lanlan_name": "Host", "visit_id": visit_id, "reason": "later"}, "invalid_reason"),
            ({"visit_id": visit_id, "reason": "recall"}, "lanlan_name_required"),
        ):
            resp = await c.post("/api/visit/route/end", headers=GOOD, json=body)
            assert resp.status_code == 400 and resp.json()["code"] == code
        unknown = await c.post("/api/visit/route/end", headers=GOOD,
                               json={"lanlan_name": "Host", "visit_id": VISIT_ID, "reason": "recall"})
        assert unknown.status_code == 404
        resp = await c.post("/api/visit/route/end", headers=GOOD,
                            json={"lanlan_name": "Host", "visit_id": visit_id, "reason": "recall"})
    assert resp.status_code == 200 and resp.json()["mode"] == "finalize"
    assert env.host.rt.finalize_reason == "recall"


# ── Status ──


def _keys(obj) -> set:
    if isinstance(obj, dict):
        return set(obj) | {k for v in obj.values() for k in _keys(v)}
    if isinstance(obj, list):
        return {k for v in obj for k in _keys(v)}
    return set()


async def test_state_never_carries_the_invite_code(env):
    await _rooms(env)
    rt = env.host.rt
    Wire().attach(rt, None, HOST_VID)
    await through_gate(rt)
    await rt.on_transport_state({"state": "joined", "peer_present": False})
    await settle()
    assert rt.phase == "invite_ready"
    async with env.client() as c:
        resp = await c.get("/api/visit/state?catgirl=Host", headers=GOOD)
    assert resp.status_code == 200 and resp.json()["phase"] == "invite_ready"
    assert "invite_code" not in _keys(resp.json()) and INVITE not in resp.text


async def test_state_restores_host_invitation_target_only_to_its_owner(env):
    await _rooms(env)
    target = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    env.host.rt.target_user_id = target
    async with env.client() as client:
        restored = await client.get("/api/visit/state?catgirl=Host", headers=GOOD)
        env.account = "someone-else"
        hidden = await client.get("/api/visit/state?catgirl=Host", headers=GOOD)
    assert restored.json()["target_user_id"] == target
    assert restored.json()["phase"] == "pending"
    assert "target_user_id" not in hidden.json() and target not in hidden.text
    assert "invite_code" not in restored.json()


async def test_current_host_room_recovers_only_the_owned_pending_invite(env):
    async with env.client() as c:
        missing = await c.get("/api/visit/rooms/current?catgirl=Host", headers=GOOD)
    assert missing.status_code == 404

    await _rooms(env)
    async with env.client() as c:
        pending = await c.get("/api/visit/rooms/current?catgirl=Host", headers=GOOD)
    assert pending.status_code == 200
    assert pending.json()["phase"] == "pending" and "invite_code" not in pending.json()

    rt = env.host.rt
    Wire().attach(rt, None, HOST_VID)
    await through_gate(rt)
    await rt.on_transport_state({"state": "joined", "peer_present": False})
    await settle()
    async with env.client() as c:
        ready = await c.get("/api/visit/rooms/current?catgirl=Host", headers=GOOD)
        env.account = "someone-else"
        hidden = await c.get("/api/visit/rooms/current?catgirl=Host", headers=GOOD)
    assert ready.status_code == 200
    assert ready.json() == {"visit_id": rt.visit_id, "phase": "invite_ready", "visit_mode": "model",
                            "invite_code": INVITE, "invite_expires_at": NOW + 600}
    assert hidden.status_code == 404 and INVITE not in hidden.text


async def test_create_room_after_restart_always_mints_a_fresh_local_visit_id(env):
    created = await _rooms(env)
    assert created.status_code == 202
    assert created.json()["phase"] == "pending"
    assert created.json()["visit_id"] != VISIT_ID
    assert env.host.rt is not None and env.host.rt.visit_id == created.json()["visit_id"]


async def test_create_room_waits_for_desktop_restart_cleanup(env, monkeypatch):
    async def cleanup_failed():
        return cr.VisitServersUnreachable("desktop_restart_reset")

    monkeypatch.setattr(display_socket, "wait_desktop_restart_reset", cleanup_failed)
    async with env.client() as c:
        response = await c.post("/api/visit/rooms", headers=GOOD, json={"catgirl": "Host"})
    assert response.status_code == 503
    assert response.json()["code"] == "servers_unreachable"
    assert env.host.rt is None


async def test_create_room_asks_for_login_when_desktop_restart_cleanup_needs_it(env, monkeypatch):
    async def no_local_invites():
        return 0

    async def signed_out():
        raise cr.VisitLoginRequired()

    monkeypatch.setattr(rtm, "reset_pending_host_invites_for_desktop_restart", no_local_invites)
    monkeypatch.setattr(cr, "cancel_pending_host_invites", signed_out)
    await display_socket._reset_for_new_desktop_run({"desktop_run_id": "desktop-a"})
    await display_socket._reset_for_new_desktop_run({"desktop_run_id": "desktop-b"})
    async with env.client() as c:
        response = await c.post("/api/visit/rooms", headers=GOOD, json={"catgirl": "Host"})
    # Symmetric with the startup reset: signed out is a login prompt, not "servers unreachable".
    assert response.status_code == 409
    assert response.json()["code"] == "VISIT_LOGIN_REQUIRED"
    assert env.host.rt is None


async def test_create_room_refuses_when_startup_invite_cleanup_failed(env, monkeypatch):
    async def cleanup_failed():
        return cr.VisitServersUnreachable("startup_invite_reset")

    monkeypatch.setattr(background, "wait_startup_invite_reset", cleanup_failed)
    async with env.client() as c:
        response = await c.post("/api/visit/rooms", headers=GOOD, json={"catgirl": "Host"})
    assert response.status_code == 503
    assert response.json()["code"] == "servers_unreachable"
    assert env.host.rt is None


async def test_create_room_asks_for_login_when_startup_invite_cleanup_needs_it(env, monkeypatch):
    async def signed_out():
        return cr.VisitLoginRequired("no_session")

    monkeypatch.setattr(background, "wait_startup_invite_reset", signed_out)
    async with env.client() as c:
        response = await c.post("/api/visit/rooms", headers=GOOD, json={"catgirl": "Host"})
    assert response.status_code == 409
    assert response.json()["code"] == "VISIT_LOGIN_REQUIRED"
    assert env.host.rt is None


async def test_state_of_an_idle_character_has_the_same_keys(env):
    async with env.client() as c:
        idle = (await c.get("/api/visit/state?catgirl=Host", headers=GOOD)).json()
        await c.post("/api/visit/rooms", headers=GOOD, json={"catgirl": "Host"})
        live = (await c.get("/api/visit/state?catgirl=Host", headers=GOOD)).json()
        bad = await c.get("/api/visit/state", headers=GOOD)
    assert idle["active"] is False and idle["phase"] is None
    assert set(idle) == set(live) and live["active"] is True and live["phase"] == "pending"
    assert bad.status_code == 400


async def test_state_reports_release_switch_and_default_tier(env, monkeypatch):
    # Settings use enabled for visit-group visibility and default_tier for readonly tiers (§5 PR-13).
    async with env.client() as c:
        on = (await c.get("/api/visit/state?catgirl=Host", headers=GOOD)).json()
        monkeypatch.setattr(visit_settings, "VISIT_ENABLED", False)
        off = (await c.get("/api/visit/state?catgirl=Host", headers=GOOD)).json()
    assert on["enabled"] is True and off["enabled"] is False
    assert on["default_tier"] == off["default_tier"] == "sd600"


# ── Transcript export ──

LINES = [
    {"ln": "h:1", "lp": 1, "side": "host", "ts": 1001.0, "from": "own_cat", "text": "你好", "truncated": False},
    {"ln": "g:1", "lp": 1, "side": "guest", "ts": 1002.0, "from": "peer_cat", "text": "喵", "truncated": False},
    {"ln": "g:2", "lp": 2, "side": "guest", "ts": 1003.0, "from": "peer_human", "text": "hi", "truncated": True},
]


async def _write_spool(config_dir, visit_id=VISIT_ID, peer_uid=HOST_UID):
    pair = derive_pair_id(OWN, peer_uid)
    spool = VisitSpool(config_dir, visit_id)
    await spool.open({
        "v": 1, "visit_id": visit_id, "role": "host", "own_uid": OWN, "own_char": "Host",
        "own_char_uid": HOST_CHAR_UID, "pair_id": pair, "peer_uid": peer_uid,
        "peer_char_id": derive_peer_char_id(peer_uid, "f" * 32), "peer_char_tag": "f" * 32,
        "started_at": NOW, "lang": "zh-CN",
    }, now=0.0)
    for line in LINES:
        await spool.append(line)
    await spool.close()
    return spool


def _upload_doc(visit_id=VISIT_ID, role="host"):
    lines = [{k: v for k, v in line.items() if k != "ln"} for line in LINES]
    return {"v": 1, "own_visit_uid": OWN, "own_char_uid": HOST_CHAR_UID, "transport": "trtc", "request": {
        "visit_id": visit_id, "role": role, "started_at": NOW, "ended_at": NOW + 5, "finalized_reason": "wrap_up",
        "usage": {"duration_s": 5, "llm_input_tokens": 0, "llm_output_tokens": 0, "tts_requests": 0,
                  "tts_chars": 0},
        "lines": lines, "anomalies": 2, "app_version": "1.2"}}


def _write_sealed(config_dir, visit_id=VISIT_ID):
    path = config_dir / "visit_spool" / f"{visit_id}.upload.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_upload_doc(visit_id)), encoding="utf-8")
    return path


def _write_stream(config_dir, visit_id=VISIT_ID):
    path = config_dir / "visit_spool" / f"{visit_id}.upload.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    records = [{"kind": "header", "visit_id": visit_id, "role": "guest", "own_visit_uid": OWN,
                "started_at": NOW, "own_char_uid": HOST_CHAR_UID, "app_version": "1.2", "transport": "trtc"}]
    records += [{"kind": "line", **{k: v for k, v in line.items() if k != "ln"}} for line in LINES]
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


async def _transcript(env, visit_id=VISIT_ID):
    async with env.client() as c:
        return await c.get(f"/api/visit/transcript?visit_id={visit_id}", headers=GOOD)


LOCAL_KEYS = {"visit_id", "peer_short_id", "peer_uid", "started_at", "transport", "lines", "anomalies", "source"}
LOCAL_LINE_KEYS = {"line_id", "lp", "side", "speaker_kind", "addressee", "ts", "text", "truncated", "i_done"}
CLOUD_LINE_KEYS = {"lp", "side", "from", "ts", "text", "truncated"}


async def test_transcript_reads_the_local_spool(env):
    await _write_spool(env.host.config_dir)
    resp = await _transcript(env)
    body = resp.json()
    assert resp.status_code == 200 and body["source"] == "spool"
    assert set(body) == LOCAL_KEYS and all(set(line) == LOCAL_LINE_KEYS for line in body["lines"])
    assert body["peer_uid"] == HOST_UID and body["peer_short_id"] == HOST_UID[:6].upper()
    assert [(line["line_id"], line["speaker_kind"], line["text"]) for line in body["lines"]] == [
        ("h:1", "cat", "你好"), ("g:1", "cat", "喵"), ("g:2", "human", "hi")]
    assert body["lines"][2]["truncated"] is True
    # Pending uploads settled; compared with cloud copies, empty here and adding nothing.
    assert env.servers.count(f"/api/visit/details/{VISIT_ID}") == 1


async def test_transcript_after_forget_has_no_peer_identity(env):
    spool = await _write_spool(env.host.config_dir)
    await spool.delete_peer_fields()
    body = (await _transcript(env)).json()
    assert body["source"] == "spool" and body["peer_uid"] is None and body["peer_short_id"] is None
    assert len(body["lines"]) == 3      # Clear-this-person erases identity, not text.


async def test_transcript_reads_memory_when_the_spool_is_gone(env, monkeypatch):
    class Peer:
        uid, short_id = HOST_UID, HOST_UID[:6].upper()

    class Creds:
        transport, visit_uid, account = "livekit", OWN, "acct"

    class Recent:
        visit_id, peer, creds, started_at_wall, ended_at_mono = VISIT_ID, Peer(), Creds(), NOW, 50.0

        def transcript_records(self):
            return [{k: v for k, v in line.items() if k != "ln"} for line in LINES]

        def visit_line_payload_from_record(self, record):
            return {"line_id": f"{record['side'][0]}:{record['lp']}", "addressee": {"side": "guest", "kind": "cat"},
                    "i_done": 2}

        def anomaly_count(self):
            return 3

        def wall(self):
            return NOW + 100

        def clock(self):
            return 60.0

    monkeypatch.setattr(rtm, "recent_runtime", lambda visit_id: Recent() if visit_id == VISIT_ID else None)
    _write_sealed(env.host.config_dir)   # Prefer memory over pending-upload files.
    body = (await _transcript(env)).json()
    assert body["source"] == "memory" and set(body) == LOCAL_KEYS | {"ended_at"}
    assert body["transport"] == "livekit" and body["anomalies"] == 3 and body["ended_at"] == NOW + 90
    assert body["lines"][0]["addressee"] == {"side": "guest", "kind": "cat"} and body["lines"][0]["i_done"] == 2


async def test_transcript_reads_the_pending_upload_before_the_cloud(env):
    _write_sealed(env.host.config_dir)
    body = (await _transcript(env)).json()
    assert body == {"source": "upload", "visit_id": VISIT_ID, "role": "host",
                    "lines": _upload_doc()["request"]["lines"]}
    assert env.servers.count(f"/api/visit/details/{VISIT_ID}") == 0


async def test_spool_and_pending_upload_are_read_once(env, monkeypatch):
    await _write_spool(env.host.config_dir)
    _write_sealed(env.host.config_dir)
    reads = []
    real = http.read_pending_upload_doc_sync
    monkeypatch.setattr(http, "read_pending_upload_doc_sync",
                        lambda *a: reads.append(a) or real(*a))
    body = (await _transcript(env)).json()
    # Crash uploads rebuild from streams: read once per request and derive spool transport from the same copy.
    assert body["source"] == "spool" and body["transport"] == "trtc" and len(reads) == 1


async def test_spool_anomalies_ignore_another_accounts_pending_upload(env):
    await _write_spool(env.host.config_dir)
    doc = _upload_doc()
    doc["own_visit_uid"] = OTHER_OWN      # Another shared-computer account's pending upload.
    path = env.host.config_dir / "visit_spool" / f"{VISIT_ID}.upload.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    body = (await _transcript(env)).json()
    assert body["source"] == "spool" and body["anomalies"] == 0 and body["transport"] is None


async def test_transcript_rebuilds_a_crashed_upload_stream_without_writing(env):
    path = _write_stream(env.host.config_dir)
    before = path.read_bytes()
    body = (await _transcript(env)).json()
    assert body["source"] == "upload" and body["role"] == "guest" and len(body["lines"]) == 3
    assert path.read_bytes() == before
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name]   # Read-only: neither seal nor delete streams.


def _details_rows(n, role="host"):
    rows = []
    for i in range(n):
        half = {"from": "own_cat", "ts": 1000.0 + i, "text": f"line {i}", "truncated": False}
        rows.append({"lp": i, "side": "host", role: half, ("guest" if role == "host" else "host"): None,
                     "status": "only_" + role})
    rows.reverse()       # Cloud ordering untrusted; sort (lp, side_rank) before returning.
    return rows


def _cloud_rows_covering(extra: int = 2):
    """Cloud details rows (requester = host) holding every line of ``LINES`` plus ``extra`` more."""
    rows = [{"lp": line["lp"], "side": line["side"], "status": "agree", "guest": None,
             "host": {"from": line["from"], "ts": line["ts"], "text": line["text"], "truncated": line["truncated"]}}
            for line in LINES]
    rows += [{"lp": 10 + i, "side": "host", "status": "only_host", "guest": None,
              "host": {"from": "own_cat", "ts": 2000.0 + i, "text": f"extra {i}", "truncated": False}}
             for i in range(extra)]
    return rows


async def test_transcript_falls_back_to_every_cloud_page(env):
    env.servers.details_lines = _details_rows(1200)
    resp = await _transcript(env)
    body = resp.json()
    assert resp.status_code == 200 and body["source"] == "cloud" and body["role"] == "host"
    assert set(body) == {"source", "visit_id", "role", "lines"}
    assert all(set(line) == CLOUD_LINE_KEYS for line in body["lines"])
    assert [line["lp"] for line in body["lines"]] == list(range(1200))
    details = [r for r in env.servers.requests if r.url.path == f"/api/visit/details/{VISIT_ID}"]
    queries = [parse_qs(r.url.query.decode()) for r in details]
    assert len(details) == 3 and all(q["limit"] == ["500"] for q in queries)
    assert [q.get("cursor") for q in queries] == [None, ["p1"], ["p2"]]


async def test_cloud_transcript_takes_this_sides_half(env, monkeypatch):
    rows = [{"lp": 1, "side": "host", "host": {"from": "own_cat", "ts": 1.0, "text": "主", "truncated": False},
             "guest": {"from": "peer_cat", "ts": 1.5, "text": "客看到的", "truncated": False}, "status": "differ"},
            {"lp": 2, "side": "guest", "host": None,
             "guest": {"from": "own_cat", "ts": 2.0, "text": "客", "truncated": False}, "status": "only_guest"},
            {"lp": 3, "side": "guest", "host": None, "guest": {"from": "own_cat", "ts": "bad"}, "status": "x"}]
    real = env.servers._details

    def as_guest(request):
        resp = real(request)
        body = json.loads(resp.content)
        body["requester_role"] = "guest"
        return httpx.Response(resp.status_code, json=body)

    monkeypatch.setattr(env.servers, "_details", as_guest)
    env.servers.details_lines = rows
    body = (await _transcript(env)).json()
    assert body["role"] == "guest" and [line["text"] for line in body["lines"]] == ["客看到的", "客"]


async def test_cloud_transcript_past_the_page_cap_is_502_without_lines(env):
    # Full pages continue to limits with next_cursor still present.
    env.servers.details_lines = _details_rows(500 * (visit_settings.VISIT_DETAILS_MAX_PAGES + 1))
    resp = await _transcript(env)
    assert resp.status_code == 502 and resp.json()["code"] == "cloud_transcript_incomplete"
    assert "lines" not in resp.json()
    assert env.servers.count(f"/api/visit/details/{VISIT_ID}") == visit_settings.VISIT_DETAILS_MAX_PAGES


async def test_cloud_transcript_exactly_at_the_page_cap_is_complete(env):
    env.servers.details_lines = _details_rows(500 * visit_settings.VISIT_DETAILS_MAX_PAGES)
    body = (await _transcript(env)).json()
    assert body["source"] == "cloud" and len(body["lines"]) == 500 * visit_settings.VISIT_DETAILS_MAX_PAGES


@pytest.mark.parametrize("setup", ["page_fail", "offline", "not_participant"])
async def test_transcript_gone_everywhere_is_404(env, setup):
    env.servers.details_lines = _details_rows(1200)
    if setup == "page_fail":
        env.servers.details_fail_page = 1
    elif setup == "offline":
        env.account = None
    else:
        env.servers.details_mode = "403"
    resp = await _transcript(env)
    assert resp.status_code == 404 and resp.json()["code"] == "transcript_gone_local"


async def test_transcript_rejects_a_malformed_visit_id(env):
    resp = await _transcript(env, visit_id="..%2F..%2Fvisit_blocklist")
    assert resp.status_code == 400 and env.servers.requests == []


async def test_cloud_rows_with_a_broken_half_or_huge_timestamp_are_dropped_not_500(env, monkeypatch):
    from main_logic.visit import memory_bridge

    diags = []
    monkeypatch.setattr(memory_bridge, "diag", lambda event, **f: diags.append((event, f)))
    good = {"from": "own_cat", "ts": 1.0, "text": "好", "truncated": False}
    env.servers.details_lines = [
        {"lp": 1, "side": "host", "host": good, "guest": None, "status": "only_host"},
        {"lp": 2, "side": "host", "host": [], "guest": None, "status": "only_host"},
        {"lp": 3, "side": "host", "host": {**good, "ts": 10 ** 400}, "guest": None, "status": "only_host"},
        {"lp": 4, "side": "guest", "host": None, "guest": good, "status": "only_guest"},
    ]
    resp = await _transcript(env)
    assert resp.status_code == 200 and [line["lp"] for line in resp.json()["lines"]] == [1]
    assert ("cloud_transcript_rows_rejected", {"count": 2}) in diags


async def test_cloud_cursor_that_does_not_advance_is_a_failure(env, monkeypatch):
    full_page = _details_rows(500)

    def stuck(request):
        return httpx.Response(200, json={"visit_id": VISIT_ID, "lines": full_page, "requester_role": "host",
                                         "next_cursor": "same"})

    monkeypatch.setattr(env.servers, "_details", stuck)
    resp = await _transcript(env)
    assert resp.status_code == 404 and resp.json()["code"] == "transcript_gone_local"
    assert env.servers.count(f"/api/visit/details/{VISIT_ID}") == 2


async def test_account_switch_during_admission_is_refused(env, monkeypatch):
    seen = iter(["u1", "u2"])   # Once before reservation, once after registration.

    async def switching():
        return next(seen, "u2")

    monkeypatch.setattr(accounts, "local_account", switching)
    resp = await _rooms(env)
    # Clearing checked u1, but this visit now belongs to u2; invalidate.
    assert resp.status_code == 409 and resp.json()["reason"] == "busy"
    assert env.host.rt.finalize_reason == "busy"


async def test_a_preview_past_its_invite_deadline_is_not_reused(env):
    env.preview_expires = time.time() - 1
    await _preview(env)
    env.preview_mode = "410"
    resp = await _join(env)
    assert env.preview_calls == [INVITE, INVITE]
    assert resp.status_code == 409 and resp.json()["details"] == {"reason": "invite_expired"}
    assert _no_slot("Guest")


async def test_local_copies_of_another_account_are_not_served(env, monkeypatch):
    await _write_spool(env.host.config_dir)
    _write_sealed(env.host.config_dir)
    env.own_uid = OTHER_OWN
    env.servers.details_lines = _details_rows(3)
    body = (await _transcript(env)).json()
    # All three local copies belong to another community account; cloud only, with Servers participant checks.
    assert body["source"] == "cloud"
    env.account = None
    assert (await _transcript(env)).json()["code"] == "transcript_gone_local"


async def test_memory_transcript_after_forget_has_no_peer_identity(env, monkeypatch):
    from main_logic.visit.spool import new_state

    class Peer:
        uid, short_id = HOST_UID, HOST_UID[:6].upper()

    class Creds:
        transport, visit_uid, account = "trtc", OWN, "acct"

    class Recent:
        visit_id, peer, creds, started_at_wall, ended_at_mono = VISIT_ID, Peer(), Creds(), NOW, None

        def transcript_records(self):
            return []

        def anomaly_count(self):
            return 0

    monkeypatch.setattr(rtm, "recent_runtime", lambda visit_id: Recent())
    state = new_state(own_uid=OWN, own_char="Host", own_char_uid=HOST_CHAR_UID,
                      pair_id=derive_pair_id(OWN, HOST_UID), peer_uid=HOST_UID,
                      peer_char_id=derive_peer_char_id(HOST_UID, "f" * 32), memory_enabled=False)
    spool = VisitSpool(env.host.config_dir, VISIT_ID)
    await spool.write_state(state)
    assert (await _transcript(env)).json()["peer_uid"] == HOST_UID
    # Clear-this-person erased peer fields in state.json.
    await spool.write_state({**state, "peer_uid": None, "pair_id": None, "peer_char_id": None})
    body = (await _transcript(env)).json()
    assert body["source"] == "memory" and body["peer_uid"] is None and body["peer_short_id"] is None
    assert HOST_UID not in json.dumps(body)
    # state.json reclaimed after guaranteed activation writes; likewise withhold identity.
    spool.state_path.unlink()
    body = (await _transcript(env)).json()
    assert body["source"] == "memory" and body["peer_uid"] is None and len(body["lines"]) == 0


async def test_a_spool_that_lost_lines_gives_way_to_a_complete_source(env):
    spool = await _write_spool(env.host.config_dir)
    with open(spool.jsonl_path, "ab") as handle:
        handle.write(b'{"lp": 9, "side": "host", "ts"')      # Crash leaves a partial row.
    _write_sealed(env.host.config_dir)
    env.servers.details_lines = _cloud_rows_covering()
    # Pending uploads cannot restore it; merged data remains incomplete. Consult cloud, merge extra rows, but cannot prove the missing row returned.
    body = (await _transcript(env)).json()
    assert body["source"] == "spool" and len(body["lines"]) == 5 and body["dropped_lines"] == 1
    (env.host.config_dir / "visit_spool" / f"{VISIT_ID}.upload.json").unlink()
    env.servers.details_mode = "503"   # Cloud unavailable too: return incomplete data with truthful missing-row counts.
    body = (await _transcript(env)).json()
    assert body["source"] == "spool" and body["dropped_lines"] == 1 and len(body["lines"]) == 3


async def test_memory_copy_of_another_account_is_not_served(env, monkeypatch):
    class Creds:
        transport, visit_uid, account = "trtc", OTHER_OWN, "someone-else"

    class Recent:
        visit_id, peer, creds, started_at_wall, ended_at_mono = VISIT_ID, None, Creds(), NOW, None

        def transcript_records(self):
            return [{k: v for k, v in line.items() if k != "ln"} for line in LINES]

        def visit_line_payload_from_record(self, record):
            return {}

        def anomaly_count(self):
            return 0

    monkeypatch.setattr(rtm, "recent_runtime", lambda visit_id: Recent())
    env.servers.details_mode = "403"     # Cloud participant checks say visit does not belong to current account.
    resp = await _transcript(env)
    assert resp.status_code == 404 and resp.json()["code"] == "transcript_gone_local"


async def test_state_of_another_accounts_visit_only_says_busy(env):
    await _rooms(env)
    async with env.client() as c:
        mine = (await c.get("/api/visit/state?catgirl=Host", headers=GOOD)).json()
        env.account = "someone-else"     # Community account switched on shared computer.
        other = (await c.get("/api/visit/state?catgirl=Host", headers=GOOD)).json()
    assert mine["visit_id"] is not None
    assert other == {**http.IDLE_STATE, "active": True, "phase": "pending", **http.release_info()}


async def test_an_upload_stream_that_lost_records_gives_way_to_the_cloud(env):
    path = _write_stream(env.host.config_dir)
    with open(path, "ab") as handle:
        handle.write(b'{"kind": "line", "lp": 9')       # Crash leaves a partial row.
    env.servers.details_lines = _cloud_rows_covering()
    body = (await _transcript(env)).json()
    assert body["source"] == "upload" and len(body["lines"]) == 5 and body["dropped_lines"] == 1
    env.servers.details_mode = "503"
    body = (await _transcript(env)).json()
    assert body["source"] == "upload" and body["dropped_lines"] == 1 and len(body["lines"]) == 3


async def test_cloud_text_that_cannot_be_utf8_is_a_dropped_row_not_500(env, monkeypatch):
    good = {"from": "own_cat", "ts": 1.0, "text": "好", "truncated": False}
    env.servers.details_lines = [
        {"lp": 1, "side": "host", "host": good, "guest": None, "status": "only_host"},
        {"lp": 2, "side": "host", "host": {**good, "text": "a@@SURROGATE@@"}, "guest": None, "status": "only_host"},
    ]
    real = env.servers._details

    def with_lone_surrogate(request):
        # Servers JSON escapes a lone surrogate, parseable as strings but unencodable to UTF-8.
        resp = real(request)
        escaped = bytes((92,)) + b"ud800"
        return httpx.Response(resp.status_code, content=resp.content.replace(b"@@SURROGATE@@", escaped),
                              headers={"content-type": "application/json"})

    monkeypatch.setattr(env.servers, "_details", with_lone_surrogate)
    resp = await _transcript(env)
    assert resp.status_code == 200 and [line["lp"] for line in resp.json()["lines"]] == [1]


async def test_admission_compares_the_account_the_runtime_recorded(env, monkeypatch):
    async def runtime_saw(*_a):
        return "someone-else"     # start_visit sees another account when reading local identity, switched away and back during the request.

    monkeypatch.setattr(rtm, "_local_account", runtime_saw)
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "busy"
    assert env.host.rt.finalize_reason == "busy"


async def test_a_live_runtime_wins_over_a_spool_that_missed_a_line(env, monkeypatch):
    spool = VisitSpool(env.host.config_dir, VISIT_ID)
    await _write_spool(env.host.config_dir)

    class Creds:
        transport, visit_uid, account = "trtc", OWN, "acct"

    class Live:
        visit_id, peer, creds, started_at_wall, ended_at_mono = VISIT_ID, None, Creds(), NOW, None

        def transcript_records(self):
            extra = {"lp": 3, "side": "host", "ts": 1004.0, "from": "own_cat", "text": "spool 没写进去的那句",
                     "truncated": False}
            return [{k: v for k, v in line.items() if k != "ln"} for line in LINES] + [extra]

        def visit_line_payload_from_record(self, record):
            return {}

        def anomaly_count(self):
            return 0

    monkeypatch.setattr(rtm, "get_runtime_by_visit", lambda visit_id: Live())
    body = (await _transcript(env)).json()
    assert spool.jsonl_path.exists()
    assert body["source"] == "memory" and len(body["lines"]) == 4


async def test_a_legacy_upload_without_owner_is_attributed_from_its_state(env):
    from main_logic.visit.spool import new_state

    path = env.host.config_dir / "visit_spool" / f"{VISIT_ID}.upload.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**_upload_doc(), "own_visit_uid": None}), encoding="utf-8")
    env.servers.details_mode = "503"
    assert (await _transcript(env)).json()["code"] == "transcript_gone_local"
    await VisitSpool(env.host.config_dir, VISIT_ID).write_state(new_state(
        own_uid=OWN, own_char="Host", own_char_uid=HOST_CHAR_UID, pair_id=derive_pair_id(OWN, HOST_UID),
        peer_uid=HOST_UID, peer_char_id=derive_peer_char_id(HOST_UID, "f" * 32), memory_enabled=False))
    body = (await _transcript(env)).json()
    assert body["source"] == "upload" and len(body["lines"]) == 3


async def test_backlog_entry_that_cannot_be_statted_refuses(env, monkeypatch):
    from main_logic.visit import spool as spool_mod

    class Locked:
        name = f"{VISIT_ID}.upload.json"

        def stat(self):
            raise PermissionError("sharing violation")

    monkeypatch.setattr(spool_mod, "_list_names", lambda _d: [(VISIT_ID, ".upload.json", Locked())])
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["code"] == "VISIT_UPLOAD_BACKLOG" and _no_slot()


async def test_another_account_cannot_accept_or_recall_but_can_end(env):
    visit_id = (await _rooms(env)).json()["visit_id"]
    rt = env.host.rt
    env.account = "someone-else"         # Community account switched on shared computer.
    async with env.client() as c:
        accept = await c.post(f"/api/visit/rooms/{visit_id}/accept", headers=GOOD,
                              json={"catgirl": "Host", "accept": False})
        recall = await c.post("/api/visit/route/end", headers=GOOD,
                              json={"lanlan_name": "Host", "visit_id": visit_id, "reason": "recall"})
        assert accept.status_code == 404 and recall.status_code == 404
        assert rt.finalize_reason is None and rt.accepted is None
        # Hard ending remains allowed after account changes, letting users free characters.
        end = await c.post("/api/visit/route/end", headers=GOOD,
                           json={"lanlan_name": "Host", "visit_id": visit_id, "reason": "route_end"})
    assert end.status_code == 200 and rt.finalize_reason == "route_end"


async def test_cloud_rows_with_an_unknown_speaker_are_dropped(env):
    good = {"from": "own_cat", "ts": 1.0, "text": "好", "truncated": False}
    env.servers.details_lines = [
        {"lp": 1, "side": "host", "host": good, "guest": None, "status": "only_host"},
        {"lp": 2, "side": "host", "host": {**good, "from": "narrator"}, "guest": None, "status": "only_host"},
    ]
    body = (await _transcript(env)).json()
    assert [line["lp"] for line in body["lines"]] == [1]


async def test_another_account_cannot_answer_a_waiting_guest(env):
    calls = []

    class Awaiting:
        visit_id, creds, admitted_account = VISIT_ID, None, "acct"

        async def accept(self, accept):
            calls.append(accept)
            return 200, {"ok": True}

    rtm._runtimes["Host"] = Awaiting()
    env.account = "someone-else"
    try:
        async with env.client() as c:
            resp = await c.post(f"/api/visit/rooms/{VISIT_ID}/accept", headers=GOOD,
                                json={"catgirl": "Host", "accept": True})
    finally:
        del rtm._runtimes["Host"]
    assert resp.status_code == 404 and calls == []


async def test_a_spool_that_silently_missed_a_line_gives_way_to_the_pending_upload(env):
    spool = VisitSpool(env.host.config_dir, VISIT_ID)
    await spool.open({
        "v": 1, "visit_id": VISIT_ID, "role": "host", "own_uid": OWN, "own_char": "Host",
        "own_char_uid": HOST_CHAR_UID, "pair_id": derive_pair_id(OWN, HOST_UID), "peer_uid": HOST_UID,
        "peer_char_id": derive_peer_char_id(HOST_UID, "f" * 32), "peer_char_tag": "f" * 32,
        "started_at": NOW, "lang": "zh-CN",
    }, now=0.0)
    for line in LINES[:2]:          # Third row failed spool writes, logged only, but exists in upload streams.
        await spool.append(line)
    await spool.close()
    _write_sealed(env.host.config_dir)
    body = (await _transcript(env)).json()
    # Union both local copies: recover spool-missing text from upload streams.
    assert body["source"] == "spool" and len(body["lines"]) == 3 and "dropped_lines" not in body
    assert body["lines"][2]["text"] == "hi"


async def test_spool_and_upload_each_missing_a_different_line_are_merged(env):
    spool = VisitSpool(env.host.config_dir, VISIT_ID)
    await spool.open({
        "v": 1, "visit_id": VISIT_ID, "role": "host", "own_uid": OWN, "own_char": "Host",
        "own_char_uid": HOST_CHAR_UID, "pair_id": derive_pair_id(OWN, HOST_UID), "peer_uid": HOST_UID,
        "peer_char_id": derive_peer_char_id(HOST_UID, "f" * 32), "peer_char_tag": "f" * 32,
        "started_at": NOW, "lang": "zh-CN",
    }, now=0.0)
    for line in (LINES[0], LINES[2]):           # Spool lacks sentence two.
        await spool.append(line)
    await spool.close()
    doc = _upload_doc()
    doc["request"]["lines"] = doc["request"]["lines"][:2]      # Upload stream lacks sentence three.
    path = env.host.config_dir / "visit_spool" / f"{VISIT_ID}.upload.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    body = (await _transcript(env)).json()
    assert [line["text"] for line in body["lines"]] == ["你好", "喵", "hi"] and "dropped_lines" not in body


async def test_a_recovery_sealed_upload_keeps_its_drop_count(env):
    from main_logic.visit import recovery

    path = _write_stream(env.host.config_dir)
    with open(path, "ab") as handle:
        handle.write(b'{"kind": "line", "lp": 9')       # Crash leaves a partial row.
    # Startup backfill seals streams into .upload.json and deletes streams.
    doc = recovery._seal_stream_sync(env.host.config_dir / "visit_spool", VISIT_ID, None)
    assert doc["dropped_records"] == 1 and not path.exists()
    env.servers.details_lines = _cloud_rows_covering()
    body = (await _transcript(env)).json()           # Incomplete: consult cloud, merge extra rows, retain missing-row notices.
    assert body["source"] == "upload" and len(body["lines"]) == 5 and body["dropped_lines"] == 1
    env.servers.details_mode = "503"
    body = (await _transcript(env)).json()
    assert body["source"] == "upload" and body["dropped_lines"] == 1


async def test_a_cloud_copy_with_fewer_lines_does_not_replace_a_partial_one(env):
    spool = await _write_spool(env.host.config_dir)
    with open(spool.jsonl_path, "ab") as handle:
        handle.write(b'{"lp": 9, "side": "host", "ts"')      # Crash leaves a partial row.
    # Local transcript not uploaded; cloud has another row, not a superset of local data.
    env.servers.details_lines = _details_rows(1)
    body = (await _transcript(env)).json()
    # Never replace surviving local rows; merge cloud and preserve missing counts.
    assert body["source"] == "spool" and body["dropped_lines"] == 1 and len(body["lines"]) == 4
    assert [line["text"] for line in body["lines"]][:2] == ["line 0", "你好"]


async def test_cloud_rows_past_the_wire_bounds_are_dropped(env):
    good = {"from": "own_cat", "ts": 1.0, "text": "好", "truncated": False}
    env.servers.details_lines = [
        {"lp": 1, "side": "host", "host": good, "guest": None, "status": "only_host"},
        {"lp": visit_settings.VISIT_LP_MAX + 1, "side": "host", "host": good, "guest": None, "status": "x"},
        {"lp": 2, "side": "host", "host": {**good, "text": "长" * visit_settings.VISIT_TEXT_MAX_BYTES},
         "guest": None, "status": "only_host"},
    ]
    assert [line["lp"] for line in (await _transcript(env)).json()["lines"]] == [1]


async def test_a_preview_is_reused_only_by_the_account_that_fetched_it(env):
    await _preview(env)
    env.account = "someone-else"      # Changed shared-computer account must query Servers again using its own identity.
    env.preview_mode = "403"
    resp = await _join(env)
    assert env.preview_calls == [INVITE, INVITE]
    assert resp.status_code == 403 and resp.json()["code"] == "VISIT_BANNED" and _no_slot("Guest")


async def test_a_preview_fetched_across_an_account_switch_is_not_cached(env, monkeypatch):
    epochs = iter([7, 9])     # Logout/account changes during requests alter generation, even A->B->A.
    monkeypatch.setattr(rtm, "account_epoch", lambda: next(epochs, 9))
    await http._fetch_preview(INVITE, "acct")
    assert http._previews == {}
    # No intervening identity change: cache normally.
    monkeypatch.setattr(rtm, "account_epoch", lambda: 9)
    await http._fetch_preview(INVITE, "acct")
    assert list(http._previews) == [("acct", INVITE)]
    # Identity changes after caching prevent reuse.
    monkeypatch.setattr(rtm, "account_epoch", lambda: 10)
    assert http._recent_preview("acct", INVITE) is None


async def test_join_refuses_when_the_account_changes_after_the_preview(env, monkeypatch):
    seen = iter(["acct", "someone-else"])   # Preview and admission use different accounts.

    async def switching():
        return next(seen, "someone-else")

    monkeypatch.setattr(accounts, "local_account", switching)
    resp = await _join(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "busy"
    assert _no_slot("Guest") and env.guest.creds_calls == []


async def test_join_refuses_a_freshly_fetched_preview_that_already_expired(env):
    env.preview_expires = time.time() - 1
    resp = await _join(env)
    assert resp.status_code == 409 and resp.json()["details"] == {"reason": "invite_expired"}
    assert _no_slot("Guest") and env.guest.creds_calls == []


async def test_cloud_cursor_cycles_are_rejected_at_once(env, monkeypatch):
    calls = []
    full_page = _details_rows(500)

    def cycling(request):
        cursor = parse_qs(request.url.query.decode()).get("cursor", [""])[0]
        calls.append(cursor)
        nxt = {"": "p1", "p1": "p2", "p2": "p1"}[cursor]
        return httpx.Response(200, json={"visit_id": VISIT_ID, "lines": full_page, "requester_role": "host",
                                         "next_cursor": nxt})

    monkeypatch.setattr(env.servers, "_details", cycling)
    resp = await _transcript(env)
    assert resp.status_code == 404 and calls == ["", "p1", "p2"]


async def test_an_owned_runtime_is_served_while_the_account_map_is_unwritten(env, monkeypatch):
    env.own_uid = None        # Credentials acquired, account mapping not yet persisted, background retry active.

    class Creds:
        transport, visit_uid, account = "trtc", OWN, "acct"

    class Live:
        visit_id, peer, creds, started_at_wall, ended_at_mono = VISIT_ID, None, Creds(), NOW, None

        def transcript_records(self):
            return [{k: v for k, v in line.items() if k != "ln"} for line in LINES]

        def visit_line_payload_from_record(self, record):
            return {}

        def anomaly_count(self):
            return 0

    monkeypatch.setattr(rtm, "get_runtime_by_visit", lambda visit_id: Live())
    body = (await _transcript(env)).json()
    assert body["source"] == "memory" and len(body["lines"]) == 3


async def test_a_shorter_upload_does_not_replace_a_longer_partial_spool(env):
    spool = await _write_spool(env.host.config_dir)
    with open(spool.jsonl_path, "ab") as handle:
        handle.write(b'{"lp": 9, "side": "host", "ts"')       # Spool loses one complete/partial row.
    doc = _upload_doc()
    doc["request"]["lines"] = doc["request"]["lines"][:1]      # Upload stream silently lacks two rows.
    path = env.host.config_dir / "visit_spool" / f"{VISIT_ID}.upload.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    env.servers.details_mode = "503"
    body = (await _transcript(env)).json()
    assert body["source"] == "spool" and body["dropped_lines"] == 1 and len(body["lines"]) == 3


def _epochs(monkeypatch, *values):
    seq = iter(values)
    last = values[-1]
    monkeypatch.setattr(rtm, "account_epoch", lambda: next(seq, last))


async def test_join_refuses_a_preview_fetched_across_an_account_change(env, monkeypatch):
    _epochs(monkeypatch, 3, 4)            # Generation differs before/after preview, even A->B->A.
    resp = await _join(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "busy"
    assert _no_slot("Guest") and env.guest.creds_calls == []


async def test_join_refuses_an_account_change_between_preview_and_admission(env, monkeypatch):
    _epochs(monkeypatch, 3, 3, 4)         # Preview at generation three, admission now four.
    resp = await _join(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "busy" and _no_slot("Guest")


async def test_rooms_refuse_while_an_account_change_is_in_progress(env, monkeypatch):
    monkeypatch.setattr(rtm, "account_epoch", lambda: None)
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "busy" and _no_slot()


async def test_local_transcript_read_across_an_account_change_falls_back_to_the_cloud(env, monkeypatch):
    await _write_spool(env.host.config_dir)
    env.servers.details_lines = _details_rows(2)
    _epochs(monkeypatch, 5, 6)            # Logout/account change while reading local copies.
    body = (await _transcript(env)).json()
    assert body["source"] == "cloud"


async def test_dropped_spool_records_are_not_offset_by_merged_rows(env):
    spool = await _write_spool(env.host.config_dir)
    with open(spool.jsonl_path, "ab") as handle:
        handle.write(b'{"lp": 9, "side": "host", "ts"')      # One corrupt spool record with unknown row identity.
    doc = _upload_doc()
    doc["request"]["lines"] = doc["request"]["lines"] + [
        {"lp": 3, "side": "host", "from": "own_cat", "ts": 1005.0, "text": "spool 漏写的另一句", "truncated": False}]
    path = env.host.config_dir / "visit_spool" / f"{VISIT_ID}.upload.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    env.servers.details_mode = "503"
    body = (await _transcript(env)).json()
    # Adding one row does not prove the corrupt one recovered; still report incomplete.
    assert len(body["lines"]) == 4 and body["dropped_lines"] == 1


async def test_cloud_rows_missing_a_local_row_are_merged_not_swapped(env):
    spool = await _write_spool(env.host.config_dir)
    with open(spool.jsonl_path, "ab") as handle:
        handle.write(b'{"lp": 9, "side": "host", "ts"')
    rows = _cloud_rows_covering(extra=3)
    del rows[1]                       # Cloud happens to lack a locally present independently written row.
    env.servers.details_lines = rows
    body = (await _transcript(env)).json()
    assert body["source"] == "spool" and len(body["lines"]) == 6 and body["dropped_lines"] == 1


async def test_an_account_change_during_the_cloud_fetch_returns_nothing(env, monkeypatch):
    env.servers.details_lines = _cloud_rows_covering()
    _epochs(monkeypatch, 5, 5, 5, 6)      # Local reads retain identity, changed during cloud requests.
    resp = await _transcript(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "account_change" and "lines" not in resp.json()


async def test_a_cloud_copy_with_exactly_the_local_rows_keeps_the_drop_notice(env):
    spool = await _write_spool(env.host.config_dir)
    with open(spool.jsonl_path, "ab") as handle:
        handle.write(b'{"lp": 9, "side": "host", "ts"')      # Both copies lost the final row.
    env.servers.details_lines = _cloud_rows_covering(extra=0)
    body = (await _transcript(env)).json()
    assert body["source"] == "spool" and body["dropped_lines"] == 1 and len(body["lines"]) == 3


async def test_a_settled_spool_that_silently_missed_a_line_is_completed_from_the_cloud(env):
    spool = VisitSpool(env.host.config_dir, VISIT_ID)
    await spool.open({
        "v": 1, "visit_id": VISIT_ID, "role": "host", "own_uid": OWN, "own_char": "Host",
        "own_char_uid": HOST_CHAR_UID, "pair_id": derive_pair_id(OWN, HOST_UID), "peer_uid": HOST_UID,
        "peer_char_id": derive_peer_char_id(HOST_UID, "f" * 32), "peer_char_tag": "f" * 32,
        "started_at": NOW, "lang": "zh-CN",
    }, now=0.0)
    for line in LINES[:2]:          # Third sentence failed spool writes, logged only; upload settled and pending files deleted.
        await spool.append(line)
    await spool.close()
    env.servers.details_lines = _cloud_rows_covering(extra=0)
    body = (await _transcript(env)).json()
    assert [line["text"] for line in body["lines"]] == ["你好", "喵", "hi"]
    # Merge missing cloud rows while preserving local representation: peer identity/line_id match earlier exports of this visit.
    assert body["source"] == "spool" and set(body) == LOCAL_KEYS and body["peer_uid"] == HOST_UID
    assert all(set(line) == LOCAL_LINE_KEYS for line in body["lines"])
    assert [line["line_id"] for line in body["lines"]][:2] == ["h:1", "g:1"]
    env.servers.details_mode = "503"       # Cloud unavailable: spool only.
    body = (await _transcript(env)).json()
    assert body["source"] == "spool" and len(body["lines"]) == 2


async def test_preview_fetched_across_an_account_change_is_not_returned(env, monkeypatch):
    _epochs(monkeypatch, 3, 3, 4)          # Stable preview generation changes while reading blocklists.
    resp = await _preview(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "account_change"
    assert "host_display_name" not in resp.text
    _epochs(monkeypatch, 3, 4)             # Changes during preview already.
    assert (await _preview(env)).status_code == 409


async def test_state_read_across_an_account_change_only_says_busy(env, monkeypatch):
    await _rooms(env)
    _epochs(monkeypatch, 7, 8)       # Logout/account change while reading owners.
    async with env.client() as c:
        body = (await c.get("/api/visit/state?catgirl=Host", headers=GOOD)).json()
    assert body == {**http.IDLE_STATE, "active": True, "phase": "pending", **http.release_info()}


async def test_preview_that_expired_on_the_way_is_410(env):
    env.preview_expires = time.time() - 1
    resp = await _preview(env)
    assert resp.status_code == 410 and resp.json()["code"] == "invite_expired"
    assert "host_display_name" not in resp.text


async def test_join_refuses_an_invite_that_expires_while_reading_the_blocklist(env, monkeypatch):
    clock = {"now": NOW - 100.0}
    real_monotonic = time.monotonic

    class FakeTime:
        @staticmethod
        def time():
            return clock["now"]

        monotonic = staticmethod(real_monotonic)

    monkeypatch.setattr(http, "time", FakeTime)
    env.preview_expires = NOW - 50.0
    real = Blocklist.aload

    async def slow(config_dir):
        clock["now"] = NOW              # Invitation expires during blocklist reads.
        return await real(config_dir)

    monkeypatch.setattr(Blocklist, "aload", slow)
    resp = await _join(env)
    assert resp.status_code == 409 and resp.json()["details"] == {"reason": "invite_expired"}
    assert _no_slot("Guest") and env.guest.creds_calls == []


async def test_a_failed_character_lookup_refuses_before_the_slot(env, monkeypatch):
    async def broken(name):
        raise OSError("characters.json locked")

    monkeypatch.setattr(local_chars, "resolve_char_uid", broken)
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json()["reason"] == "busy"
    assert _no_slot() and env.host.rt is None


async def test_an_unknown_character_is_left_to_the_persona_gate(env, monkeypatch):
    async def none(name):
        return None

    monkeypatch.setattr(local_chars, "resolve_char_uid", none)
    env.gate = PersonaGate(ok=False, state="missing")
    resp = await _rooms(env)
    assert resp.status_code == 409 and resp.json() == {"ok": False, "code": "VISIT_PERSONA_UNREVIEWED", "state": "missing"}


@pytest.mark.parametrize("rows,next_cursor", [(499, "p1"), (501, None), (501, "p1")])
async def test_cloud_pages_off_the_size_contract_are_rejected_at_once(env, monkeypatch, rows, next_cursor):
    calls = []
    page = _details_rows(rows)

    def off_contract(request):
        calls.append(request)
        body = {"visit_id": VISIT_ID, "lines": page, "requester_role": "host"}
        if next_cursor:
            body["next_cursor"] = next_cursor
        return httpx.Response(200, json=body)

    monkeypatch.setattr(env.servers, "_details", off_contract)
    resp = await _transcript(env)
    assert resp.status_code == 404 and resp.json()["code"] == "transcript_gone_local" and len(calls) == 1
