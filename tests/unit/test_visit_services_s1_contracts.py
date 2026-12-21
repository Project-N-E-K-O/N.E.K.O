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

"""Contract and domain-service tests for ``services/visit/`` (Slice 1).

Guards:
1. AST layer purity of ``services/visit/`` (zero web/router/main_logic/app imports).
2. Line-count ratchets on sunk ``main_routers/visit_router/`` facades.
3. Shared-state identity and runtime ``typing.get_type_hints`` across facades and services.
4. Late-binding monkeypatch sentinels on every sunk facade.
5. Direct domain behavior of ``services/visit/*`` modules independent of FastAPI.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import logging
import time
import typing
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import httpx2 as httpx
import pytest

from main_routers.visit_router import credentials as vr_creds
from main_routers.visit_router import inbox_handoff as vr_handoff
from main_routers.visit_router import llm as vr_llm
from main_routers.visit_router import local_context as vr_local_context
from main_routers.visit_router import persona as vr_persona
from main_routers.visit_router import runtime_common as vr_runtime_common
from services.visit import credentials as svc_creds
from services.visit import host as svc_host
from services.visit import inbox_handoff as svc_handoff
from services.visit import llm as svc_llm
from services.visit import local_context as svc_local_context
from services.visit import persona as svc_persona
from services.visit import runtime_common as svc_runtime_common
from tests.fake_clock import patch_module_clock
from utils import llm_client

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES_VISIT_DIR = REPO_ROOT / "services" / "visit"
VISIT_ROUTER_DIR = REPO_ROOT / "main_routers" / "visit_router"

FORBIDDEN_SERVICE_ROOTS = frozenset({
    "fastapi",
    "starlette",
    "main_routers",
    "main_logic",
    "app",
    "plugin",
    "nekopower",
})


def _iter_imported_modules(tree: ast.AST) -> list[str]:
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                imported.append(node.module)
        elif isinstance(node, ast.Call):
            fn = node.func
            is_dyn = (
                (isinstance(fn, ast.Attribute) and fn.attr == "import_module")
                or (isinstance(fn, ast.Name) and fn.id in {"import_module", "__import__"})
            )
            if is_dyn and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    imported.append(arg0.value)
    return imported


# -- 1. AST layer purity, zero temperature, and facade line-count ratchets ---


def test_services_visit_modules_are_framework_and_layer_pure() -> None:
    """AST guard: ``services/visit/`` must stay free of web/router/upper-layer imports."""
    py_files = sorted(SERVICES_VISIT_DIR.rglob("*.py"))
    expected = {
        "__init__.py",
        "credentials.py",
        "host.py",
        "inbox_handoff.py",
        "llm.py",
        "local_context.py",
        "persona.py",
        "runtime_common.py",
        "sanitize.py",
        "line_speaker.py",
        "transcript_upload.py",
        "debrief.py",
    }
    assert {p.name for p in py_files} >= expected

    for py_file in py_files:
        tree = ast.parse(py_file.read_bytes(), filename=str(py_file))
        for mod_name in _iter_imported_modules(tree):
            root = mod_name.split(".", 1)[0]
            assert root not in FORBIDDEN_SERVICE_ROOTS, (
                f"{py_file.name} imports forbidden module {mod_name!r}"
            )
            assert not mod_name.startswith("services.knowledge"), (
                f"{py_file.name} must not import {mod_name!r}"
            )


def test_visit_router_sunk_facades_stay_thin_and_trailing_slash_free() -> None:
    """Ratchet line counts of sunk router facades and verify no trailing-slash routes."""
    line_limits = {
        "runtime_common.py": 100,
        "inbox_handoff.py": 65,
        "local_context.py": 85,
        "llm.py": 85,
        "credentials.py": 420,
        "persona.py": 270,
        "line_speaker.py": 90,
        "transcript_upload.py": 260,
        "debrief.py": 330,
        "runtime_rx.py": 100,
        "runtime_talk.py": 110,
        "session_pool.py": 170,
        "runtime.py": 1450,
    }
    for filename, max_lines in line_limits.items():
        path = VISIT_ROUTER_DIR / filename
        count = len(path.read_text(encoding="utf-8").splitlines())
        assert count <= max_lines, f"{filename} regrew to {count} lines (limit {max_lines})"

    persona_tree = ast.parse((VISIT_ROUTER_DIR / "persona.py").read_bytes())
    route_paths: list[str] = []
    for node in ast.walk(persona_tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr in {"get", "put", "post", "delete", "patch"}
                    and dec.args
                    and isinstance(dec.args[0], ast.Constant)
                    and isinstance(dec.args[0].value, str)
                ):
                    route_paths.append(dec.args[0].value)
    assert sorted(route_paths) == ["/persona", "/persona", "/persona/regenerate"]
    for route_path in route_paths:
        assert not route_path.endswith("/"), f"Trailing slash forbidden on {route_path!r}"


# -- 2. Facade identity, shared containers, and type-hint resolution ---------


def test_sunk_facades_preserve_shared_state_identity_and_type_hints() -> None:
    """Verify shared mutable containers, classes, and ``get_type_hints`` across all Slice 1 modules."""
    assert vr_handoff._by_speech is svc_handoff._by_speech
    assert vr_handoff.InboxHandoff is svc_handoff.InboxHandoff

    assert vr_creds._banned_until is svc_creds._banned_until
    assert vr_creds.VisitServersError is svc_creds.VisitServersError
    assert vr_creds.VisitCredentials is svc_creds.VisitCredentials
    assert vr_creds.InvitePreview is svc_creds.InvitePreview
    assert vr_creds.InviteCodeLogRedactor is svc_creds.InviteCodeLogRedactor
    assert vr_creds._ServersSession is svc_creds._ServersSession
    assert issubclass(vr_creds.VisitGrant, svc_creds.VisitGrant)

    assert vr_persona._hooks is svc_persona._hooks
    assert vr_persona._jobs is svc_persona._jobs
    assert vr_persona._errors is svc_persona._errors
    assert vr_persona._write_versions is svc_persona._write_versions
    assert vr_persona._PERSONA_LOCKS is svc_persona._PERSONA_LOCKS
    assert vr_persona.VisitPersonaStore is svc_persona.VisitPersonaStore
    assert vr_persona.PersonaGate is svc_persona.PersonaGate
    assert vr_persona.PersonaUnavailable is svc_persona.PersonaUnavailable

    assert vr_local_context.CharacterContext is svc_local_context.CharacterContext
    assert vr_llm.VisitLLMUnavailable is svc_llm.VisitLLMUnavailable
    assert vr_runtime_common.LEAVE_REASON_FOR is svc_runtime_common.LEAVE_REASON_FOR

    modules = (
        vr_runtime_common,
        vr_handoff,
        vr_local_context,
        vr_llm,
        vr_creds,
        vr_persona,
        svc_host,
        svc_runtime_common,
        svc_handoff,
        svc_local_context,
        svc_llm,
        svc_creds,
        svc_persona,
    )
    for mod in modules:
        for name, obj in vars(mod).items():
            if inspect.isfunction(obj) and getattr(obj, "__module__", "") == mod.__name__:
                hints = typing.get_type_hints(obj)
                assert isinstance(hints, dict), f"{mod.__name__}.{name} failed get_type_hints"


# -- 3. Late-binding monkeypatch sentinels on facades ------------------------


@pytest.mark.asyncio
async def test_llm_facade_late_binds_one_shot_and_aclose_timeout(monkeypatch) -> None:
    """Patching ``vr_llm.one_shot`` and ``vr_llm._ACLOSE_TIMEOUT_S`` reaches callers."""
    seen: list[tuple[str, int, float]] = []

    async def fake_one_shot(prompt: str, *, max_tokens: int, timeout: float, model_type: str = "memory") -> str:
        seen.append((prompt, max_tokens, timeout))
        return "sentinel-reply"

    monkeypatch.setattr(vr_llm, "one_shot", fake_one_shot)
    bound = vr_llm.one_shot_llm(max_tokens=128, timeout=9.5)
    assert await bound("hello") == "sentinel-reply"
    assert seen == [("hello", 128, 9.5)]

    # Verify ``_ACLOSE_TIMEOUT_S`` patch takes effect through ``vr_llm.one_shot``.
    monkeypatch.undo()
    close_started = asyncio.Event()

    class _SlowCloseClient:
        async def ainvoke(self, _messages):
            return SimpleNamespace(content="ok-reply")

        async def aclose(self):
            close_started.set()
            await asyncio.sleep(10)

    class _FakeCM:
        async def aget_model_api_config(self, _tier):
            return {"model": "test-m", "base_url": "https://example.invalid", "api_key": "k"}

    async def fake_create(*_args, **_kwargs):
        return _SlowCloseClient()

    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda: _FakeCM())
    monkeypatch.setattr(llm_client, "create_chat_llm_async", fake_create)
    monkeypatch.setattr(vr_llm, "_ACLOSE_TIMEOUT_S", 0.03)

    t0 = time.monotonic()
    reply = await vr_llm.one_shot("ping", max_tokens=32, timeout=5.0)
    elapsed = time.monotonic() - t0
    assert reply == "ok-reply"
    assert close_started.is_set()
    assert elapsed < 1.0


def test_local_context_facade_late_binds_language_getter(monkeypatch) -> None:
    """Patching ``vr_local_context.get_global_language_full`` reaches ``prompt_lang()``."""
    monkeypatch.setattr(vr_local_context, "get_global_language_full", lambda: "zh-TW")
    assert vr_local_context.prompt_lang() == "zh-TW"


@pytest.mark.asyncio
async def test_credentials_facade_late_binds_http_session_sleep_clock_and_pubkeys(monkeypatch) -> None:
    """Sentinel patches on ``vr_creds`` flow into ``services.visit.credentials``."""
    vr_creds._reset_for_tests()
    try:
        # 1. Clock patch reaches banned cache and VisitCredentials expiry helpers.
        now_mono = [100.0]
        now_wall = [2000.0]
        patch_module_clock(
            monkeypatch,
            vr_creds,
            monotonic=lambda: now_mono[0],
            time=lambda: now_wall[0],
        )
        vr_creds._note_banned("acct-sentinel")
        assert vr_creds.banned_recently("acct-sentinel") is True
        now_mono[0] += 10_000.0
        assert vr_creds.banned_recently("acct-sentinel") is False

        visit_id = "abcdefghijklmnopqrstuv"
        creds = vr_creds.VisitCredentials(
            role="host",
            visit_id=visit_id,
            char_tag="a" * 32,
            transport="trtc",
            tier="480p",
            expires_at=2500.0,
            vendor_expires_at=2100.0,
            vendor={"trtc": {}},
            identity_ticket="t",
            visit_uid="b" * 24,
            vid="h_" + "b" * 24,
        )
        assert creds.vendor_remaining_s() == pytest.approx(100.0)
        assert creds.ticket_expired() is False
        now_wall[0] = 2600.0
        assert creds.ticket_expired() is True

        # 2. HTTP client, session, and sleep patches reach cancel_visit_room.
        attempts = 0
        sleeps: list[float] = []

        async def fake_session():
            return vr_creds._ServersSession(
                base_url="https://sentinel.example",
                access_token="tok",
                client_id="cid",
                account="acct-sentinel",
            )

        def handler(_request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(503)
            return httpx.Response(200, json={"ok": True})

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(vr_creds, "_servers_session", fake_session)
        monkeypatch.setattr(vr_creds, "get_external_http_client", lambda: client)

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)
            now_wall[0] += delay

        monkeypatch.setattr(vr_creds, "_sleep", fake_sleep)
        ok = await vr_creds.cancel_visit_room(visit_id)
        assert ok is True
        assert attempts == 2
        assert sleeps == [1]

        # 3. Facade VisitGrant late-binds vr_creds.fetch_visit_credentials.
        renew_calls: list[str] = []

        async def fake_fetch(**kwargs):
            renew_calls.append(kwargs["visit_id"])
            return vr_creds.VisitCredentials(
                role=creds.role,
                visit_id=creds.visit_id,
                char_tag=creds.char_tag,
                transport=creds.transport,
                tier=creds.tier,
                expires_at=creds.expires_at,
                vendor_expires_at=now_wall[0] + 600.0,
                vendor={"trtc": {"renewed": True}},
                identity_ticket="t-new",
                visit_uid=creds.visit_uid,
                vid=creds.vid,
            )

        monkeypatch.setattr(vr_creds, "fetch_visit_credentials", fake_fetch)
        grant = vr_creds.VisitGrant(creds)
        updated = await grant.renew()
        assert renew_calls == [creds.visit_id]
        assert updated.vendor == {"trtc": {"renewed": True}}
        assert updated.identity_ticket == "t"

        # 4. Facade _refresh_pubkeys patch and _pubkeys_inflight slot synchronization.
        refreshed = []

        async def sentinel_refresh() -> None:
            refreshed.append("hit")

        monkeypatch.setattr(vr_creds, "_refresh_pubkeys", sentinel_refresh)
        task = vr_creds._kick_pubkeys_refresh()
        assert vr_creds._pubkeys_inflight is task
        await task
        assert refreshed == ["hit"]
        await client.aclose()
    finally:
        vr_creds._reset_for_tests()


@pytest.mark.asyncio
async def test_persona_facade_late_binds_budgets_privacy_check_and_regeneration(monkeypatch, tmp_path) -> None:
    """Sentinel patches on ``vr_persona`` take effect across generation, merge, and gate."""
    vr_persona._reset_for_tests()
    saved_hooks = vr_persona._hooks.__dict__.copy()
    try:
        # 1. _PRIVATE_SECTIONS_MAX patch takes effect in _merge_sections.
        monkeypatch.setattr(vr_persona, "_PRIVATE_SECTIONS_MAX", 1)
        sections, cut = vr_persona._merge_sections(["alpha", "beta"])
        assert sections == ["alpha"]
        assert cut is True

        # 2. PERSONA_CARD_MAX_TOKENS and persona_privacy_check patches reach generate_visit_persona.
        captured_prompts: list[str] = []
        privacy_sentinel_calls: list[str] = []

        async def fake_llm(prompt: str) -> str:
            captured_prompts.append(prompt)
            return "A cheerful cat who loves sunny windowsills."

        async def fake_scan(_prompt: str) -> str:
            return "[]"

        def sentinel_check(card, text, family_names, scanned):
            privacy_sentinel_calls.append(text)
            return []

        monkeypatch.setattr(vr_persona, "PERSONA_CARD_MAX_TOKENS", 10)
        monkeypatch.setattr(vr_persona, "persona_privacy_check", sentinel_check)

        long_card = "word " * 200
        res = await vr_persona.generate_visit_persona(
            long_card, "en", family_names=(), llm=fake_llm, scan_llm=fake_scan, now=123.0,
        )
        assert res.doc is not None
        assert res.doc["scan_complete"] is False  # truncated card marks scan incomplete
        assert privacy_sentinel_calls == ["A cheerful cat who loves sunny windowsills."]
        assert len(captured_prompts) == 1

        # 3. start_regeneration patch is honored by persona_gate on card change.
        uid = "1" * 32
        vr_persona.configure_persona(
            config_dir=lambda: tmp_path,
            load_context=lambda: asyncio.sleep(
                0, result=vr_local_context.CharacterContext(family_names=(), cards={"Mimi": "new card"}),
            ),
            resolve_char_uid=lambda _name: asyncio.sleep(0, result=uid),
            resolve_char_name=lambda _uid: asyncio.sleep(0, result="Mimi"),
            lang=lambda: "en",
        )
        old_hash = vr_persona.card_hash("old card")
        await vr_persona.store().save(
            uid,
            {
                "text": "Friendly cat.",
                "source_card_hash": old_hash,
                "generated_at": 100.0,
                "edited": False,
                "reviewed": True,
                "private_sections": [],
                "scan_card_hash": old_hash,
                "scan_complete": True,
            },
        )
        regen_triggered: list[tuple[str, str]] = []
        monkeypatch.setattr(
            vr_persona,
            "start_regeneration",
            lambda name, cid: regen_triggered.append((name, cid)),
        )
        gate = await vr_persona.persona_gate("Mimi")
        assert gate.ok is False and gate.state == "generating"
        assert regen_triggered == [("Mimi", uid)]
    finally:
        vr_persona._reset_for_tests()
        vr_persona._hooks.__dict__.update(saved_hooks)


# -- 4. Direct domain-service behavior tests (framework-free) ----------------


def test_host_registry_rejects_invalid_installers_and_reports_missing_slots(monkeypatch) -> None:
    """``services.visit.host`` validates installers and raises ``CapabilityNotInstalled`` when missing."""
    with pytest.raises(TypeError):
        svc_host.install_visit_sanitize(fold_text="not-callable")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        svc_host.install_visit_identity(
            peek_ticket_claims=lambda x: x,
            malformed_ticket_error=object,  # type: ignore[arg-type]
            ticket_ttl_s=lambda _r: 1,
            parse_pubkeys_response=lambda *_a, **_k: None,
            pubkey_set_from_runtime=lambda *_a, **_k: None,
        )

    monkeypatch.setattr(svc_host, "_fold_text", None)
    with pytest.raises(svc_host.CapabilityNotInstalled):
        svc_host.fold_text("abc")


def test_runtime_common_and_inbox_handoff_services() -> None:
    """Exercise ``services.visit.runtime_common`` and ``services.visit.inbox_handoff`` directly."""
    assert svc_runtime_common.leave_reason_for("wrap_up", side="guest", done_received=True) == "home"
    assert svc_runtime_common.leave_reason_for("wrap_up", side="host", done_received=True) == "wrapup"
    assert svc_runtime_common.leave_reason_for("peer_left", side="host") is None
    assert svc_runtime_common.finalize_reason_for_peer_leave("goodbye") == "goodbye"
    assert svc_runtime_common.finalize_reason_for_peer_leave("unknown_reason") == "peer_left"
    assert svc_runtime_common.addressee_code("guest", "cat") == "gc"
    assert svc_runtime_common.decode_addressee("hh") == ("host", "human")
    assert svc_runtime_common.decode_addressee("xx") == (None, None)
    assert svc_runtime_common.side_of_ln("g:42") == "guest"
    assert svc_runtime_common.other_side("host") == "guest"

    svc_handoff._reset_for_tests()
    try:
        now = [100.0]
        handoff = svc_handoff.InboxHandoff("v1", finalize_at=100.0, clock=lambda: now[0])
        handoff.attach_speech("ritual", "sp-ritual")
        handoff.mark_queued("ritual", 2000)
        handoff.skip("debrief")
        assert svc_handoff.pending_speech_ids() == 1
        assert handoff.due() is False
        assert svc_handoff.route_progress("sp-ritual", ended=True, final=True) is True
        assert handoff.due() is True
        handoff.close()
        assert svc_handoff.pending_speech_ids() == 0
    finally:
        svc_handoff._reset_for_tests()


@pytest.mark.asyncio
async def test_local_context_service_direct() -> None:
    """Exercise ``services.visit.local_context`` with an injected config manager."""
    names = svc_local_context.family_names_of({"档案名": "约翰·史密斯", "nickname": "Johnny, 史密斯"})
    assert names == ("约翰·史密斯", "约翰", "史密斯", "Johnny")

    class _FakeCM:
        async def aget_character_data(self):
            return (None, None, {"档案名": "Alice"}, None, None, {"Mimi": "Card text"})

    ctx = await svc_local_context.load_character_context(config_manager_getter=lambda: _FakeCM())
    assert ctx.family_names == ("Alice",)
    assert ctx.char_names == ("Mimi",)
    assert ctx.card("Mimi") == "Card text"

    full_protected = svc_local_context.protected_display_names("en", ctx.family_names, ctx.char_names)
    live_protected = svc_local_context.protected_live_display_names("en", ctx.family_names)
    assert "Mimi" in full_protected
    assert "Mimi" not in live_protected
    assert "Alice" in live_protected

    def broken_lang() -> str:
        raise RuntimeError("boom")

    assert svc_local_context.prompt_lang(global_language_getter=broken_lang) == "en"


def test_credentials_service_redactor_preview_and_isolated_pubkeys_state() -> None:
    """Exercise ``services.visit.credentials`` helpers directly without touching router state."""
    assert svc_creds.redact_invite_paths("GET /api/visit/invites/ABCDEF2345/preview") == (
        "GET /api/visit/invites/***/preview"
    )
    rec = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s "%s %s"',
        args=("127.0.0.1", "GET", "/api/visit/invites/ABCDEF2345/preview"),
        exc_info=None,
    )
    assert svc_creds.InviteCodeLogRedactor().filter(rec) is True
    assert rec.args == ("127.0.0.1", "GET", "/api/visit/invites/***/preview")

    preview = svc_creds._parse_preview(
        {
            "visit_id": "abcdefghijklmnopqrstuv",
            "host_visit_uid": "0123456789abcdef01234567",
            "host_short_code": "012345",
            "cross_region": False,
            "expires_at": 9999999999.0,
            "host_display_name": "Mimi",
        },
        protected_names=(),
        generic_label="Guest",
        sanitize_display_name_fn=lambda raw, *, protected_names: raw,
    )
    public = preview.to_public(locally_blocked=False)
    assert "host_visit_uid" not in public
    assert public["host_display_name"] == "Mimi"

    class _BrokenBlocklist:
        def is_blocked(self, _uid: str) -> bool:
            raise OSError("disk error")

    assert svc_creds.is_locally_blocked(preview, _BrokenBlocklist()) is True

    isolated_state = svc_creds.PubkeysState()
    assert svc_creds._pubkeys_cache_valid(100.0, state=isolated_state) is False
    isolated_state._pubkeys_fetched = SimpleNamespace(fetched_at=90.0, ttl_s=60.0)
    assert svc_creds._pubkeys_cache_valid(100.0, state=isolated_state) is True
    assert vr_creds._pubkeys_fetched is None


@pytest.mark.asyncio
async def test_persona_service_direct_privacy_store_and_workflow(monkeypatch, tmp_path) -> None:
    """Exercise ``services.visit.persona`` privacy engine, store, and workflow without FastAPI."""
    card = "Contact me at test@example.com or 138-0013-8000."
    tokens = svc_persona.extract_sensitive_tokens(card, ("Alice",), fold_text_fn=lambda s: s.casefold())
    assert "test@example.com" in tokens
    assert "Alice" in tokens

    hits = svc_persona.persona_privacy_check(
        card,
        "Reach out via test@example.com anytime.",
        ("Alice",),
        (),
        fold_text_fn=lambda s: s.casefold(),
        find_peer_ngram_fn=lambda _text, _sections, _n: None,
    )
    assert any(h.kind == "token" and h.value == "test@example.com" for h in hits)

    uid = "2" * 32
    monkeypatch.setattr(svc_host, "_path_lock", lambda _p: nullcontext())
    store = svc_persona.VisitPersonaStore(tmp_path)
    digest = svc_persona.card_hash("clean card")
    doc = {
        "text": "Playful cat.",
        "source_card_hash": digest,
        "generated_at": 100.0,
        "edited": False,
        "reviewed": False,
        "private_sections": [],
        "scan_card_hash": digest,
        "scan_complete": True,
    }
    await store.save(uid, doc)
    loaded = await store.load(uid)
    assert loaded == doc

    saved_hooks = svc_persona._hooks.__dict__.copy()
    svc_persona._reset_for_tests()
    try:
        svc_persona.configure_persona(
            config_dir=lambda: tmp_path,
            load_context=lambda: asyncio.sleep(
                0, result=svc_local_context.CharacterContext(family_names=(), cards={"Mimi": "clean card"}),
            ),
            resolve_char_uid=lambda _name: asyncio.sleep(0, result=uid),
            resolve_char_name=lambda _uid: asyncio.sleep(0, result="Mimi"),
            lang=lambda: "en",
        )
        view_res = await svc_persona.get_persona_view("Mimi")
        assert view_res.status == 200
        assert view_res.body["state"] == "unreviewed"

        confirm_res = await svc_persona.confirm_or_edit_persona(
            "Mimi",
            {"reviewed": True, "persona_version": view_res.body["persona_version"]},
        )
        assert confirm_res.status == 200
        assert confirm_res.body["state"] == "ready"
        assert confirm_res.body["reviewed"] is True
    finally:
        svc_persona._reset_for_tests()
        svc_persona._hooks.__dict__.update(saved_hooks)
