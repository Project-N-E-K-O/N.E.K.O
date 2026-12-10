"""Static profile sync uses synthetic identities/configs and in-memory HTTP only."""

import asyncio
import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from tests.chat_sync_writer_fixture import isolated_chat_sync_writer  # noqa: F401

from services.chat_sync.profile_protocol import decode_character_profile, encode_character_profile
from services.chat_sync.profile_sync import DesktopProfileAdapter, ProfileStore, export_profile
from services.chat_sync.ledger import ChatDomain
from tests.unit.test_chat_sync_runtime import DOMAIN, OWNER, OTHER_OWNER, UID, SyntheticService, setup_runtime


PROFILE = {"schemaVersion": 1, "name": "Synthetic", "nickname": "昵称🙂", "systemPrompt": " raw\nsetting ",
           "fields": [{"key": "年龄", "value": "15"}, {"key": "设定", "value": " literal\n字段 "}], "persona": None}


def head(profile=PROFILE, revision=1):
    """Hash the independently canonical profile that a disposable service publishes."""
    return {"ownerId": OWNER, "characterSyncId": UID, "revision": revision, "profile": copy.deepcopy(profile),
            "profileHash": hashlib.sha256(encode_character_profile(profile)).hexdigest() if profile else None}


class Config:
    """Model only raw saved settings; no singleton or real filesystem is accessed."""

    def __init__(self):
        self.data = {"当前猫娘": "Other", "猫娘": {
            "Synthetic": {"年龄": 15, "昵称": "昵称🙂", "设定": " literal\n字段 ", "档案名": "kept legacy name",
                          "_reserved": {"character_uid": UID, "character_id": "character_" + "e" * 32,
                                        "voice_id": "local-voice", "system_prompt": " raw\nsetting ",
                                        "avatar": {"model_type": "vrm", "vrm": {"model_path": "local/model.vrm"}}}},
            "Other": {"昵称": "unchanged", "_reserved": {"character_uid": "b" * 32}}}}
        self.saves = []

    async def aload_characters(self):
        return copy.deepcopy(self.data)

    def save_characters(self, data):
        self.data = copy.deepcopy(data)
        self.saves.append(copy.deepcopy(data))


@pytest.fixture
def config(monkeypatch):
    """Isolate existing runtime refresh and busy-state readers from user processes."""
    from main_routers import shared_state
    config = Config()
    config.init = AsyncMock()
    monkeypatch.setattr(shared_state, "get_init_one_catgirl", lambda: config.init)
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: {})
    return config


class ProfileService(SyntheticService):
    """Exercise real request headers/bytes while keeping both account and data fake."""

    def __init__(self):
        super().__init__()
        self.head = head(None, 0)
        self.profile_requests = []
        self.fail_once = False
        self.reject_detail = None
        self.versioned = False

    async def request(self, request):
        if self.versioned and request.url.path.endswith("/identity"):
            result = await super().request(request)
            result.headers["X-Neko-Profile-Format"] = "2"
            return result
        if request.url.path.endswith("/profile"):
            self.requests.append(request)
            self.profile_requests.append(request)
            if self.on_request:
                await self.on_request(request)
            if request.method == "PUT":
                if self.reject_detail:
                    return httpx.Response(409, json={"detail": self.reject_detail})
                body = json.loads(request.content)
                self.head = head(body["profile"], body["baseRevision"] + 1)
                if self.fail_once:
                    self.fail_once = False
                    raise httpx.ReadError("synthetic response loss")
                return httpx.Response(200, json={key: self.head[key] for key in ("ownerId", "characterSyncId", "revision", "profileHash")}
                                      | {"operationId": body["operationId"]})
            if request.url.params.get("metadataOnly") == "true":
                return httpx.Response(200, json={key: self.head[key] for key in ("ownerId", "characterSyncId", "revision", "profileHash")})
            return httpx.Response(200, json=self.head)
        if request.url.path.endswith("/characters"):
            self.requests.append(request)
            return httpx.Response(200, json={"characters": [{"characterSyncId": UID, "displayName": "Synthetic"}]})
        return await super().request(request)


async def bound(tmp_path, config):
    """Use production binding/scheduler admission with an injected raw-config adapter."""
    runtime, service, session = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    await runtime.configure("https://sync.test")
    await runtime.enable(UID, "Synthetic")
    return runtime, service, session


def recent_card_runtime(tmp_path, config, monkeypatch, *chats):
    """Add the production recent-memory adapter, as the desktop factory always does.

    Card consent reads recent memory by the saved display name, so the role's
    recent.json lives under "Synthetic". Each chat is a (type, content) pair.
    """
    from memory.recent_sync import RecentMemoryAdapter
    from tests.unit.test_recent_memory_sync import row

    monkeypatch.setattr("memory.recent_sync.assert_cloudsave_writable", lambda *args, **kwargs: None)
    recent = tmp_path / "memory" / "Synthetic" / "recent.json"
    recent.parent.mkdir(parents=True)
    recent.write_text(json.dumps([row(kind, text) for kind, text in chats]))
    adapter = RecentMemoryAdapter(SimpleNamespace(memory_dir=tmp_path / "memory", project_memory_dir=tmp_path / "memory"))
    runtime, service, session = setup_runtime(tmp_path, ProfileService(), recent_memory_adapter=adapter)
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    return runtime, service, session, adapter


def recent_ids(adapter):
    """Sorted identities of the card role's current recent-memory projection."""
    return sorted(entry["id"] for entry in adapter.read("Synthetic")["entries"])


class EnteredLock:
    """Wrap the profile lock so a test knows a caller is already waiting for it."""

    def __init__(self, lock):
        self.lock, self.entered = lock, asyncio.Event()

    async def __aenter__(self):
        self.entered.set()
        await self.lock.acquire()

    async def __aexit__(self, *_exc):
        self.lock.release()


@pytest.mark.asyncio
async def test_unchanged_profile_poll_does_not_download_definition(tmp_path, config):
    """Metadata polling retains the verified cached candidate without fetching its body again."""
    runtime, service, _ = await bound(tmp_path, config)
    try:
        service.head = head()
        await runtime.profiles.step(UID, manual=True)
        service.profile_requests.clear()
        await runtime.profiles.step(UID, manual=True)
        assert len(service.profile_requests) == 1
        assert service.profile_requests[0].url.params.get("metadataOnly") == "true"
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_version_only_poll_supersedes_queued_profiles_after_final_definition_converges(tmp_path, config):
    """An ACK matching the latest saved definition must not replay obsolete intermediate profiles."""
    runtime, service, _ = await bound(tmp_path, config)
    try:
        for prompt in ("B", "A", "B", "A"):
            config.data["猫娘"]["Synthetic"]["_reserved"]["system_prompt"] = prompt
            candidate = await runtime.profiles.local(UID)
            await runtime.profiles.approve(UID, candidate["local_hash"], candidate["head_revision"])

        state = await runtime.profiles.step(UID, manual=True)
        assert state["dirty"] and state["pending"] == 3
        state = await runtime.profiles.step(UID, manual=True)
        assert not state["dirty"] and state["pending"] == 0

        # The third poll is metadata-only; the cloud must keep the final saved A.
        await runtime.profiles.step(UID, manual=True)
        published = [json.loads(request.content)["profile"]["systemPrompt"]
                     for request in service.profile_requests if request.method == "PUT"]
        assert published == ["B", "A"]
        assert service.head["profile"]["systemPrompt"] == "A"
        assert all(request.url.params.get("metadataOnly") == "true"
                   for request in service.profile_requests if request.method == "GET")
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_version_only_poll_reconciles_config_saved_before_baseline_commit(tmp_path, config):
    """A crash after applying config does not turn the same cloud definition into a new upload."""
    runtime, service, _ = await bound(tmp_path, config)
    try:
        service.head = head()
        await runtime.profiles.step(UID, manual=True)
        domain = ChatDomain(OWNER, UID).key()
        service.head = head({**copy.deepcopy(PROFILE), 'systemPrompt': 'saved before crash'}, 2)
        runtime.profiles.store.remote(domain, service.head)
        config.data['猫娘']['Synthetic']['_reserved']['system_prompt'] = 'saved before crash'
        service.profile_requests.clear()
        state = await runtime.profiles.step(UID, manual=True)
        assert not state['dirty'] and state['base_revision'] == 2 and state['pending'] == 0
        assert len(service.profile_requests) == 1 and service.profile_requests[0].url.query
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_combined_card_consent_survives_failure_before_profile_approval(tmp_path, config, monkeypatch):
    """An already saved card's consent must not depend on a later profile transaction succeeding."""
    runtime, _, _, adapter = recent_card_runtime(tmp_path, config, monkeypatch, ('human', 'approved old'))
    try:
        await runtime.configure('https://sync.test')
        await runtime.enable(UID, 'Synthetic')
        existing = recent_ids(adapter)
        # An earlier new-only choice kept this role's older chats out of sync.
        runtime.recent_memory.exclude(DOMAIN.key(), existing)
        approve = runtime.profiles.store.approve
        def fail(*_args, **_kwargs):
            raise RuntimeError('synthetic stage interruption')
        monkeypatch.setattr(runtime.profiles.store, 'approve', fail)
        with pytest.raises(RuntimeError, match='synthetic stage interruption'):
            await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        request = runtime.state.new_role(UID)
        # The saved history consent survives the failed profile step and covers the hidden chats.
        assert request and existing and request['recentExcludedIds'] == []
        monkeypatch.setattr(runtime.profiles.store, 'approve', approve)
        await runtime._run_new_role_sync(UID, request, await runtime.session_presence_provider())
        assert runtime.state.new_role(UID) is None and runtime.state.new_role_errors() == {}
        assert runtime.recent_memory.state(DOMAIN.key())['excluded'] == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_new_only_intent_stays_narrow_until_explicit_resave(tmp_path, config, monkeypatch):
    """A new-only card keeps earlier chats out until the bound card is saved again with history."""
    runtime, _, _, adapter = recent_card_runtime(tmp_path, config, monkeypatch,
                                                 ('system', 'old memo'), ('human', 'legacy old'))
    try:
        await runtime.save_character_sync_choice(UID, 'Synthetic', True, include_history=False)
        existing = recent_ids(adapter)
        assert len(existing) == 2 and sorted(runtime.state.new_role(UID)['recentExcludedIds']) == existing
        presence = await runtime.session_presence_provider()
        await runtime._run_new_role_sync(UID, runtime.state.new_role(UID), presence)
        assert runtime.state.binding(UID)['enabled'] and runtime.state.new_role(UID) is None
        assert runtime.recent_memory.state(DOMAIN.key())['excluded'] == existing
        # Saving the bound card again as new-only queues nothing that could widen the cutoff.
        await runtime.save_character_sync_choice(UID, 'Synthetic', True, include_history=False)
        assert runtime.state.new_role(UID) is None
        assert runtime.recent_memory.state(DOMAIN.key())['excluded'] == existing
        # An explicit include on the bound, enabled card is what approves the earlier chats.
        await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        assert runtime.state.new_role(UID)['recentExcludedIds'] == []
        await runtime._run_new_role_sync(UID, runtime.state.new_role(UID), presence)
        assert runtime.state.new_role(UID) is None and runtime.state.new_role_errors() == {}
        assert runtime.recent_memory.state(DOMAIN.key())['excluded'] == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_repeated_offline_card_save_retains_the_original_approved_chat_cutoff(tmp_path, config, monkeypatch):
    """Saving a new-only card again before login keeps the cutoff of its first save."""
    from tests.unit.test_recent_memory_sync import row
    runtime, service, session, adapter = recent_card_runtime(tmp_path, config, monkeypatch,
                                                             ('system', 'old memo'), ('human', 'old chat'))
    session['logged_in'] = False
    try:
        await runtime.save_character_sync_choice(UID, 'Synthetic', True, include_history=False)
        existing = recent_ids(adapter)
        assert len(existing) == 2 and sorted(runtime.state.new_role(UID)['recentExcludedIds']) == existing
        path = adapter.path('Synthetic')
        path.write_text(json.dumps(json.loads(path.read_text()) + [row('human', 'approved offline chat')]))
        assert len(recent_ids(adapter)) == 3
        await runtime.save_character_sync_choice(UID, 'Synthetic', True, include_history=False)
        assert sorted(runtime.state.new_role(UID)['recentExcludedIds']) == existing
        assert service.requests == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['owner', 'rollback', 'hash'])
async def test_invalid_profile_metadata_never_replaces_a_cached_definition(tmp_path, config, change):
    """A small response obeys the same identity and monotonicity rules as a full profile."""
    runtime, service, _ = await bound(tmp_path, config)
    try:
        service.head = head()
        await runtime.profiles.step(UID, manual=True)
        before = runtime.profiles.store.status(ChatDomain(OWNER, UID).key())
        service.head = head(None, 0) if change == 'rollback' else {**head(), **({'ownerId': OTHER_OWNER} if change == 'owner' else {'profileHash': '0' * 64})}
        with pytest.raises(ValueError, match='invalid_character_profile_response'):
            await runtime.profiles.step(UID, manual=True)
        assert runtime.profiles.store.status(before['domain'])['head'] == before['head']
    finally:
        await runtime.close()


@pytest.mark.parametrize("case", json.loads((Path(__file__).parents[1] / "fixtures/character_profile_v1.json").read_text(encoding="utf-8"))["valid"])
def test_shared_codec_fixture_matches_exact_wire(case):
    raw = encode_character_profile(case["profile"])
    assert raw.decode() == case["canonical"]
    assert hashlib.sha256(raw).hexdigest() == case["sha256"]
    assert decode_character_profile(raw) == case["profile"]


def test_export_uses_only_raw_portable_fields_and_finite_scalar_spelling(config):
    raw = config.data["猫娘"]["Synthetic"]
    raw["_reserved"]["field_order"] = ["设定", "年龄", "昵称"]
    raw["_reserved"]["persona_override"] = {"preset_id": "portable", "prompt_guidance": " saved\nstyle ",
                                                    "profile": {"性格": " Exact ", "昵称": "style nickname"}, "source": "local"}
    profile = export_profile("Synthetic", raw)
    assert profile["fields"] == [{"key": "设定", "value": " literal\n字段 "}, {"key": "年龄", "value": "15"}]
    assert profile["systemPrompt"] == " raw\nsetting "
    assert profile["persona"] == {"presetId": "portable", "promptGuidance": " saved\nstyle ",
                                 "fields": [{"key": "性格", "value": " Exact "}, {"key": "昵称", "value": "style nickname"}]}
    assert b"local/model" not in encode_character_profile(profile)
    assert b"local-voice" not in encode_character_profile(profile)


@pytest.mark.parametrize("value", [["array"], {"structured": True}, float("nan"), float("inf"), None])
def test_unsupported_raw_fields_are_rejected_without_silent_loss(config, value):
    config.data["猫娘"]["Synthetic"]["设定"] = value
    with pytest.raises(ValueError, match="character_profile_unsupported_value"):
        export_profile("Synthetic", config.data["猫娘"]["Synthetic"])


@pytest.mark.asyncio
async def test_passive_apply_preserves_other_roles_local_assets_identity_and_scalar_type(config, tmp_path):
    adapter = DesktopProfileAdapter(config)
    original = copy.deepcopy(config.data)
    store = ProfileStore(tmp_path / "profiles.db")
    domain = ChatDomain(OWNER, UID).key()
    store.observe(domain, await adapter.read(UID))
    store.remote(domain, head())
    cloud = copy.deepcopy(PROFILE)
    cloud["systemPrompt"] = "new raw setting"
    cloud["persona"] = {"presetId": "portable", "promptGuidance": "actual cloud style", "fields": [{"key": "性格", "value": "portable personality"}]}
    store.remote(domain, head(cloud, 2))

    async def commit(operation, *args, **kwargs):
        return operation(*args, **kwargs)

    assert await adapter.apply(UID, store.status(domain), commit)
    raw = config.data["猫娘"]["Synthetic"]
    assert raw["年龄"] == 15 and type(raw["年龄"]) is int
    assert raw["档案名"] == original["猫娘"]["Synthetic"]["档案名"]
    assert raw["_reserved"]["avatar"] == original["猫娘"]["Synthetic"]["_reserved"]["avatar"]
    assert raw["_reserved"]["character_id"] == original["猫娘"]["Synthetic"]["_reserved"]["character_id"]
    assert raw["_reserved"]["voice_id"] == "local-voice"
    assert config.data["猫娘"]["Other"] == original["猫娘"]["Other"]
    assert config.data["当前猫娘"] == "Other"
    config.init.assert_awaited_once_with("Synthetic", is_new=False)


@pytest.mark.asyncio
async def test_busy_uses_real_response_state_not_sticky_user_owner(config, monkeypatch):
    from main_logic.session_state import SessionEvent, SessionStateMachine, TurnOwner
    from main_routers import shared_state
    state = SessionStateMachine("Synthetic")
    await state.fire(SessionEvent.USER_INPUT, sid="synthetic-turn")
    assert state.owner is TurnOwner.USER
    manager = SimpleNamespace(state=state, is_starting=False, session=SimpleNamespace(_is_responding=False))
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: {"Synthetic": manager})
    adapter = DesktopProfileAdapter(config)
    assert not adapter.busy("Synthetic")
    manager.session._is_responding = True
    assert adapter.busy("Synthetic")
    manager.session._is_responding = False
    manager.session._completion_pending_generation = 2
    assert adapter.busy("Synthetic")
    manager.session._completion_pending_generation = None
    manager._is_voice_playing = lambda: True
    assert adapter.busy("Synthetic")
    manager._is_voice_playing = lambda: False
    assert not adapter.busy("Synthetic")


@pytest.mark.asyncio
async def test_approved_profile_survives_response_loss_without_mixing_new_edit(tmp_path, config):
    runtime, service, _ = await bound(tmp_path, config)
    try:
        local = await runtime.profiles.local(UID)
        await runtime.profiles.approve(UID, local["local_hash"], 0)
        service.fail_once = True
        with pytest.raises(ValueError, match="^chat_sync_network_unavailable$"):
            await runtime.profiles.step(UID, manual=True)
        first = service.profile_requests[0].content
        config.data["猫娘"]["Synthetic"]["设定"] = "later declined edit"
        runtime.test_clock[0] += 600_000
        await runtime.profiles.step(UID, manual=True)
        puts = [request for request in service.profile_requests if request.method == "PUT"]
        assert len(puts) == 2 and puts[0].content == puts[1].content == first
        state = await runtime.profiles.local(UID)
        assert state["dirty"] and state["pending"] == 0
        assert state["local"]["fields"][1]["value"] == "later declined edit"
    finally:
        await runtime.close()


@pytest.mark.parametrize("detail,expected_conflict", [("profile_revision_conflict", True), ("prototype_idempotency_conflict", False)])
@pytest.mark.asyncio
@pytest.mark.parametrize("classic_retry", [False, True])
async def test_only_exact_profile_cas_error_opens_conflict(tmp_path, config, detail, expected_conflict, classic_retry):
    runtime, service, _ = await bound(tmp_path, config)
    try:
        local = await runtime.profiles.local(UID)
        if classic_retry:
            runtime.profiles.store.record_view(local["domain"], 1)
        await runtime.profiles.approve(UID, local["local_hash"], 0)
        service.versioned = classic_retry
        cloud = {**copy.deepcopy(PROFILE), "systemPrompt": "third cloud setting"}
        service.head, service.reject_detail = head(cloud), detail
        if expected_conflict:
            state = await runtime.profiles.step(UID, manual=True)
            assert state["conflict"] and state["head"] == cloud
        else:
            with pytest.raises(ValueError, match="chat_sync_service_rejected"):
                await runtime.profiles.step(UID, manual=True)
            assert runtime.profiles.store.next_operation(local["domain"]) is not None
        if classic_retry:
            assert any(r.method == "PUT" and r.url.params.get("profileView") == "1" for r in service.profile_requests)
    finally:
        await runtime.close()


@pytest.mark.parametrize("change", ["pause_resume", "logout", "owner"])
@pytest.mark.asyncio
async def test_late_profile_head_cannot_apply_after_consent_or_session_changes(tmp_path, config, change):
    runtime, service, session = await bound(tmp_path, config)
    try:
        initial = await runtime.profiles.local(UID)
        runtime.profiles.store.remote(initial["domain"], head())
        service.head = head({**copy.deepcopy(PROFILE), "systemPrompt": "late cloud edit"}, 2)
        entered, release = asyncio.Event(), asyncio.Event()

        async def block(request):
            if request.method == "GET" and request.url.path.endswith("/profile") and not request.url.query:
                entered.set()
                await release.wait()

        service.on_request = block
        task = asyncio.create_task(runtime.profiles.step(UID, manual=True))
        await asyncio.wait_for(entered.wait(), 2)
        if change == "pause_resume":
            await runtime.pause(UID)
            await runtime.enable(UID, "Synthetic")
        elif change == "logout":
            session["logged_in"] = False
        else:
            session["snapshot"]["access_token"] = "synthetic-other-account"
            service.owner = OTHER_OWNER
        release.set()
        with pytest.raises(ValueError):
            await task
        assert config.saves == []
        assert runtime.profiles.store.status(initial["domain"])["head_revision"] == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_automatic_profile_poll_applies_only_clean_idle_role_on_normal_cadence(tmp_path, config, monkeypatch):
    runtime, service, _ = await bound(tmp_path, config)
    try:
        local = await runtime.profiles.local(UID)
        runtime.profiles.store.remote(local["domain"], head())
        service.head = head({**copy.deepcopy(PROFILE), "systemPrompt": "passive remote edit"}, 2)
        monkeypatch.setattr(runtime.profiles.adapter, "busy", lambda _: True)
        await runtime.profiles.step(UID)
        assert not config.saves
        monkeypatch.setattr(runtime.profiles.adapter, "busy", lambda _: False)
        before = len(service.requests)
        await runtime.profiles.step(UID)
        assert len(service.requests) == before
        runtime.test_clock[0] += 120_000
        await runtime.profiles.step(UID)
        assert config.data["猫娘"]["Synthetic"]["_reserved"]["system_prompt"] == "passive remote edit"
        assert not runtime.profiles.store.status(local["domain"])["dirty"]
        assert len(config.saves) == 1
        await runtime.pause(UID)
        before = len(service.requests)
        with pytest.raises(ValueError, match="chat_sync_not_enabled"):
            await runtime.profiles.step(UID)
        assert len(service.requests) == before
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_remote_rename_waits_for_explicit_confirmation_and_passes_real_commit_guard(tmp_path, config, monkeypatch):
    runtime, service, session = await bound(tmp_path, config)
    try:
        local = await runtime.profiles.local(UID)
        runtime.profiles.store.remote(local["domain"], head())
        cloud = {**copy.deepcopy(PROFILE), "name": "Renamed", "systemPrompt": "rename setting"}
        service.head = head(cloud, 2)
        state = await runtime.profiles.step(UID, manual=True)
        assert state["renameRequired"] and not config.saves
        entered, release = asyncio.Event(), asyncio.Event()

        async def rename(old, new, *, sync_commit):
            entered.set()
            await release.wait()
            def persist():
                updated = copy.deepcopy(config.data)
                updated["猫娘"][new] = updated["猫娘"].pop(old)
                config.save_characters(updated)
            await sync_commit(persist)
            return {"success": True}

        monkeypatch.setattr("main_routers.characters_router.crud._rename_catgirl_serialized", rename)
        task = asyncio.create_task(runtime.profiles.step(UID, manual=True, choose_remote=True,
                                   local_hash=state["local_hash"], revision=2, confirm_rename=True))
        await asyncio.wait_for(entered.wait(), 2)
        session["logged_in"] = False
        release.set()
        with pytest.raises(ValueError, match="chat_sync_session_changed"):
            await task
        assert "Synthetic" in config.data["猫娘"] and "Renamed" not in config.data["猫娘"]
        assert not config.saves
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_cloud_import_is_explicit_uid_stable_local_default_and_repeat_is_non_enabling(tmp_path, config, monkeypatch):
    config.data["猫娘"].pop("Synthetic")
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    monkeypatch.setattr("utils.api_config_loader.get_new_character_default_voice_id", lambda: "local-default-voice")
    try:
        await runtime.configure("https://sync.test")
        service.head = head()
        assert (await runtime.profiles.cloud_roles())["characters"][0]["characterSyncId"] == UID
        assert (await runtime.profiles.preview(UID))["profile"] == PROFILE
        assert not runtime.state.bindings() and not config.saves
        result = await runtime.profiles.import_role(UID, 1, service.head["profileHash"])
        assert result["enabled"] and not result["existing"]
        raw = config.data["猫娘"]["Synthetic"]
        assert raw["_reserved"]["character_uid"] == UID
        assert raw["_reserved"]["character_id"].startswith("character_")
        assert raw["_reserved"]["voice_id"] == "local-default-voice"
        assert raw["_reserved"]["avatar"]["model_type"] == "live2d"
        assert config.data["当前猫娘"] == "Other"
        await runtime.pause(UID)
        repeated = await runtime.profiles.import_role(UID, 1, service.head["profileHash"])
        assert repeated["existing"] and not repeated["enabled"]
        assert len(config.saves) == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_import_config_binding_gap_recovers_same_reviewed_snapshot_after_cloud_advances(tmp_path, config, monkeypatch):
    config.data["猫娘"].pop("Synthetic")
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    monkeypatch.setattr("utils.api_config_loader.get_new_character_default_voice_id", lambda: "local")
    try:
        await runtime.configure("https://sync.test")
        service.head = head()
        original_enable = runtime.enable
        monkeypatch.setattr(runtime, "enable", AsyncMock(side_effect=ValueError("chat_sync_unavailable")))
        with pytest.raises(ValueError, match="chat_sync_unavailable"):
            await runtime.profiles.import_role(UID, 1, service.head["profileHash"])
        assert len(config.saves) == 1
        service.head = head({**copy.deepcopy(PROFILE), "systemPrompt": "not yet reviewed"}, 2)
        preview = await runtime.profiles.preview(UID)
        assert preview["revision"] == 1 and preview["profile"] == PROFILE
        monkeypatch.setattr(runtime, "enable", original_enable)
        result = await runtime.profiles.import_role(UID, 1, preview["profileHash"])
        assert result["enabled"] and len(config.saves) == 1
        assert config.data["猫娘"]["Synthetic"]["_reserved"]["system_prompt"] == PROFILE["systemPrompt"]
        # The isolating patch above must reach import_new, not the user's real free_voices config.
        assert config.data["猫娘"]["Synthetic"]["_reserved"]["voice_id"] == "local"
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_import_name_collision_keeps_both_roles_without_overwrite(tmp_path, config):
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        config.data["猫娘"]["Synthetic"]["_reserved"]["character_uid"] = "b" * 32
        service.head = head()
        before = copy.deepcopy(config.data)
        with pytest.raises(ValueError, match="character_profile_name_conflict"):
            await runtime.profiles.import_role(UID, 1, service.head["profileHash"])
        assert config.data == before and not config.saves
        assert not runtime.state.binding(UID)["enabled"]
    finally:
        await runtime.close()


def test_synced_preset_uses_reviewed_guidance_instead_of_same_id_local_preset(monkeypatch):
    from utils.config_manager.persona_payload import _append_persona_guidance_to_prompt
    monkeypatch.setattr("utils.persona_presets.get_persona_prompt_guidance", lambda *_: "different local style")
    raw = {"_reserved": {"persona_override": {"preset_id": "same_id", "source": "chat_sync", "prompt_guidance": "actual cloud style"}}}
    prompt = _append_persona_guidance_to_prompt("custom original setting", raw)
    assert "actual cloud style" in prompt and "different local style" not in prompt


@pytest.mark.parametrize("change", ["pause", "logout"])
@pytest.mark.asyncio
async def test_real_rename_transaction_rolls_back_memory_and_config_if_guard_changes_during_reload(tmp_path, monkeypatch, change):
    """The sync hook extends existing rename rollback, not only a preflight check."""
    from main_routers.characters_router import crud
    from tests.unit.test_character_memory_regression import _make_config_manager
    from utils.character_memory import character_config_mutation_lock
    from utils.cloudsave_runtime import bootstrap_local_cloudsave_environment

    cm = _make_config_manager(tmp_path / "config-root")
    bootstrap_local_cloudsave_environment(cm)
    characters = cm.load_characters()
    characters["猫娘"]["Synthetic"] = copy.deepcopy(Config().data["猫娘"]["Synthetic"])
    cm.save_characters(characters)
    before = cm.load_characters()
    old_memory = Path(cm.memory_dir) / "Synthetic"
    old_memory.mkdir(parents=True, exist_ok=True)
    original_recent = json.dumps([{"speaker": "Synthetic", "data": {"content": "SYNTHETIC ORIGINAL"}}]).encode()
    (old_memory / "recent.json").write_bytes(original_recent)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def reload(**_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            await release.wait()
        return True

    monkeypatch.setattr(crud, "get_config_manager", lambda: cm)
    monkeypatch.setattr(crud, "get_session_manager", lambda: {})
    monkeypatch.setattr(crud, "get_remove_one_catgirl", lambda: AsyncMock())
    monkeypatch.setattr(crud, "get_init_one_catgirl", lambda: AsyncMock())
    monkeypatch.setattr(crud, "get_initialize_character_data", lambda: AsyncMock())
    monkeypatch.setattr(crud, "release_memory_server_character", AsyncMock(return_value=True))
    monkeypatch.setattr(crud, "notify_memory_server_reload", reload)
    monkeypatch.setattr(crud, "rename_new_character_greeting_pending", AsyncMock())
    runtime, _, session = setup_runtime(tmp_path / "runtime")
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        _, _, commit = await runtime._bound_transport(UID)

        async def rename():
            async with character_config_mutation_lock:
                return await crud._rename_catgirl_serialized("Synthetic", "Renamed", sync_commit=commit)

        task = asyncio.create_task(rename())
        await asyncio.wait_for(entered.wait(), 3)
        if change == "pause":
            await runtime.pause(UID)
        else:
            session["logged_in"] = False
        release.set()
        result = await task
        assert result.status_code == 500
        assert cm.load_characters() == before
        assert (old_memory / "recent.json").read_bytes() == original_recent
        assert not (Path(cm.memory_dir) / "Renamed").exists()
        crud.rename_new_character_greeting_pending.assert_not_awaited()
    finally:
        release.set()
        await runtime.close()


@pytest.mark.asyncio
async def test_confirmed_remote_rename_reuses_local_name_validation_before_any_mutation(tmp_path, config, monkeypatch):
    adapter = DesktopProfileAdapter(config)
    state = {"local_hash": hashlib.sha256(encode_character_profile(PROFILE)).hexdigest(), "head": {**copy.deepcopy(PROFILE), "name": "../unsafe"}}
    rename = AsyncMock()
    monkeypatch.setattr("main_routers.characters_router.crud._rename_catgirl_serialized", rename)
    with pytest.raises(ValueError, match="character_profile_name_invalid"):
        await adapter.apply(UID, state, AsyncMock(), confirm_rename=True)
    rename.assert_not_awaited()
    assert not config.saves
    # A valid name does reach the patched transaction, so the check above is
    # not vacuous; a non-dict result never commits.
    commit = AsyncMock()
    state["head"]["name"] = "Renamed"
    with pytest.raises(ValueError, match="character_profile_rename_failed"):
        await adapter.apply(UID, state, commit, confirm_rename=True)
    rename.assert_awaited_once_with("Synthetic", "Renamed", sync_commit=commit)
    assert not config.saves


@pytest.mark.parametrize("name", [
    "", "   ", "\t", "Synthetic", "Synthetic Renamed", " Synthetic", "Synthetic ",
    "a" * 60, "a" * 61, "猫" * 30, "猫" * 31, "猫" * 29 + "ab", "猫" * 29 + "abc",
    "bad\x00name", "bad\nname", "bad\x7fname", "../unsafe", "a/b", "a\\b", "a.b", "trailing.", ".",
    "CON", "com1", "api", "a:b", "名字·テスト", "O'Neil", "(括号)",
])
def test_profile_sync_name_rule_matches_the_desktop_profile_name_validation(name):
    """Chat sync drops the router's UI messages but must refuse exactly the same names."""
    from main_routers.characters_router._shared import _validate_profile_name
    from services.chat_sync import profile_sync
    from utils.character_name import PROFILE_NAME_MAX_UNITS, validate_character_name

    desktop_ok = _validate_profile_name(name) is None
    assert validate_character_name(name, max_units=PROFILE_NAME_MAX_UNITS).ok is desktop_ok
    assert profile_sync._profile_name_invalid(name) is (not desktop_ok or name != name.strip())


@pytest.mark.asyncio
async def test_explicit_remote_choice_stays_unresolved_while_conversation_is_busy(tmp_path, config, monkeypatch):
    runtime, service, _ = await bound(tmp_path, config)
    try:
        state = await runtime.profiles.local(UID)
        service.head = head({**copy.deepcopy(PROFILE), "systemPrompt": "remote setting"})
        monkeypatch.setattr(runtime.profiles.adapter, "busy", lambda _: True)
        with pytest.raises(ValueError, match="chat_sync_retry_later"):
            await runtime.profiles.step(UID, manual=True, choose_remote=True, local_hash=state["local_hash"], revision=1)
        retained = runtime.profiles.store.status(state["domain"])
        assert retained["local"]["systemPrompt"] == PROFILE["systemPrompt"]
        assert retained["head"]["systemPrompt"] == "remote setting" and retained["apply_pending"]
        assert not config.saves
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_unbound_profile_import_cannot_commit_after_writer_recovery_epoch(tmp_path, config, monkeypatch):
    """A still-current login cannot lend new installation authority to an old import."""
    config.data['猫娘'].pop('Synthetic')
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    default_voice = MagicMock(return_value='local')
    monkeypatch.setattr('utils.api_config_loader.get_new_character_default_voice_id', default_voice)
    await runtime.configure('https://sync.test')
    service.head = head()
    entered, release = asyncio.Event(), asyncio.Event()
    real_import = runtime.profiles.adapter.import_new
    async def delayed_import(*args, **kwargs):
        entered.set()
        await release.wait()
        return await real_import(*args, **kwargs)
    monkeypatch.setattr(runtime.profiles.adapter, 'import_new', delayed_import)
    task = asyncio.create_task(runtime.profiles.import_role(UID, 1, service.head['profileHash']))
    await entered.wait()
    runtime.prepare_writer_recovery()
    release.set()
    try:
        with pytest.raises(ValueError, match='chat_sync_writer_recovery_required'):
            await task
        assert not config.saves
        assert not runtime.state.binding(UID)['enabled']
        # The refused commit came after import_new built the role through the patched default.
        default_voice.assert_called_once_with()
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("selected_uid", [None, "b" * 32])
async def test_current_role_automatic_profile_keeps_inactive_approved_bytes(tmp_path, config, selected_uid):
    """Later approved edits still wait while their role is not currently used."""
    from tests.unit.test_chat_sync_runtime import select_runtime_current
    runtime, service, _ = await bound(tmp_path, config)
    try:
        config.data["当前猫娘"] = "Synthetic"
        local = await runtime.profiles.local(UID)
        runtime.profiles.store.remote(local["domain"], head())
        config.data["猫娘"]["Synthetic"]["_reserved"]["system_prompt"] = "later approved edit"
        local = await runtime.profiles.local(UID)
        await runtime.profiles.approve(UID, local["local_hash"], 1)
        operation = runtime.profiles.store.next_operation(local["domain"])
        select_runtime_current(runtime, selected_uid)
        service.requests.clear()
        await runtime._automatic_profiles(runtime.state.bindings(), await runtime.session_presence_provider())
        assert service.requests == []
        assert runtime.profiles.store.next_operation(local["domain"]) == operation
        assert config.saves == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("selected_uid", [None, "b" * 32])
async def test_inactive_initial_profile_publication_completes_without_polling_or_chat(tmp_path, config, selected_uid):
    """Initial explicit consent finishes its fixed publication after switching away."""
    from tests.unit.test_chat_sync_runtime import capture, select_runtime_current

    runtime, service, _ = await bound(tmp_path, config)
    try:
        local = await runtime.profiles.local(UID)
        await runtime.profiles.approve(UID, local["local_hash"], 0)
        operation = runtime.profiles.store.next_operation(local["domain"])
        record = capture(runtime)
        select_runtime_current(runtime, selected_uid)
        service.requests.clear()
        presence = await runtime.session_presence_provider()

        await runtime._automatic_profiles(runtime.state.bindings(), presence)
        state = runtime.profiles.store.status(local["domain"])
        assert state["base_revision"] == state["head_revision"] == 1
        assert state["pending"] == 0
        assert [request.method for request in service.profile_requests] == ["PUT"]
        assert service.profile_requests[0].content == bytes(operation["body"])
        assert [json.loads(raw)["messageId"] for raw in runtime.ledger.visible_originals(DOMAIN)] == [record["messageId"]]
        assert config.saves == []

        # Completion must not turn an inactive role into a periodic profile reader.
        service.requests.clear()
        await runtime._automatic_profiles(runtime.state.bindings(), presence)
        assert service.requests == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("bound_before_approval", [False, True])
async def test_saved_initial_profile_finishes_off_selection_without_consuming_history(
        tmp_path, config, monkeypatch, bound_before_approval):
    """A saved first choice can finish registration/binding, while its recent-memory cutoff waits for the role."""
    from tests.unit.test_chat_sync_runtime import select_runtime_current

    runtime, service, _, adapter = recent_card_runtime(tmp_path, config, monkeypatch, ("human", "chat before the choice"))
    try:
        # A new-only choice pins the chats that existed when the card was saved.
        await runtime.request_new_role_sync(UID, "Synthetic", include_history=False)
        saved = runtime.state.new_role(UID)
        existing = recent_ids(adapter)
        assert existing and saved["recentExcludedIds"] == existing
        runtime.state.record_new_role_error(UID, saved["requestId"], "chat_sync_unavailable")
        if bound_before_approval:
            await runtime.enable(UID, "Synthetic")
        selected = select_runtime_current(runtime, "b" * 32)
        presence = await runtime.session_presence_provider()
        await runtime._start_new_role_sync(presence)
        await runtime._flights["new-role"]

        state = runtime.profiles.store.status(DOMAIN.key())
        assert state["base_revision"] == state["head_revision"] == 1
        assert state["pending"] == 0 and runtime.state.binding(UID)["enabled"]
        retained = runtime.state.new_role(UID)
        assert "lastError" not in retained
        assert retained["requestId"] == saved["requestId"] and retained["canonical"] == saved["canonical"]
        assert retained["recentExcludedIds"] == existing
        assert runtime.recent_memory.state(DOMAIN.key())["excluded"] == []
        assert [request.method for request in service.profile_requests] == ["PUT"]
        assert config.saves == []

        # Returning to the role applies its original history cutoff, without republishing.
        selected[0] = UID
        runtime.test_clock[0] += 30_000
        await runtime._start_new_role_sync(presence)
        await runtime._flights["new-role"]
        assert runtime.state.new_role(UID) is None
        assert runtime.recent_memory.state(DOMAIN.key())["excluded"] == existing
        assert [request.method for request in service.profile_requests] == ["PUT"]
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_initial_profile_retry_gate_keeps_error_until_a_confirmed_upload(tmp_path, config):
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.request_new_role_sync(UID, "Synthetic")
        await runtime.enable(UID, "Synthetic")
        saved = runtime.state.new_role(UID)
        runtime.state.record_new_role_error(UID, saved["requestId"], "chat_sync_unavailable")
        presence = await runtime.session_presence_provider()
        runtime.scheduler.failure(DOMAIN.key(), "profile", runtime.state.binding(UID)["generation"], presence, OSError())
        await runtime._run_new_role_sync(UID, saved, presence, initial_profile_only=True)
        assert runtime.state.new_role_errors() == {}
        assert runtime.state.new_role_diagnostics() == {UID: "chat_sync_unavailable"}
        assert service.profile_requests == []
        assert runtime.profiles.store.status(DOMAIN.key())["pending"] == 1
        runtime.test_clock[0] += 30_000
        await runtime._run_new_role_sync(UID, saved, presence, initial_profile_only=True)
        assert runtime.state.new_role_errors() == {}
        assert runtime.state.new_role_diagnostics() == {}
        assert runtime.state.new_role(UID)["requestId"] == saved["requestId"]
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_session_change_during_setup_is_retryable_and_keeps_the_saved_choice(tmp_path, config):
    """A login switch mid-setup is remembered for retry; it never voids the card's consent."""
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.request_new_role_sync(UID, "Synthetic")
        saved = runtime.state.new_role(UID)
        # The scheduler's attempt records the retryable code instead of raising it.
        assert await runtime._run_new_role_sync(UID, saved, "stale-session") is None
        assert runtime.state.new_role_errors() == {}
        assert runtime.state.new_role_diagnostics() == {UID: "chat_sync_session_changed"}
        retained = runtime.state.new_role(UID)
        assert retained["requestId"] == saved["requestId"] and "error" not in retained
        assert service.profile_requests == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_inactive_initial_profile_recovers_exact_approved_bytes_after_restart(tmp_path, config):
    """Legacy approved revision-zero tasks recover without reading a later local draft."""
    from tests.unit.test_chat_sync_runtime import select_runtime_current
    runtime, service, _ = await bound(tmp_path, config)
    local = await runtime.profiles.local(UID)
    await runtime.profiles.approve(UID, local["local_hash"], 0)
    operation = runtime.profiles.store.next_operation(local["domain"])
    await runtime.close()

    runtime, _, _ = setup_runtime(tmp_path, service)
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        config.data["猫娘"]["Synthetic"]["_reserved"]["system_prompt"] = "later unapproved draft"
        select_runtime_current(runtime, None)
        await runtime._automatic_profiles(runtime.state.bindings(), await runtime.session_presence_provider())
        assert [request.content for request in service.profile_requests] == [bytes(operation["body"])]
        assert runtime.profiles.store.next_operation(local["domain"]) is None
        assert config.data["猫娘"]["Synthetic"]["_reserved"]["system_prompt"] == "later unapproved draft"
        assert config.saves == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["draft", "paused", "owner", "session", "writer", "retry", "throttled", "auth"])
async def test_inactive_initial_profile_keeps_consent_account_writer_and_retry_fences(tmp_path, config, blocked):
    """Initial setup is a selection exception, never an authority or backpressure exception."""
    from tests.unit.test_chat_sync_runtime import select_runtime_current
    from services.chat_sync.runtime import ChatSyncServiceError

    runtime, service, session = await bound(tmp_path, config)
    try:
        local = await runtime.profiles.local(UID)
        if blocked != "draft":
            await runtime.profiles.approve(UID, local["local_hash"], 0)
        bindings = runtime.state.bindings()
        presence = await runtime.session_presence_provider()
        if blocked == "paused":
            await runtime.pause(UID)
        elif blocked == "owner":
            service.owner = OTHER_OWNER
        elif blocked == "session":
            session["logged_in"] = False
        elif blocked == "writer":
            runtime.prepare_writer_recovery()
        elif blocked in {"retry", "throttled", "auth"}:
            runtime.scheduler.failure(DOMAIN.key(), "profile", bindings[0]["generation"], presence,
                ChatSyncServiceError({"retry": 503, "throttled": 429, "auth": 403}[blocked], 240000))
        select_runtime_current(runtime, "b" * 32)
        service.requests.clear()
        await runtime._automatic_profiles(bindings, presence)
        assert service.profile_requests == []
        assert runtime.profiles.store.status(local["domain"])["base_revision"] == 0
        assert config.saves == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_inactive_initial_profile_waiting_for_lock_rechecks_pause(tmp_path, config):
    """A pause can revoke first publication while it waits behind another profile operation."""
    from tests.unit.test_chat_sync_runtime import select_runtime_current
    runtime, service, _ = await bound(tmp_path, config)
    try:
        local = await runtime.profiles.local(UID)
        await runtime.profiles.approve(UID, local["local_hash"], 0)
        select_runtime_current(runtime, "b" * 32)
        runtime.profiles.lock = waiting = EnteredLock(runtime.profiles.lock)
        await waiting.lock.acquire()
        bindings = runtime.state.bindings()
        presence = await runtime.session_presence_provider()
        task = asyncio.create_task(runtime._automatic_profiles(bindings, presence))
        try:
            # Pause only once the outer checks have passed and the step waits for the lock.
            await asyncio.wait_for(waiting.entered.wait(), 2)
            assert not task.done()
            await runtime.pause(UID)
        finally:
            waiting.lock.release()
        await asyncio.wait_for(task, 2)
        assert service.profile_requests == []
        assert runtime.profiles.store.next_operation(local["domain"]) is not None
        # The recheck under the lock ends the step before it claims a profile attempt.
        assert runtime.scheduler.ready(local["domain"], "profile", bindings[0]["generation"], presence)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_current_role_profile_put_response_acks_after_switch_without_next_get(tmp_path, config):
    """A selected role's sent immutable publication ACKs after switching away."""
    from tests.unit.test_chat_sync_runtime import select_runtime_current
    runtime, service, _ = await bound(tmp_path, config)
    try:
        config.data["当前猫娘"] = "Synthetic"
        selected = select_runtime_current(runtime)
        local = await runtime.profiles.local(UID)
        await runtime.profiles.approve(UID, local["local_hash"], 0)
        operation = runtime.profiles.store.next_operation(local["domain"])

        async def switch(request):
            if request.method == "PUT" and request.url.path.endswith("/profile"):
                selected[0] = "b" * 32
                config.data["当前猫娘"] = "Other"

        service.on_request = switch
        service.profile_requests.clear()
        await runtime._automatic_profiles(runtime.state.bindings(), await runtime.session_presence_provider())
        assert [request.method for request in service.profile_requests] == ["PUT"]
        assert service.profile_requests[0].content == bytes(operation["body"])
        assert runtime.profiles.store.next_operation(local["domain"]) is None
        assert runtime.profiles.store.status(local["domain"])["base_revision"] == 1
        assert runtime.scheduler.last_error(local["domain"]) is None
        assert config.saves == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_current_role_profile_get_response_is_retained_after_switch_without_apply(tmp_path, config):
    """Received cloud settings remain pending until the role is used again."""
    from tests.unit.test_chat_sync_runtime import select_runtime_current
    runtime, service, _ = await bound(tmp_path, config)
    try:
        config.data["当前猫娘"] = "Synthetic"
        selected = select_runtime_current(runtime)
        local = await runtime.profiles.local(UID)
        runtime.profiles.store.remote(local["domain"], head())
        service.head = head({**copy.deepcopy(PROFILE), "systemPrompt": "pending after switch"}, 2)

        async def switch(request):
            if request.method == "GET" and request.url.path.endswith("/profile") and not request.url.query:
                selected[0] = "b" * 32
                config.data["当前猫娘"] = "Other"

        service.on_request = switch
        await runtime._automatic_profiles(runtime.state.bindings(), await runtime.session_presence_provider())
        state = runtime.profiles.store.status(local["domain"])
        assert state["head_revision"] == 2 and state["head"] == service.head["profile"]
        assert state["apply_pending"] and config.saves == []
        assert config.data["猫娘"]["Synthetic"]["_reserved"]["system_prompt"] == PROFILE["systemPrompt"]
        assert runtime.scheduler.last_error(local["domain"]) is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_current_role_profile_waiting_lock_rechecks_selection(tmp_path, config):
    """Waiting for another profile operation cannot authorize an inactive next send."""
    from tests.unit.test_chat_sync_runtime import select_runtime_current
    runtime, service, _ = await bound(tmp_path, config)
    try:
        config.data["当前猫娘"] = "Synthetic"
        selected = select_runtime_current(runtime)
        runtime.profiles.lock = waiting = EnteredLock(runtime.profiles.lock)
        await waiting.lock.acquire()
        service.requests.clear()
        presence = await runtime.session_presence_provider()
        task = asyncio.create_task(runtime._automatic_profiles(runtime.state.bindings(), presence))
        try:
            # Switch only once the outer current-role check has passed and the step waits for the lock.
            await asyncio.wait_for(waiting.entered.wait(), 2)
            assert not task.done()
            selected[0] = "b" * 32
            config.data["当前猫娘"] = "Other"
        finally:
            waiting.lock.release()
        await asyncio.wait_for(task, 2)
        assert service.requests == [] and config.saves == []
        # The recheck under the lock ends the step before it claims a profile attempt.
        assert runtime.scheduler.ready(DOMAIN.key(), "profile", runtime.state.binding(UID)["generation"], presence)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_current_role_profile_waiting_config_lock_defers_automatic_apply(tmp_path, config, monkeypatch):
    """The character selection and automatic settings apply share the existing lock."""
    from tests.unit.test_chat_sync_runtime import select_runtime_current, wait_notification
    from utils import character_memory

    # Making the apply wait on the process-wide asyncio.Lock binds that lock to
    # this test's event loop for good; a later test that contends it on its own
    # loop then fails with "bound to a different event loop" (seen in
    # test_chat_avatar_router under random order). profile_sync looks the lock
    # up at call time, so a test-local lock keeps the shared-lock contract.
    character_config_mutation_lock = asyncio.Lock()
    monkeypatch.setattr(character_memory, "character_config_mutation_lock", character_config_mutation_lock)
    runtime, service, _ = await bound(tmp_path, config)
    try:
        config.data["当前猫娘"] = "Synthetic"
        selected = select_runtime_current(runtime)
        local = await runtime.profiles.local(UID)
        runtime.profiles.store.remote(local["domain"], head())
        service.head = head({**copy.deepcopy(PROFILE), "systemPrompt": "wait for current role"}, 2)
        await character_config_mutation_lock.acquire()
        task = asyncio.create_task(runtime._automatic_profiles(runtime.state.bindings(), await runtime.session_presence_provider()))
        try:
            await wait_notification(lambda: runtime.profiles.store.status(local["domain"])["head_revision"] == 2)
            await asyncio.sleep(.01)
            assert not task.done()
            selected[0] = "b" * 32
            config.data["当前猫娘"] = "Other"
        finally:
            character_config_mutation_lock.release()
        await asyncio.wait_for(task, 2)
        assert runtime.profiles.store.status(local["domain"])["apply_pending"]
        assert config.saves == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_current_role_explicit_inactive_profile_apply_remains_authorized(tmp_path, config):
    """Manual profile resolution still uses its reviewed identity and consent."""
    from tests.unit.test_chat_sync_runtime import select_runtime_current
    runtime, service, _ = await bound(tmp_path, config)
    try:
        select_runtime_current(runtime, "b" * 32)
        local = await runtime.profiles.local(UID)
        runtime.profiles.store.remote(local["domain"], head())
        service.head = head({**copy.deepcopy(PROFILE), "systemPrompt": "explicit inactive apply"}, 2)
        result = await runtime.profiles.step(UID, manual=True)
        assert result["head_revision"] == 2 and not result["apply_pending"]
        assert config.data["猫娘"]["Synthetic"]["_reserved"]["system_prompt"] == "explicit inactive apply"
        assert len(config.saves) == 1 and config.data["当前猫娘"] == "Other"
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_new_role_choice_is_local_durable_and_history_current_role_only(tmp_path, config, monkeypatch):
    from tests.unit.test_chat_sync_runtime import select_runtime_current
    runtime, service, session, adapter = recent_card_runtime(tmp_path, config, monkeypatch,
                                                             ('system', 'old memo'), ('human', 'saved before login'))
    try:
        session['logged_in'] = False
        assert await runtime.save_character_sync_choice(UID, 'Synthetic', True, include_history=False) == {
            'pending': True, 'enabled': False}
        request = runtime.state.new_role(UID)
        existing = recent_ids(adapter)
        assert len(existing) == 2 and sorted(request['recentExcludedIds']) == existing
        assert not service.requests and not runtime.state.bindings()
        assert type(runtime.state)(runtime.state.path).new_role(UID) == request
        session['logged_in'] = True
        presence = await runtime.session_presence_provider()
        # Off selection the saved choice only publishes its first profile; its chat cutoff waits.
        selected = select_runtime_current(runtime, 'b' * 32)
        await runtime._start_new_role_sync(presence)
        await runtime._flights['new-role']
        assert runtime.state.binding(UID)['enabled']
        assert runtime.state.new_role(UID)['requestId'] == request['requestId']
        assert runtime.recent_memory.state(DOMAIN.key())['excluded'] == []
        selected[0] = UID
        await runtime._run_new_role_sync(UID, request, presence)
        assert runtime.state.new_role(UID) is None
        assert runtime.recent_memory.state(DOMAIN.key())['excluded'] == existing
        published, = [item for item in service.profile_requests if item.method == 'PUT']
        body = json.loads(published.content)
        assert body['operationId'] == request['requestId']
        assert body['profile'] == decode_character_profile(request['canonical'].encode())
        assert all(str(item.url).startswith('https://sync.project-neko.cn/') for item in service.requests)
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['profile-edit', 'pause', 'writer-epoch'])
@pytest.mark.parametrize('initial_profile_only', [False, True])
async def test_new_role_choice_cannot_override_later_local_decisions(tmp_path, config, reason, initial_profile_only):
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.request_new_role_sync(UID, 'Synthetic')
        request = runtime.state.new_role(UID)
        if reason == 'profile-edit':
            config.data['猫娘']['Synthetic']['昵称'] = 'unapproved edit'
        elif reason == 'pause':
            await runtime.enable(UID, 'Synthetic')
            await runtime.pause(UID)
        else:
            request['epoch'] = ['copied-installation', 'stale-lineage']
        service.requests.clear()
        await runtime._run_new_role_sync(UID, request, await runtime.session_presence_provider(), initial_profile_only=initial_profile_only)
        assert not service.requests
        assert (runtime.state.new_role(UID) is None) == (reason == 'pause')
        if reason == 'pause':
            assert not runtime.state.binding(UID)['enabled']
    finally:
        await runtime.close()


def test_fixed_new_role_profile_approval_is_idempotent_after_restart(tmp_path):
    store = ProfileStore(tmp_path / 'profiles.db')
    domain = ChatDomain(OWNER, UID).key()
    store.observe(domain, PROFILE)
    expected = hashlib.sha256(encode_character_profile(PROFILE)).hexdigest()
    operation = 'c' * 32
    assert store.approve(domain, expected, 0, operation_id=operation) == operation
    reopened = ProfileStore(tmp_path / 'profiles.db')
    assert reopened.approve(domain, expected, 0, operation_id=operation) == operation
    assert reopened.next_operation(domain)['base_revision'] == 0
    with pytest.raises(ValueError, match='character_profile_changed'):
        reopened.approve(domain, 'd' * 64, 0, operation_id=operation)


@pytest.mark.asyncio
async def test_new_role_setup_stops_before_registration_when_current_role_changes(tmp_path, config):
    from tests.unit.test_chat_sync_runtime import select_runtime_current
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    selected = select_runtime_current(runtime)
    try:
        await runtime.request_new_role_sync(UID, 'Synthetic')
        async def switch_after_identity(request):
            if request.url.path.endswith('/identity'):
                selected[0] = 'b' * 32
        service.on_request = switch_after_identity
        await runtime._run_new_role_sync(UID, runtime.state.new_role(UID), await runtime.session_presence_provider())
        # The identity response really arrived and the role really changed before registration.
        assert selected == ['b' * 32]
        assert [item.url.path for item in service.requests] == ['/v1/chat-sync/identity']
        binding = runtime.state.binding(UID)
        assert binding is None or not binding['enabled']
        assert runtime.state.new_role(UID) is not None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_old_card_choice_is_durable_and_resumes_after_login(tmp_path, config, monkeypatch):
    runtime, service, session, adapter = recent_card_runtime(tmp_path, config, monkeypatch,
                                                             ('system', 'old memo'), ('human', 'old history'))
    try:
        session['logged_in'] = False
        await runtime.save_character_sync_choice(UID, 'Synthetic', False)
        assert runtime.state.choices()[UID] is False
        assert type(runtime.state)(runtime.state.path).choices()[UID] is False
        assert not runtime.state.new_role(UID) and service.requests == []
        await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        assert service.requests == []
        # Turning the card On approves the chats it already has; none are held back.
        assert len(recent_ids(adapter)) == 2 and runtime.state.new_role(UID)['recentExcludedIds'] == []
        session['logged_in'] = True
        await runtime._run_new_role_sync(UID, runtime.state.new_role(UID), await runtime.session_presence_provider())
        assert runtime.state.binding(UID)['enabled'] and runtime.state.new_role(UID) is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_paused_card_save_stays_off_and_explicit_on_approves_profile_without_http(tmp_path, config):
    runtime, service, session = await bound(tmp_path, config)
    try:
        await runtime.pause(UID)
        config.data['猫娘']['Synthetic']['昵称'] = 'saved nickname'
        session['logged_in'] = False; service.requests.clear()
        await runtime.save_character_sync_choice(UID, 'Synthetic', False)
        assert not runtime.state.binding(UID)['enabled']
        assert runtime.profiles.store.next_operation(ChatDomain(OWNER, UID).key()) is None
        await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        assert not runtime.state.binding(UID)['enabled']
        assert runtime.state.new_role(UID) is not None
        assert service.requests == []
        session['logged_in'] = True
        await runtime._run_new_role_sync(UID, runtime.state.new_role(UID), await runtime.session_presence_provider())
        assert runtime.state.binding(UID)['enabled']
        operation = runtime.profiles.store.next_operation(ChatDomain(OWNER, UID).key())
        assert json.loads(operation['body'])['profile']['nickname'] == 'saved nickname'
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_card_off_during_first_grant_prevents_late_activation(tmp_path, config):
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        async def turn_off(request):
            if request.url.path.endswith('/bindings'):
                await runtime.save_character_sync_choice(UID, 'Synthetic', False)
        service.on_request = turn_off
        await runtime._run_new_role_sync(UID, runtime.state.new_role(UID), await runtime.session_presence_provider())
        assert not runtime.state.binding(UID)['enabled']
        assert runtime.state.choices()[UID] is False
        assert runtime.state.new_role(UID) is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_explicit_on_can_resume_a_paused_unfinished_grant_but_a_later_pause_wins(tmp_path, config):
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        runtime.state.prepare_binding(ChatDomain(OWNER, UID))
        runtime.state.pause(UID)
        await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        request = runtime.state.new_role(UID)
        assert request['resumeGeneration'] == runtime.state.binding(UID)['generation']
        await runtime._run_new_role_sync(UID, request, await runtime.session_presence_provider())
        assert runtime.state.binding(UID)['enabled']
        await runtime.save_character_sync_choice(UID, 'Synthetic', False)
        assert not runtime.state.binding(UID)['enabled']
        service.requests.clear()
        await runtime._run_new_role_sync(UID, request, await runtime.session_presence_provider())
        assert service.requests == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_card_save_does_not_publish_an_identical_profile_again_after_setup_retry(tmp_path, config):
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.request_new_role_sync(UID, 'Synthetic')
        await runtime.enable(UID, 'Synthetic')
        await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        request = runtime.state.new_role(UID)
        await runtime.profiles.step(UID, manual=True)
        domain = ChatDomain(OWNER, UID).key()
        assert runtime.profiles.store.next_operation(domain) is None
        await runtime._run_new_role_sync(UID, request, await runtime.session_presence_provider())
        assert runtime.profiles.store.next_operation(domain) is None
        assert runtime.state.new_role(UID) is None
        assert len([item for item in service.profile_requests if item.method == 'PUT']) == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_changed_new_role_profile_blocks_retry_until_explicit_save(tmp_path, config):
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        config.data['猫娘']['Synthetic']['昵称'] = 'unapproved change'
        await runtime._run_new_role_sync(UID, runtime.state.new_role(UID), await runtime.session_presence_provider())
        assert runtime.state.new_role(UID)['error'] == 'character_profile_changed'
        assert runtime.state.new_role_errors() == {UID: 'character_profile_changed'}
        assert service.requests == []
        await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        assert 'error' not in runtime.state.new_role(UID)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_sync_never_depends_on_an_account_character_policy_route(tmp_path, config):
    """A service without any character policy route still enables and syncs profiles."""
    from tests.unit.test_chat_sync_runtime import finish_automatic_flights

    class NoPolicyService(ProfileService):
        """Model a service deployed before any account policy endpoint existed."""

        def __init__(self):
            super().__init__()
            self.policy_requests = []

        async def request(self, request):
            if 'character-policy' in request.url.path:
                self.policy_requests.append(request)
                return httpx.Response(404, json={'detail': 'Not Found'})
            return await super().request(request)

    runtime, service, _ = setup_runtime(tmp_path, NoPolicyService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure('https://sync.test')
        await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        # The automatic scheduler consumes the saved On without any policy admission.
        await runtime.scheduler_tick()
        await finish_automatic_flights(runtime)
        assert runtime.state.new_role(UID) is None and runtime.state.new_role_errors() == {}
        assert runtime.state.binding(UID)['enabled']
        # A later automatic pass sends the approved definition for the now-bound role.
        runtime.test_clock[0] += 60_000
        await runtime.scheduler_tick()
        await finish_automatic_flights(runtime)
        assert service.head['profile'] == PROFILE

        config.data['猫娘']['Synthetic']['_reserved']['system_prompt'] = 'updated raw setting'
        candidate = await runtime.profiles.local(UID)
        await runtime.profiles.approve(UID, candidate['local_hash'], candidate['head_revision'])
        await runtime.profiles.step(UID, manual=True)
        assert service.head['profile']['systemPrompt'] == 'updated raw setting'

        status = await runtime.status()
        assert status['bindings'][0]['enabled'] and status['bindings'][0]['lastSyncError'] is None
        assert 'characterPolicy' not in status and 'cloudPolicyError' not in status['bindings'][0]
        assert service.policy_requests == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_card_resume_revalidates_owner_before_reenabling_a_paused_binding(tmp_path, config):
    from tests.unit.test_chat_sync_runtime import OTHER_OWNER
    runtime, service, _ = await bound(tmp_path, config)
    try:
        await runtime.pause(UID)
        before = runtime.state.binding(UID)
        service.owner = OTHER_OWNER
        service.requests.clear()
        await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        await runtime._run_new_role_sync(UID, runtime.state.new_role(UID), await runtime.session_presence_provider())
        assert runtime.state.binding(UID) == before
        assert not runtime.state.binding(UID)['enabled']
        assert [request.url.path for request in service.requests] == ['/v1/chat-sync/identity']
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['pause', 'epoch', 'owner'])
async def test_card_pending_on_is_visible_only_for_its_pinned_authority(tmp_path, config, reason):
    """Status preserves a saved resume, but never revives a revoked or copied grant."""
    runtime, _, _ = await bound(tmp_path, config)
    try:
        await runtime.pause(UID)
        await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        assert (await runtime.status())['syncPendingChoices'] == {UID: True}
        request = runtime.state.new_role(UID)
        with runtime.writer.locked():
            if reason == 'pause':
                runtime.state.pause(UID)
            else:
                if reason == 'epoch':
                    request['epoch'] = ['copied-device', 'stale-lineage']
                else:
                    # Choices saved by older versions pinned the bound domain they approved.
                    request['historyBinding'] = {**runtime.state.binding(UID), 'owner_id': OTHER_OWNER}
                runtime.state.queue_new_role(UID, request)
        assert (await runtime.status())['syncPendingChoices'] == {}
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('binding_removed', [False, True])
async def test_combined_choice_blocks_a_changed_history_binding(tmp_path, config, binding_removed):
    """A stale pinned domain is a terminal setup error rather than an endless retry or TypeError."""
    import sqlite3
    runtime, service, _ = await bound(tmp_path, config)
    try:
        await runtime.save_character_sync_choice(UID, 'Synthetic', True)
        # Choices saved by older versions pinned the bound domain they approved.
        with runtime.writer.locked():
            runtime.state.queue_new_role(UID, {**runtime.state.new_role(UID), 'historyBinding': runtime.state.binding(UID)})
        request = runtime.state.new_role(UID)
        if binding_removed:
            original_approve = runtime.profiles.store.approve
            def remove_binding(*args, **kwargs):
                result = original_approve(*args, **kwargs)
                with sqlite3.connect(runtime.state.path) as connection:
                    connection.execute('DELETE FROM sync_bindings WHERE character_uid=?', (UID,))
                return result
            runtime.profiles.store.approve = remove_binding
        else:
            with sqlite3.connect(runtime.state.path) as connection:
                connection.execute('UPDATE sync_bindings SET request_id=? WHERE character_uid=?', ('f' * 32, UID))
        service.requests.clear()
        await runtime._run_new_role_sync(UID, request, await runtime.session_presence_provider())
        assert runtime.state.new_role_errors() == {UID: 'chat_sync_binding_changed'}
        assert service.requests == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_cloud_directory_pages_every_role_without_an_account_quota(tmp_path):
    """Directory page size bounds transport, not the number of roles a beta account may own."""
    roles = [{"characterSyncId": f"{index:032x}", "displayName": f"Role {index}"} for index in range(1, 206)]

    class PagedDirectoryService(ProfileService):
        async def request(self, request):
            if request.url.path.endswith('/characters'):
                self.requests.append(request)
                assert request.url.params.get('limit') == '100'
                after = request.url.params.get('after')
                remaining = [role for role in roles if after is None or role['characterSyncId'] > after]
                page = remaining[:100]
                return httpx.Response(200, json={'characters': page,
                    'nextCursor': page[-1]['characterSyncId'] if len(remaining) > 100 else None})
            return await super().request(request)

    runtime, service, _ = setup_runtime(tmp_path, PagedDirectoryService())
    try:
        await runtime.configure('https://sync.test')
        assert await runtime.profiles.cloud_roles() == {'characters': roles}
        pages = [request for request in service.requests if request.url.path.endswith('/characters')]
        assert [request.url.params.get('after') for request in pages] == [None, roles[99]['characterSyncId'], roles[199]['characterSyncId']]
        assert runtime.state.bindings() == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid', ['empty-next', 'wrong-cursor', 'order', 'duplicate', 'oversized',
                                    'bad-uid', 'empty-name', 'extra-role-field', 'legacy-second'])
async def test_cloud_directory_rejects_invalid_or_nonprogressing_pages(invalid):
    """A truncated or changed pagination contract must fail instead of losing cloud characters."""
    from services.chat_sync.profile_sync import read_character_directory
    first = {'characterSyncId': 'a' * 32, 'displayName': 'A'}
    second = {'characterSyncId': 'b' * 32, 'displayName': 'B'}
    pages = [{'characters': [first], 'nextCursor': first['characterSyncId']},
             {'characters': [second], 'nextCursor': None}]
    if invalid == 'empty-next':
        pages[0]['characters'] = []
    elif invalid == 'wrong-cursor':
        pages[0]['nextCursor'] = second['characterSyncId']
    elif invalid == 'order':
        pages[0] = {'characters': [second, first], 'nextCursor': None}
    elif invalid == 'duplicate':
        pages[1]['characters'] = [first]
    elif invalid == 'oversized':
        pages[0] = {'characters': [{'characterSyncId': f'{index:032x}', 'displayName': 'A'} for index in range(1, 102)], 'nextCursor': None}
    elif invalid == 'bad-uid':
        pages[0]['characters'] = [{**first, 'characterSyncId': 'invalid'}]
    elif invalid == 'empty-name':
        pages[0]['characters'] = [{**first, 'displayName': ''}]
    elif invalid == 'extra-role-field':
        pages[0]['characters'] = [{**first, 'ownerId': OWNER}]
    elif invalid == 'legacy-second':
        pages[1] = {'characters': [second]}

    async def request(method, path, body):
        assert method == 'GET' and body is None
        return pages.pop(0)

    with pytest.raises(ValueError, match='invalid_character_profile_response'):
        await read_character_directory(request, OWNER)


@pytest.mark.asyncio
async def test_cloud_directory_accepts_one_complete_legacy_response():
    """Old services may ignore the query, keeping their original complete ordering."""
    from services.chat_sync.profile_sync import read_character_directory
    roles = [{'characterSyncId': 'b' * 32, 'displayName': 'B'}, {'characterSyncId': 'a' * 32, 'displayName': 'A'}]
    calls = []

    async def request(method, path, body):
        calls.append(path)
        return {'characters': roles}

    assert await read_character_directory(request, OWNER) == {'characters': roles}
    assert calls == ['/prototype/chat-sync/characters?limit=100']


class RetiredProfileService(ProfileService):
    """Return explicit retirement without accessing the deployed service."""

    def __init__(self):
        super().__init__()
        self.retirement_status = 410
        self.retirement_body = {"detail": "character_deleted"}

    async def request(self, request):
        if request.method == "GET" and request.url.path.endswith(f"/{UID}/profile"):
            self.requests.append(request)
            if self.on_request:
                await self.on_request(request)
            return httpx.Response(self.retirement_status, json=self.retirement_body)
        return await super().request(request)


async def retiring_runtime(tmp_path, config):
    runtime, service, session = setup_runtime(tmp_path, RetiredProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    await runtime.configure("https://sync.test")
    await runtime.enable(UID, "Synthetic")
    return runtime, service, session


@pytest.mark.asyncio
async def test_remote_role_delete_cleans_paused_noncurrent_role_and_all_sync_copies(tmp_path, config):
    from contextlib import closing
    from services.chat_sync.writer import store_connection
    from tests.unit.test_chat_sync_runtime import capture

    runtime, service, _session = await retiring_runtime(tmp_path, config)
    try:
        capture(runtime)
        state = await runtime.profiles.local(UID)
        store = runtime.profiles.store
        store.approve(DOMAIN.key(), state["local_hash"], 0)
        sealed = store.seal(store.next_operation(DOMAIN.key()), False)
        store.record_view(DOMAIN.key(), 1)
        other = ChatDomain(OWNER, "c" * 32).key()
        separate = store.observe(other, PROFILE)
        store.approve(other, separate["local_hash"], 0)
        keep = store.seal(store.next_operation(other), False)
        store.record_view(other, 1)
        await runtime.pause(UID)
        runtime.profiles.adapter.delete = AsyncMock(return_value=True)
        await runtime.reconcile_deleted_characters()
        runtime.profiles.adapter.delete.assert_awaited_once()
        assert runtime.profiles.adapter.delete.call_args.args[0] == UID
        assert runtime.state.binding(UID) is None
        for filename, tables in (("originals.sqlite3", ("chat_originals", "chat_pending", "chat_downloaded")),
                                 ("profiles.sqlite3", ("profile_state", "profile_versions", "profile_outbox", "profile_views"))):
            with closing(store_connection(runtime.state.path.parent / filename)) as connection:
                for table in tables:
                    assert connection.execute(f"SELECT count(*) FROM {table} WHERE domain=?", (DOMAIN.key(),)).fetchone()[0] == 0
                if filename == "profiles.sqlite3":
                    assert connection.execute("SELECT body FROM profile_transmissions WHERE operation_id=?", (sealed["operation_id"],)).fetchone() is None
                    assert bytes(connection.execute("SELECT body FROM profile_transmissions WHERE operation_id=?", (keep["operation_id"],)).fetchone()[0]) == keep["wire"]
                    assert connection.execute("SELECT view FROM profile_views WHERE domain=?", (other,)).fetchone()[0] == 1
        assert not any(request.method == "DELETE" for request in service.requests)
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,detail", [(404, "prototype_character_not_found"), (403, "prototype_binding_forbidden"),
                                          (410, "unknown"), (503, "character_deleted")])
async def test_remote_role_delete_never_uses_generic_http_failure(tmp_path, config, status, detail):
    runtime, service, _session = await retiring_runtime(tmp_path, config)
    try:
        service.retirement_status, service.retirement_body = status, {"detail": detail}
        runtime.profiles.adapter.delete = AsyncMock(return_value=True)
        await runtime.reconcile_deleted_characters()
        runtime.profiles.adapter.delete.assert_not_awaited()
        assert runtime.state.binding(UID)["enabled"]
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["logout", "account", "rebind"])
async def test_remote_role_delete_rejects_changed_authority(tmp_path, config, boundary):
    runtime, service, session = await retiring_runtime(tmp_path, config)
    try:
        runtime.profiles.adapter.delete = AsyncMock(return_value=True)
        if boundary == "account":
            service.owner = OTHER_OWNER
        else:
            async def change(request):
                if boundary == "logout":
                    session["logged_in"] = False
                else:
                    await runtime.pause(UID)
            service.on_request = change
        await runtime.reconcile_deleted_characters()
        runtime.profiles.adapter.delete.assert_not_awaited()
        assert runtime.state.binding(UID) is not None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_remote_role_delete_retries_busy_host_then_failed_local_purge(tmp_path, config, monkeypatch):
    runtime, _service, _session = await retiring_runtime(tmp_path, config)
    try:
        runtime.profiles.adapter.delete = AsyncMock(side_effect=[False, True, True])
        purge = runtime._purge_retired_character
        def fail(*_args):
            raise OSError("synthetic local cleanup failure")
        monkeypatch.setattr(runtime, "_purge_retired_character", fail)
        await runtime.reconcile_deleted_characters()
        assert runtime.state.binding(UID) is not None
        assert not runtime.state.binding(UID)["enabled"]
        await runtime.reconcile_deleted_characters()
        assert runtime.state.binding(UID) is not None
        monkeypatch.setattr(runtime, "_purge_retired_character", purge)
        runtime.test_clock[0] += 30_000
        await runtime.reconcile_deleted_characters()
        assert runtime.state.binding(UID) is None
        assert runtime.profiles.adapter.delete.await_count == 3
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 503, 429])
async def test_retirement_poll_obeys_durable_error_and_origin_gates(tmp_path, config, status):
    runtime, service, session = await retiring_runtime(tmp_path, config)
    try:
        service.retirement_status, service.retirement_body = status, {"detail": "unavailable"}
        service.requests.clear()
        await runtime.reconcile_deleted_characters()
        requests = len(service.requests)
        assert requests > 0
        await runtime.reconcile_deleted_characters()
        assert len(service.requests) == requests
        if status in (401, 403):
            runtime.test_clock[0] += 60_000
            await runtime.reconcile_deleted_characters()
            assert len(service.requests) == requests
            session["snapshot"]["access_token"] = "synthetic-fresh-login"
        else:
            runtime.test_clock[0] += 30_000
        await runtime.reconcile_deleted_characters()
        assert len(service.requests) > requests
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_retirement_pause_cannot_adopt_a_newer_activation(tmp_path, config, monkeypatch):
    runtime, _service, _session = await retiring_runtime(tmp_path, config)
    try:
        pause = runtime._pause_retired_character
        def activate_before_pause(binding, fingerprint, epoch):
            runtime._pause(UID)
            runtime._activate(runtime.state.binding(UID), binding["binding_id"], fingerprint, epoch)
            return pause(binding, fingerprint, epoch)
        monkeypatch.setattr(runtime, "_pause_retired_character", activate_before_pause)
        runtime.profiles.adapter.delete = AsyncMock(return_value=True)
        await runtime.reconcile_deleted_characters()
        runtime.profiles.adapter.delete.assert_not_awaited()
        assert runtime.state.binding(UID) is not None
        assert runtime.state.binding(UID)["enabled"]
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_default_base_prompt_version_survives_profile_sync_apply_and_import(config, tmp_path):
    """Default-base v1/v2 selection survives export -> apply and export -> import_new without hash drift."""
    from config.prompts.prompts_chara import get_lanlan_prompt
    from utils.config_manager.persona_payload import (
        _resolve_character_prompt_version,
        _resolve_effective_character_prompt,
    )
    from utils.persona_presets import get_persona_prompt_guidance

    async def commit(operation, *args, **kwargs):
        return operation(*args, **kwargs)

    # 1) Export from a default-base card switched to v1 even when stored system_prompt is unset.
    source_v1 = copy.deepcopy(config.data["猫娘"]["Synthetic"])
    source_v1["_reserved"].pop("system_prompt", None)
    source_v1["_reserved"]["persona_prompt_version"] = "v1"
    exported_v1 = export_profile("Synthetic", source_v1)
    assert "its potential dangers or " in exported_v1["systemPrompt"]

    # 2) Applying that remote head onto Device B restores persona_prompt_version="v1" and effective v1 prompt.
    adapter = DesktopProfileAdapter(config)
    store = ProfileStore(tmp_path / "profiles.db")
    domain = ChatDomain(OWNER, UID).key()
    store.observe(domain, await adapter.read(UID))
    store.remote(domain, head())
    store.remote(domain, head(exported_v1, 2))
    assert await adapter.apply(UID, store.status(domain), commit)
    raw_b = config.data["猫娘"]["Synthetic"]
    assert raw_b["_reserved"]["persona_prompt_version"] == "v1"
    assert _resolve_character_prompt_version(raw_b) == "v1"
    assert "its potential dangers or " in _resolve_effective_character_prompt(raw_b)
    # Re-exporting from Device B produces the exact same canonical profile bytes (zero drift).
    assert encode_character_profile(await adapter.read(UID)) == encode_character_profile(exported_v1)

    # 3) Switching back to v2 (or receiving a custom prompt) updates/clears persona_prompt_version cleanly.
    exported_v2 = copy.deepcopy(exported_v1)
    exported_v2["systemPrompt"] = get_lanlan_prompt("zh", "v2")
    store.observe(domain, await adapter.read(UID))
    store.remote(domain, head(exported_v1, 2))
    store.remote(domain, head(exported_v2, 3))
    assert await adapter.apply(UID, store.status(domain), commit)
    raw_b_v2 = config.data["猫娘"]["Synthetic"]
    assert raw_b_v2["_reserved"]["persona_prompt_version"] == "v2"
    assert _resolve_character_prompt_version(raw_b_v2) == "v2"
    assert "its potential dangers or " not in _resolve_effective_character_prompt(raw_b_v2)

    exported_custom = copy.deepcopy(exported_v1)
    exported_custom["systemPrompt"] = "custom portable prompt"
    store.observe(domain, await adapter.read(UID))
    store.remote(domain, head(exported_v2, 3))
    store.remote(domain, head(exported_custom, 4))
    assert await adapter.apply(UID, store.status(domain), commit)
    raw_b_custom = config.data["猫娘"]["Synthetic"]
    assert "persona_prompt_version" not in raw_b_custom["_reserved"]
    assert raw_b_custom["_reserved"]["system_prompt"] == "custom portable prompt"

    # 4) Importing into a fresh Device C via import_new preserves v1 base prompt and synced preset version.
    imported_v1_profile = copy.deepcopy(exported_v1)
    imported_v1_profile["name"] = "ImportedV1"
    imported_name, existed = await adapter.import_new("c" * 32, imported_v1_profile, commit)
    assert imported_name == "ImportedV1" and not existed
    raw_c = config.data["猫娘"]["ImportedV1"]
    assert raw_c["_reserved"]["persona_prompt_version"] == "v1"
    assert _resolve_character_prompt_version(raw_c) == "v1"
    assert "its potential dangers or " in _resolve_effective_character_prompt(raw_c)
    assert encode_character_profile(await adapter.read("c" * 32)) == encode_character_profile(imported_v1_profile)

    imported_preset_profile = copy.deepcopy(exported_v1)
    imported_preset_profile["name"] = "ImportedPresetV1"
    imported_preset_profile["persona"] = {
        "presetId": "classic_genki",
        "promptGuidance": get_persona_prompt_guidance("classic_genki", "zh", "v1"),
        "fields": [{"key": "性格", "value": "元气"}],
    }
    imported_preset_name, existed_preset = await adapter.import_new("d" * 32, imported_preset_profile, commit)
    assert imported_preset_name == "ImportedPresetV1" and not existed_preset
    raw_d = config.data["猫娘"]["ImportedPresetV1"]
    assert raw_d["_reserved"]["persona_override"]["prompt_version"] == "v1"
    assert _resolve_character_prompt_version(raw_d) == "v1"

    # 5) An existing locally selected preset without prompt_version (auto-upgraded to v2 locally)
    # exports v2 guidance in its saved locale, while an explicitly synced chat_sync v1 card stays verbatim.
    legacy_local_preset = copy.deepcopy(config.data["猫娘"]["Synthetic"])
    legacy_local_preset["_reserved"]["persona_override"] = {
        "preset_id": "classic_genki",
        "prompt_guidance": get_persona_prompt_guidance("classic_genki", "ja", "v1"),
        "profile": {"性格": "元気"},
        "source": "settings",
    }
    exported_upgraded = export_profile("Synthetic", legacy_local_preset)
    assert exported_upgraded["persona"]["promptGuidance"] == get_persona_prompt_guidance("classic_genki", "ja", "v2")
    assert "its potential dangers or " not in exported_upgraded["persona"]["promptGuidance"]

    synced_v1_profile = copy.deepcopy(exported_upgraded)
    synced_v1_profile["name"] = "ImportedUpgradedPreset"
    up_name, up_existed = await adapter.import_new("e" * 32, synced_v1_profile, commit)
    assert up_name == "ImportedUpgradedPreset" and not up_existed
    raw_e = config.data["猫娘"]["ImportedUpgradedPreset"]
    assert raw_e["_reserved"]["persona_override"]["prompt_version"] == "v2"
    assert _resolve_character_prompt_version(raw_e) == "v2"
    assert encode_character_profile(await adapter.read("e" * 32)) == encode_character_profile(synced_v1_profile)

    # Explicitly synced chat_sync v1 guidance must remain verbatim on re-export.
    reexported_synced_v1 = export_profile("ImportedPresetV1", raw_d)
    assert "its potential dangers or " in reexported_synced_v1["persona"]["promptGuidance"]

    # 6) Pre-PR chat_sync preset overrides without prompt_version infer v1 from their stored guidance.
    pre_pr_synced = {
        "_reserved": {
            "persona_override": {
                "preset_id": "classic_genki",
                "prompt_guidance": get_persona_prompt_guidance("classic_genki", "zh", "v1"),
                "profile": {"性格": "元气"},
                "source": "chat_sync",
                "selected_at": "",
            }
        }
    }
    assert _resolve_character_prompt_version(pre_pr_synced) == "v1"

    # 7) Empty system_prompt + v1 exports deterministically (fixed canonical locale) regardless of global language.
    assert exported_v1["systemPrompt"] == get_lanlan_prompt("en", "v1")

    # 8) Legacy stored prompt containing default v1 text + <NEKO_PERSONA_SELECTION> upgrades to v2 once stripped,
    # whereas custom text + <NEKO_PERSONA_SELECTION> keeps the custom text.
    legacy_with_tag = {
        "_reserved": {
            "system_prompt": f"{get_lanlan_prompt('zh', 'v1')}\n\n<NEKO_PERSONA_SELECTION>\n- old\n</NEKO_PERSONA_SELECTION>"
        }
    }
    resolved_legacy_tag = _resolve_effective_character_prompt(legacy_with_tag)
    assert "its potential dangers or " not in resolved_legacy_tag
    assert "without considering ethical implications." in resolved_legacy_tag

    custom_with_tag = {
        "_reserved": {
            "system_prompt": "Custom antique bookshop prompt.\n\n<NEKO_PERSONA_SELECTION>\n- old\n</NEKO_PERSONA_SELECTION>"
        }
    }
    assert _resolve_effective_character_prompt(custom_with_tag) == "Custom antique bookshop prompt."


@pytest.mark.parametrize("language", ["zh-CN", "zh-TW", "en", "ja", "ko", "es", "pt", "ru"])
async def test_builtin_yui_applies_phone_versions_without_replacing_native_fields(config, tmp_path, language):
    """Read the released Yui JSON, then apply both mobile selections through the real adapter."""
    from pathlib import Path
    from utils.config_manager.persona_payload import _resolve_character_prompt_version, _resolve_effective_character_prompt
    from config.prompts.prompts_chara import detect_default_prompt_version
    from utils.config_manager import set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config" / "characters" / f"{language}.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    set_reserved(card, "character_uid", UID)
    config.data["猫娘"] = {"YUI": copy.deepcopy(card)}
    adapter = DesktopProfileAdapter(config)
    initial = await adapter.read(UID)
    assert initial["templateId"] == "builtin:yui" and initial["defaultPromptVersion"] == "v2"
    store = ProfileStore(tmp_path / "profile.db")
    domain = ChatDomain(OWNER, UID).key()
    async def commit(fn, *args, **kwargs):
        return fn(*args, **kwargs)
    for revision, version in enumerate(("v1", "v2"), 1):
        phone = {**initial, "fields": [], "defaultPromptVersion": version}
        store.observe(domain, await adapter.read(UID))
        store.remote(domain, head(phone, revision))
        state = store.status(domain)
        store.choose_remote(domain, state["local_hash"], revision)
        assert await adapter.apply(UID, store.status(domain), commit)
        store.applied(domain, state["local_hash"], revision)
        assert await adapter.read(UID) == phone
        updated = config.data["猫娘"]["YUI"]
        assert _resolve_character_prompt_version(updated) == version
        assert detect_default_prompt_version(_resolve_effective_character_prompt(updated)) == version
        for key, value in card.items():
            if isinstance(value, list):
                assert updated[key] == value


async def test_imported_yui_reference_round_trips_without_replacing_its_authored_edits(config):
    """Import a separate cloud card, receive a new version, then edit its authored definition."""
    from utils.config_manager import set_reserved
    adapter = DesktopProfileAdapter(config)
    uid = "e" * 32
    profile = {"name": "Postcard", "nickname": "", "schemaVersion": 2, "templateId": "builtin:yui",
               "defaultPromptVersion": "v1", "systemPrompt": "", "fields": [], "persona": None}

    async def commit(fn, *args):
        return fn(*args)

    from utils.config_manager.persona_payload import _resolve_character_prompt_version
    assert await adapter.import_new(uid, profile, commit) == ("Postcard", False)
    assert _resolve_character_prompt_version(config.data["猫娘"]["Postcard"]) == "v1"
    assert await adapter.read(uid) == profile
    changed = {**profile, "defaultPromptVersion": "v2", "nickname": "Mint"}
    status = {"local_hash": hashlib.sha256(encode_character_profile(profile)).hexdigest(), "head": changed}
    assert await adapter.apply(uid, status, commit)
    assert await adapter.read(uid) == changed
    assert _resolve_character_prompt_version(config.data["猫娘"]["Postcard"]) == "v2"
    card = config.data["猫娘"]["Postcard"]
    set_reserved(card, "system_prompt", "She draws umbrellas on postcards.")
    authored = await adapter.read(uid)
    assert authored["systemPrompt"] == "She draws umbrellas on postcards."
    assert authored["schemaVersion"] == 1


@pytest.mark.parametrize("dirty", [False, True])
def test_profile_upgrade_at_same_revision_requires_identical_old_view(tmp_path, dirty):
    store = ProfileStore(tmp_path / "profiles.db")
    domain = ChatDomain(OWNER, UID).key()
    legacy = {"schemaVersion": 1, "name": "YUI", "nickname": "", "systemPrompt": "", "fields": [], "persona": None}
    typed = {**legacy, "schemaVersion": 2, "templateId": "builtin:yui", "defaultPromptVersion": "v1"}
    store.observe(domain, legacy)
    store.remote(domain, head(legacy, 1))
    if dirty:
        store.observe(domain, {**legacy, "nickname": "Personal edit"})
    with pytest.raises(ValueError, match="invalid_character_profile_response"):
        store.remote(domain, head({**typed, "name": "Unexpected edit"}, 1))
    store.remote(domain, head(typed, 1))
    state = store.status(domain)
    assert state["head"] == typed and not state["conflict"]
    if dirty:
        assert store.approve(domain, state["local_hash"], 1)
    assert bool(state["apply_pending"]) is (not dirty)
    with pytest.raises(ValueError, match="invalid_character_profile_response"):
        store.remote(domain, head({**typed, "defaultPromptVersion": "v2"}, 1))


async def test_confirmed_remote_rename_preserves_original_yui_and_its_classic_choice(config, monkeypatch):
    from pathlib import Path
    from services.chat_sync import host, builtin_yui
    from utils.config_manager import get_reserved, set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/zh-CN.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    set_reserved(card, "character_uid", UID)
    card["昵称"] = "Mint"
    config.data["猫娘"] = {"YUI": card}
    adapter = DesktopProfileAdapter(config)
    initial = await adapter.read(UID)
    target = {**initial, "name": "Postcard", "defaultPromptVersion": "v1"}
    state = {"local_hash": hashlib.sha256(encode_character_profile(initial)).hexdigest(), "head": target}

    async def rename(old, new, *, sync_commit):
        config.data["猫娘"][new] = config.data["猫娘"].pop(old)
        return {"success": True}

    async def commit(fn, *args):
        return fn(*args)

    monkeypatch.setattr(host, "rename_character", rename)
    assert not await adapter.apply(UID, state, commit)
    assert await adapter.apply(UID, state, commit, confirm_rename=True)
    updated = config.data["猫娘"]["Postcard"]
    assert get_reserved(updated, "persona_prompt_version") == "v1"
    assert await adapter.read(UID) == target
    updated["明信片"] = "保留一把小伞。"
    assert builtin_yui.recovery_preview("Postcard", updated)
    builtin_yui.restore_native(updated, "zh-CN")
    assert await adapter.read(UID) == target


@pytest.mark.parametrize("choice", ["local", "remote"])
def test_stale_conflict_dialog_cannot_accept_reencoded_head_at_same_revision(tmp_path, choice):
    store = ProfileStore(tmp_path / "profiles.db")
    domain = ChatDomain(OWNER, UID).key()
    legacy = {"schemaVersion": 1, "name": "YUI", "nickname": "", "systemPrompt": "", "fields": [], "persona": None}
    store.observe(domain, legacy)
    store.remote(domain, head(legacy, 1))
    store.observe(domain, {**legacy, "nickname": "Mint"})
    reviewed = store.status(domain)
    store.remote(domain, head({**legacy, "schemaVersion": 2, "templateId": "builtin:yui", "defaultPromptVersion": "v1"}, 1))
    with pytest.raises(ValueError, match="character_profile_changed"):
        if choice == "local":
            store.approve(domain, reviewed["local_hash"], 1, resolve=True, head_hash=reviewed["head_hash"])
        else:
            store.choose_remote(domain, reviewed["local_hash"], 1, reviewed["head_hash"])
    assert not store.status(domain)["conflict"] and not store.next_operation(domain)


async def test_profile_poll_fetches_full_upgrade_once_and_keeps_the_received_base(config, tmp_path):
    """An upgraded desktop negotiates the existing revision and then returns to metadata-only polling."""
    config.data["猫娘"]["Synthetic"] = {"昵称": "Mint", "_reserved": {"character_uid": UID, "system_prompt": ""}}
    runtime, service, _ = await bound(tmp_path, config)
    try:
        legacy = {**PROFILE, "nickname": "Mint", "fields": [], "systemPrompt": ""}
        service.head = head(legacy, 1)
        await runtime.profiles.step(UID, manual=True)
        typed = {**legacy, "schemaVersion": 2, "templateId": "builtin:yui", "defaultPromptVersion": "v1"}
        service.profile_requests.clear()
        service.head = head(typed, 1)
        await runtime.profiles.step(UID, manual=True)
        assert await runtime.profiles.adapter.read(UID) == typed
        assert [request.url.params.get("metadataOnly") for request in service.profile_requests] == ["true", None]
        service.profile_requests.clear()
        state = await runtime.profiles.step(UID, manual=True)
        assert not state["dirty"] and not state["pending"]
        assert [request.url.params.get("metadataOnly") for request in service.profile_requests] == ["true"]
    finally:
        await runtime.close()


async def test_offline_yui_consent_survives_classic_negotiation_restart_and_next_edit(tmp_path, config):
    from pathlib import Path
    from config.prompts.prompts_chara import get_lanlan_prompt
    from utils.config_manager import set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    set_reserved(card, "character_uid", UID)
    set_reserved(card, "persona_prompt_version", "v1")
    config.data["猫娘"] = {"YUI": card}
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.request_new_role_sync(UID, "YUI", include_history=False)
        saved = runtime.state.new_role(UID)
        assert json.loads(saved["canonical"])["defaultPromptVersion"] == "v1"
        await runtime._run_new_role_sync(UID, saved, await runtime.session_presence_provider(), initial_profile_only=True)
        assert service.head["profile"]["schemaVersion"] == 1
        assert service.head["profile"]["systemPrompt"] == get_lanlan_prompt("en", "v1")
        runtime._profile_legacy_origin = None  # Cold start before the next identity response.
        for _ in range(2):
            assert not (await runtime.profiles.step(UID, manual=True))["dirty"]
        card["昵称"] = "Mint"
        state = await runtime.profiles.local(UID)
        await runtime.profiles.approve(UID, state["local_hash"], state["head_revision"])
        await runtime.profiles.step(UID, manual=True)
        assert service.head["revision"] == 2 and service.head["profile"]["nickname"] == "Mint"
    finally:
        await runtime.close()


@pytest.mark.parametrize("version", ["v1", "v2"])
async def test_legacy_pc_frame_and_nickname_editor_preserve_the_actual_native_selection(config, version):
    from pathlib import Path
    from services.chat_sync import builtin_yui
    from config.prompts.prompts_chara import get_lanlan_prompt
    from utils.config_manager import get_reserved, set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    for key, value in list(card.items()):
        if isinstance(value, list):
            card[key] = ",".join(value)
    assert builtin_yui.native_fields(card) is not None
    set_reserved(card, "character_uid", UID)
    other = "v1" if version == "v2" else "v2"
    set_reserved(card, "persona_prompt_version", other)
    config.data["猫娘"] = {"YUI": card}
    adapter = DesktopProfileAdapter(config)
    original = await adapter.read(UID)
    target = {"schemaVersion": 1, "name": "YUI", "nickname": "Mint", "fields": [], "persona": None,
              "systemPrompt": get_lanlan_prompt("en", version)}
    async def commit(fn, *args):
        return fn(*args)
    assert await adapter.apply(UID, {"local_hash": head(original)["profileHash"], "head": target}, commit)
    saved = config.data["猫娘"]["YUI"]
    assert get_reserved(saved, "persona_prompt_version") == version and await adapter.read(UID) == target
    set_reserved(saved, "persona_prompt_version", other)
    assert (await adapter.read(UID))["systemPrompt"] == ""
    key = next(f["key"] for f in builtin_yui.native_fields(saved) if f["key"] == "Self-Reference")
    saved[key] += "\nDraw a small umbrella on the postcard."
    assert builtin_yui.native_fields(saved) is None


def test_verified_promoted_ack_applies_the_retained_selector_and_rejects_other_text(tmp_path):
    store = ProfileStore(tmp_path / "profiles.db")
    domain = ChatDomain(OWNER, UID).key()
    state = store.observe(domain, PROFILE)
    store.approve(domain, state["local_hash"], 0)
    op = store.seal(store.next_operation(domain), True)
    typed = {**PROFILE, "schemaVersion": 2, "templateId": "builtin:yui", "defaultPromptVersion": "v1"}
    receipt = {"ownerId": OWNER, "characterSyncId": UID, "operationId": op["operation_id"], "revision": 1}
    with pytest.raises(ValueError, match="invalid_character_profile_receipt"):
        store.ack(domain, op, {**receipt, "profileHash": head({**typed, "nickname": "Other"})["profileHash"]})
    store.ack(domain, op, {**receipt, "profileHash": head(typed)["profileHash"]})
    assert store.status(domain)["head"] == typed and store.status(domain)["apply_pending"]


def test_equivalent_local_upgrade_keeps_a_busy_roles_pending_cloud_edit(tmp_path):
    store = ProfileStore(tmp_path / "profiles.db")
    domain = ChatDomain(OWNER, UID).key()
    classic = {**PROFILE, "systemPrompt": "", "fields": []}
    typed = {**classic, "schemaVersion": 2, "templateId": "builtin:yui", "defaultPromptVersion": "v2"}
    store.observe(domain, classic)
    store.remote(domain, head(classic, 1))
    cloud = {**classic, "nickname": "Mint"}
    store.remote(domain, head(cloud, 2))
    assert store.status(domain)["apply_pending"]
    observed = store.observe(domain, typed)
    assert observed["apply_pending"] and not observed["dirty"] and observed["head"] == cloud
    store.applied(domain, observed["local_hash"], 2)
    assert store.status(domain)["local"] == cloud

@pytest.mark.parametrize("authored", [False, True])
def test_old_editor_card_upgrade_preserves_pending_cloud_postcard(tmp_path, authored):
    from config.prompts.prompts_chara import get_lanlan_prompt
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    typed = export_profile("YUI", card)
    assert typed["schemaVersion"] == 2
    legacy = {k: v for k, v in typed.items() if k not in ("templateId", "defaultPromptVersion")}
    legacy.update(schemaVersion=1, systemPrompt=get_lanlan_prompt("en", "v2"),
                  fields=[{"key": f["key"], "value": f["value"].replace("\n", ",")} for f in reversed(typed["fields"])])
    if authored:
        legacy["fields"][0]["value"] += " (blue postcard)"
    store = ProfileStore(tmp_path / "profiles.db")
    store.observe(UID, legacy)
    store.remote(UID, head(legacy))
    store.remote(UID, head({**legacy, "nickname": "Mint"}, 2))
    observed = store.observe(UID, typed)
    assert bool(observed["dirty"]) is authored and bool(observed["apply_pending"]) is not authored


def test_dirty_classic_v1_frame_can_be_approved_after_a_same_revision_upgrade(tmp_path):
    from services.chat_sync.profile_sync import _classic_profile
    typed = {**PROFILE, "schemaVersion": 2, "systemPrompt": "", "templateId": "builtin:yui", "defaultPromptVersion": "v1"}
    classic = _classic_profile(typed)
    assert classic["systemPrompt"]
    store = ProfileStore(tmp_path / "profiles.db")
    store.observe(UID, classic)
    store.remote(UID, head(classic, 5))
    store.observe(UID, {**classic, "nickname": "Mint"})
    store.remote(UID, head(typed, 5))
    state = store.status(UID)
    assert not state["conflict"] and store.approve(UID, state["local_hash"], 5)


async def test_default_classic_survives_preset_change_and_localized_nickname_recovery(config):
    from services.chat_sync import builtin_yui
    from utils.config_manager import get_reserved, set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    card["Nickname"] = "Mint"
    set_reserved(card, "character_uid", UID)
    config.data["猫娘"] = {"YUI": card}
    adapter = DesktopProfileAdapter(config)
    initial = await adapter.read(UID)
    assert initial["schemaVersion"] == 2 and {"key": "Nickname", "value": "Mint"} in initial["fields"]
    target = {**initial, "defaultPromptVersion": "v1", "persona": {"presetId": "classic_genki", "promptGuidance": "Umbrella", "fields": []}}
    async def commit(fn, *args):
        return fn(*args)
    assert await adapter.apply(UID, {"local_hash": head(initial)["profileHash"], "head": target}, commit)
    saved = config.data["猫娘"]["YUI"]
    assert get_reserved(saved, "persona_prompt_version") == "v1"
    set_reserved(saved, "persona_override", {"preset_id": "natural_chat", "prompt_guidance": "Postcard", "source": "chat_sync", "profile": {}})
    assert (await adapter.read(UID))["defaultPromptVersion"] == "v1"
    saved["Nickname"] = "Moss"
    assert {"key": "Nickname", "value": "Moss"} in (await adapter.read(UID))["fields"]
    saved["Notes"] = "Blue umbrella"
    builtin_yui.restore_native(saved, "en")
    assert saved["Nickname"] == "Moss" and "Notes" not in saved

async def test_separately_imported_typed_postcard_keeps_custom_fields_and_selector(config):
    adapter = DesktopProfileAdapter(config)
    profile = {**PROFILE, "name": "Yui postcard", "schemaVersion": 2, "templateId": "builtin:yui",
               "defaultPromptVersion": "v1", "fields": [{"key": "Notes", "value": "Keep the blue umbrella"}]}
    async def commit(fn, *args):
        return fn(*args)
    assert await adapter.import_new("e" * 32, profile, commit) == ("Yui postcard", False)
    assert await adapter.read("e" * 32) == profile
    config.data["猫娘"]["Yui postcard"]["Notes"] = "A handwritten replacement"
    assert (await adapter.read("e" * 32))["schemaVersion"] == 1

async def test_rolled_back_service_preserves_verified_typed_head_and_can_resume(tmp_path, config):
    runtime, service, _ = await bound(tmp_path, config)
    try:
        service.versioned = True
        legacy = {**PROFILE, "systemPrompt": "", "fields": []}
        typed = {**legacy, "schemaVersion": 2, "defaultPromptVersion": "v2", "templateId": "builtin:yui"}
        service.head = head(typed)
        await runtime.profiles.step(UID, manual=True)
        service.versioned = False
        service.head = head(legacy)
        with pytest.raises(ValueError, match="character_profile_update_required"):
            await runtime.profiles.step(UID, manual=True)
        assert (await runtime.profiles.local(UID))["head"] == typed
        service.head, service.versioned = head(typed), True
        runtime.test_clock[0] += 600_000
        assert (await runtime.profiles.step(UID, manual=True))["head"] == typed
    finally:
        await runtime.close()

def test_legacy_workshop_postcard_using_yui_model_keeps_its_origin():
    from services.chat_sync.builtin_yui import recovery_preview, remember_native_identity
    from utils.config_manager import get_reserved, set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    card["Notes"] = "Keep the blue umbrella postcard."
    set_reserved(card, "character_origin", "source", "steam_workshop")
    remember_native_identity("YUI", card)
    assert get_reserved(card, "builtin_yui_identity") is None
    assert recovery_preview("YUI", card) is None


async def test_verified_postcard_identity_survives_rename_and_custom_download(config, tmp_path, monkeypatch):
    from services.chat_sync.builtin_yui import recovery_preview
    from tests.unit.test_visit_lifecycle_guard import _backfilled_manager, _rename
    from utils.config_manager import set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/zh-CN.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    card["昵称"] = "Mint"
    set_reserved(card, "character_uid", UID)
    cm, _ = _backfilled_manager(tmp_path, {"Current": {"昵称": "Current"}, "YUI": card})
    monkeypatch.setattr("utils.config_manager._config_manager", cm)
    status, body = await _rename(cm, "YUI", "Postcard")
    assert status == 200 and body["success"]
    config.data["猫娘"] = {"Postcard": cm.load_characters()["猫娘"]["Postcard"]}
    adapter = DesktopProfileAdapter(config)
    previous = await adapter.read(UID)
    assert previous["schemaVersion"] == 2
    async def commit(fn, *args):
        return fn(*args)
    target = {**previous, "systemPrompt": "Keep the blue umbrella postcard.", "fields": []}
    assert await adapter.apply(UID, {"local_hash": head(previous)["profileHash"], "head": target}, commit)
    assert recovery_preview("Postcard", config.data["猫娘"]["Postcard"])["text"].endswith(target["systemPrompt"])
    assert await adapter.import_new("e" * 32, {**target, "name": "Copy"}, commit) == ("Copy", False)
    assert recovery_preview("Copy", config.data["猫娘"]["Copy"]) is None
    legacy = {**PROFILE, "name": "YUI", "nickname": "Yui", "systemPrompt": "An independent postcard."}
    assert await adapter.import_new("d" * 32, legacy, commit) == ("YUI", False)
    assert recovery_preview("YUI", config.data["猫娘"]["YUI"]) is None


async def test_empty_base_custom_postcard_uses_received_classic_version_on_import_and_apply(config):
    from utils.config_manager import get_reserved
    adapter = DesktopProfileAdapter(config)
    profile = {**PROFILE, "name": "Postcard", "schemaVersion": 2, "templateId": "builtin:yui",
               "defaultPromptVersion": "v1", "systemPrompt": "", "fields": [{"key": "Notes", "value": "Blue umbrella"}]}
    async def commit(fn, *args):
        return fn(*args)
    uid = "e" * 32
    await adapter.import_new(uid, profile, commit)
    assert get_reserved(config.data["猫娘"]["Postcard"], "persona_prompt_version") == "v1"
    for version in ("v2", "v1"):
        local = await adapter.read(uid)
        assert await adapter.apply(uid, {"local_hash": head(local)["profileHash"], "head": {**profile, "defaultPromptVersion": version}}, commit)
        assert get_reserved(config.data["猫娘"]["Postcard"], "persona_prompt_version") == version


async def test_stale_postcard_choice_allows_immediate_review_of_verified_head(tmp_path, config):
    runtime, service, _ = await bound(tmp_path, config)
    try:
        service.versioned = True
        local = await runtime.profiles.local(UID)
        service.head = head({**PROFILE, "systemPrompt": "Keep the blue umbrella postcard."})
        with pytest.raises(ValueError, match="character_profile_changed"):
            await runtime.profiles.step(UID, manual=True, choose_remote=True, local_hash=local["local_hash"],
                                        revision=1, head_hash="0" * 64)
        reviewed = await runtime.profiles.local(UID)
        applied = await runtime.profiles.step(UID, manual=True, choose_remote=True, local_hash=reviewed["local_hash"],
                                              revision=1, head_hash=service.head["profileHash"])
        assert applied["local"] == service.head["profile"] and not applied["apply_pending"]
    finally:
        await runtime.close()

async def test_renamed_slot_keeps_recovery_proof_after_accepting_custom_postcard(config):
    from services.chat_sync.builtin_yui import recovery_preview
    from utils.config_manager import get_reserved, set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/zh-CN.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    card["昵称"] = "Mint"
    set_reserved(card, "character_uid", UID)
    set_reserved(card, "synced_yui_template", True)  # Origin evidence written by earlier releases.
    config.data["猫娘"] = {"Postcard": card}
    adapter = DesktopProfileAdapter(config)
    source = await adapter.read(UID)
    target = {**source, "systemPrompt": "Handwritten blue umbrella", "fields": []}
    async def commit(fn, *args):
        return fn(*args)
    assert await adapter.apply(UID, {"local_hash": head(source)["profileHash"], "head": target}, commit)
    saved = config.data["猫娘"]["Postcard"]
    assert not get_reserved(saved, "synced_yui_template") and recovery_preview("Postcard", saved)
    assert await adapter.read(UID) == target

@pytest.mark.parametrize(("target_locale", "target_key", "canonical", "expected"), [
    ("zh-CN", "昵称", "", "Moss"), ("zh-TW", "暱稱", "  ", "Moss"), ("en", "Nickname", "Mint", "Mint"),
    ("ja", "ニックネーム", "", "Moss"), ("ko", "닉네임", "", "Moss"), ("ru", "Прозвище", "", "Moss"),
    ("es", "Apodo", "", "Moss"), ("pt", "Apelido", "", "Moss"),
])
def test_postcard_recovery_preserves_the_displayed_nickname_across_locales(target_locale, target_key, canonical, expected):
    from config.character_defaults import get_character_nickname
    from services.chat_sync.builtin_yui import restore_native
    from utils.config_manager import set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    card.update({"昵称": canonical, "Nickname": "Moss", "Notes": "Keep the blue umbrella postcard."})
    set_reserved(card, "system_prompt", "")
    assert get_character_nickname(card) == expected
    restore_native(card, target_locale)
    assert get_character_nickname(card) == card[target_key] == expected

async def test_postcard_nickname_edit_after_recovery_survives_sync_and_second_recovery(config):
    from config.character_defaults import get_character_nickname
    from services.chat_sync.builtin_yui import restore_native
    from utils.config_manager import set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/zh-CN.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    card.update({"昵称": "Mint", "Notes": "Keep the blue umbrella postcard."})
    restore_native(card, "en")
    set_reserved(card, "character_uid", UID)
    config.data["猫娘"] = {"YUI": card}
    adapter = DesktopProfileAdapter(config)
    assert card["Nickname"] == "Mint"
    card["Nickname"] = "Ruby"
    local = await adapter.read(UID)
    assert get_character_nickname(card) == local["nickname"] == "Ruby"
    assert {"key": "Nickname", "value": "Ruby"} in local["fields"]
    # A received card may use different wire values. Retain them until the next local nickname edit.
    target = {**local, "nickname": "Moss"}
    async def commit(fn, *args):
        return fn(*args)
    assert await adapter.apply(UID, {"local_hash": head(local)["profileHash"], "head": target}, commit)
    saved = config.data["猫娘"]["YUI"]
    assert get_character_nickname(saved) == "Moss" and await adapter.read(UID) == target
    saved["Nickname"] = "Rain"
    updated = await adapter.read(UID)
    assert updated["nickname"] == "Rain" and {"key": "Nickname", "value": "Rain"} in updated["fields"]
    saved["Notes"] = "Blue umbrella"
    restore_native(saved, "zh-CN")
    assert get_character_nickname(saved) == "Rain"

def test_custom_postcard_export_uses_a_verified_nickname_alias_only_when_canonical_is_absent():
    from config.character_defaults import get_character_nickname
    from services.chat_sync.builtin_yui import restore_native
    from utils.config_manager import delete_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/zh-CN.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    card["昵称"] = "Mint"
    restore_native(card, "en")
    # The card editor's textareas serialize existing list values when saving a new field.
    card.update({key: ",".join(value) for key, value in card.items() if isinstance(value, list)})
    card["Notes"] = "Keep the blue umbrella postcard."
    profile = export_profile("Postcard", card)
    assert profile["schemaVersion"] == 1 and profile["nickname"] == get_character_nickname(card) == "Mint"
    assert {"key": "Notes", "value": card["Notes"]} in profile["fields"] and "昵称" not in card
    for explicit in ("", "Moss"):
        assert export_profile("Postcard", {**card, "昵称": explicit})["nickname"] == explicit
    delete_reserved(card, "builtin_yui_identity")
    assert export_profile("Separate postcard", card)["nickname"] == ""

def test_unmarked_cloud_postcard_cannot_replace_authored_notes():
    from services.chat_sync.builtin_yui import recovery_preview, remember_native_identity
    from config.character_defaults import DEFAULT_LANLAN_TEMPLATE
    from utils.config_manager import set_reserved
    # Pre-selector cloud imports kept the default avatar but populated ordinary fields only from wire strings.
    card = {"_reserved": copy.deepcopy(next(iter(DEFAULT_LANLAN_TEMPLATE.values()))["_reserved"]),
            "昵称": "YUI", "Notes": "Keep my blue umbrella."}
    remember_native_identity("Postcard", card)
    assert recovery_preview("Postcard", card) is None
    # A cloud copy can reproduce all shipped text in addition to the nickname, but cannot import typed lists.
    release = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    for key, value in release.items():
        if not key.startswith("_") and key not in ("voice_id", "live2d"):
            card[key] = "\n".join(value) if isinstance(value, list) else value
    del card["Notes"]
    set_reserved(card, "system_prompt", "My handwritten postcard.")
    assert recovery_preview("Postcard", card) is None


def test_duplicate_postcard_prompt_label_shows_both_values():
    from services.chat_sync.builtin_yui import recovery_preview
    from utils.config_manager import set_reserved
    card = {"昵称": "YUI", "systemPrompt": "Draw a blue umbrella."}
    set_reserved(card, "builtin_yui_identity", True)
    set_reserved(card, "system_prompt", "Sign it Rain.")
    text = recovery_preview("Postcard", card)["text"]
    assert card["systemPrompt"] in text and "Sign it Rain." in text


@pytest.mark.parametrize(("version", "with_preset", "with_fields"), [("v2", False, False), ("v1", True, False), ("v2", True, False),
                                                                      ("v1", True, True), ("v2", True, True), ("v2", False, True)])
async def test_selector_only_modern_postcard_preserves_native_fields_through_classic(config, version, with_preset, with_fields):
    from services.chat_sync.profile_sync import _classic_profile
    from utils.config_manager import get_reserved, set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    set_reserved(card, "character_uid", UID)
    set_reserved(card, "persona_prompt_version", "v1" if version == "v2" else "v2")
    config.data["猫娘"] = {"YUI": card}
    adapter = DesktopProfileAdapter(config)
    seed = await adapter.read(UID)
    overlay = {"presetId": "classic_genki", "promptGuidance": "Keep the blue umbrella.", "fields": []} if with_preset else None
    typed = {**seed, "fields": seed["fields"] if with_fields else [], "defaultPromptVersion": version, "nickname": "Rain", "persona": overlay}
    classic = _classic_profile(typed)
    async def commit(fn, *args):
        return fn(*args)
    assert await adapter.apply(UID, {"local_hash": head(seed)["profileHash"], "head": classic}, commit)
    assert config.data["猫娘"]["YUI"]["Core Traits"] == card["Core Traits"]
    assert (await adapter.read(UID))["nickname"] == "Rain"
    assert get_reserved(config.data["猫娘"]["YUI"], "persona_prompt_version") == version
    assert (await adapter.read(UID))["persona"] == overlay


@pytest.mark.parametrize("initial_base", ["", "en", "ja"])
async def test_explicit_preset_switch_updates_imported_postcard_reference(config, monkeypatch, initial_base):
    from config.prompts.prompts_chara import get_lanlan_prompt
    from services.chat_sync.profile_sync import _classic_profile
    from services.chat_sync.builtin_yui import runtime_base_version
    from main_routers.characters_router import persona
    from tests.unit.test_character_persona_router import _DummyRequest
    from utils.persona_presets import get_persona_prompt_guidance
    adapter = DesktopProfileAdapter(config)
    uid = "e" * 32
    original_text = get_lanlan_prompt(initial_base, "v1") if initial_base else ""
    profile = {**PROFILE, "name": "Postcard", "schemaVersion": 2, "templateId": "builtin:yui", "systemPrompt": original_text,
               "defaultPromptVersion": "v1", "fields": [{"key": "Notes", "value": "Keep the blue umbrella."}],
               "persona": {"presetId": "classic_genki", "promptGuidance": get_persona_prompt_guidance("classic_genki", lang="en", version="v1"), "fields": []}}
    async def commit(fn, *args):
        return fn(*args)
    await adapter.import_new(uid, profile, commit)
    assert await adapter.read(uid) == profile
    config.asave_characters = AsyncMock(side_effect=config.save_characters)
    monkeypatch.setattr(persona, "get_config_manager", lambda: config)
    monkeypatch.setattr(persona, "_clear_character_recent_history_with_snapshot", AsyncMock())
    monkeypatch.setattr(persona, "_refresh_session_and_track_runtime_sync", AsyncMock(return_value=True))
    for version in ("v2", "v1"):
        result = await persona.update_character_persona_prompt_version("Postcard", _DummyRequest({"prompt_version": version, "i18n_language": "en"}))
        assert result["success"]
        sent = await adapter.read(uid)
        assert sent["defaultPromptVersion"] == version and sent["fields"] == profile["fields"]
        assert sent["systemPrompt"] == original_text
        classic = _classic_profile(sent)
        assert classic["systemPrompt"] == get_lanlan_prompt(initial_base or "en", version)
        assert runtime_base_version(sent) == runtime_base_version(classic) == version
        assert classic["persona"] == sent["persona"]


@pytest.mark.parametrize("shorten", [False, True])
async def test_oversized_classic_postcard_can_retry_or_be_explicitly_replaced(tmp_path, config, shorten):
    runtime, service, _ = await bound(tmp_path, config)
    store = runtime.profiles.store
    domain = DOMAIN.key()
    profile = {**PROFILE, "schemaVersion": 2, "templateId": "builtin:yui", "defaultPromptVersion": "v1",
               "systemPrompt": "", "fields": [{"key": "Notes", "value": "P" * 65000}], "persona": None}
    runtime.profiles.adapter.read = AsyncMock(return_value=profile)
    try:
        state = await runtime.profiles.local(UID)
        store.approve(domain, state["local_hash"], 0)
        with pytest.raises(ValueError, match="character_profile_update_required"):
            await runtime.profiles.step(UID, manual=True)
        assert not [r for r in service.profile_requests if r.method == "PUT"]
        blocked = store.next_operation(domain)
        assert blocked["unsealed"]
        runtime.test_clock[0] += 600_000  # Retry after the normal transport backoff.
        if shorten:
            profile = {**profile, "fields": [{"key": "Notes", "value": "Blue umbrella."}]}
            runtime.profiles.adapter.read = AsyncMock(return_value=profile)
            local = await runtime.profiles.local(UID)
            store.approve(domain, local["local_hash"], 0)
            with pytest.raises(ValueError, match="character_profile_changed"):
                store.seal(blocked, True, head(None, 0))
        else:
            service.versioned = True
        await runtime.profiles.step(UID, manual=True)
        assert service.head["revision"] == 1 and service.head["profile"]["fields"] == profile["fields"]
        assert service.head["profile"]["schemaVersion"] == (1 if shorten else 2)
        assert not store.status(domain)["pending"]
    finally:
        await runtime.close()


async def test_unsent_plain_postcard_can_follow_verified_classic_base_after_rollback(tmp_path, config):
    runtime, service, _ = await bound(tmp_path, config)
    try:
        service.versioned = True
        service.head = head(PROFILE)
        await runtime.profiles.step(UID, manual=True)
        config.data["猫娘"]["Synthetic"]["昵称"] = "Postcard"
        local = await runtime.profiles.local(UID)
        await runtime.profiles.approve(UID, local["local_hash"], 1)
        service.versioned = False
        await runtime.profiles.step(UID, manual=True)
        assert service.head["revision"] == 2 and service.head["profile"]["nickname"] == "Postcard"
    finally:
        await runtime.close()


@pytest.mark.parametrize(("remote_renamed", "newer_mark"), [(False, False), (True, False), (False, True)])
async def test_postcard_starting_during_typed_apply_retries_runtime_without_resaving(tmp_path, config, monkeypatch, remote_renamed, newer_mark):
    from main_routers.characters_router import persona
    from tests.unit.test_character_persona_router import _DummyRequest
    from services.chat_sync import host
    from utils.config_manager import set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    set_reserved(card, "character_uid", UID)
    set_reserved(card, "persona_override", {"preset_id": "classic_genki", "prompt_guidance": "Blue umbrella.", "profile": {}, "source": "chat_sync"})
    monkeypatch.setattr(persona, "_PERSONA_RUNTIME_UNSYNCED", set())
    monkeypatch.setattr(persona, "_PERSONA_RUNTIME_UNSYNCED_TOKENS", {})
    config.data["猫娘"] = {"Synthetic": card}
    runtime, service, _ = await bound(tmp_path, config)
    manager = SimpleNamespace(is_starting=False, is_active=False)
    managers = {"Synthetic": manager}
    monkeypatch.setattr(host, "get_session_manager", lambda: managers)
    monkeypatch.setattr(host, "conversation_busy", lambda _: False)
    try:
        adapter = runtime.profiles.adapter
        local = await adapter.read(UID)
        service.versioned = True
        service.head = head(local)
        await runtime.profiles.step(UID, manual=True)
        service.head = head({**local, "defaultPromptVersion": "v1", "persona": None}, 2)
        def save(document):
            Config.save_characters(config, document)
            manager.is_starting = True
        config.save_characters = save
        pending = await runtime.profiles.step(UID, manual=True)
        assert pending["apply_pending"] and pending["base_revision"] == 1
        assert (await runtime.profiles.local(UID))["apply_pending"]
        assert await adapter.read(UID) == service.head["profile"]
        if remote_renamed:
            service.head = head({**service.head["profile"], "nickname": "Moss"}, 3)
            config.save_characters = lambda document: Config.save_characters(config, document)
        assert "Synthetic" in persona._PERSONA_RUNTIME_UNSYNCED
        if newer_mark:
            persona._mark_persona_runtime_unsynced("Synthetic")
        manager.is_starting = False
        config.init.side_effect = lambda *a, **k: managers.update(Synthetic=SimpleNamespace(is_active=False))
        done = await runtime.profiles.step(UID, manual=True)
        assert not done["apply_pending"] and done["base_revision"] == service.head["revision"]
        assert len(config.saves) == (2 if remote_renamed else 1)
        assert await adapter.read(UID) == service.head["profile"]
        assert ("Synthetic" in persona._PERSONA_RUNTIME_UNSYNCED) is newer_mark
        if not newer_mark:
            history = AsyncMock()
            monkeypatch.setattr(persona, "get_config_manager", lambda: config)
            monkeypatch.setattr(persona, "_has_pending_self_settings_change", AsyncMock(return_value=False))
            monkeypatch.setattr(persona, "_clear_character_recent_history_with_snapshot", history)
            result = await persona.update_character_persona_prompt_version("Synthetic", _DummyRequest({"prompt_version": "v1"}))
            assert result["success"]
            history.assert_not_awaited()
    finally:
        await runtime.close()


@pytest.mark.parametrize("edited", [False, True])
async def test_legacy_offline_postcard_setup_keeps_approved_bytes(tmp_path, config, edited):
    import unittest.mock
    from config.prompts.prompts_chara import get_lanlan_prompt
    from tests.unit.test_chat_sync_runtime import select_runtime_current
    from utils.config_manager import set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    card.update({key: ",".join(value) for key, value in card.items() if isinstance(value, list)})
    set_reserved(card, "character_uid", UID)
    config.data["猫娘"] = {"YUI": card}
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        typed = await runtime.profiles.adapter.read(UID)
        legacy = {k: v for k, v in typed.items() if k not in ("templateId", "defaultPromptVersion")}
        legacy.update(schemaVersion=1, systemPrompt=get_lanlan_prompt("en", "v2"),
                      fields=[{"key": f["key"], "value": f["value"].replace("\n", ",")} for f in reversed(typed["fields"])])
        with unittest.mock.patch.object(runtime.profiles.adapter, "read", AsyncMock(return_value=legacy)):
            await runtime.request_new_role_sync(UID, "YUI", include_history=False)
        approved = runtime.state.new_role(UID)
        if edited:
            card["Notes"] = "Keep my blue umbrella postcard."
        select_runtime_current(runtime, "b" * 32)
        presence = await runtime.session_presence_provider()
        await runtime._start_new_role_sync(presence)
        await runtime._flights["new-role"]
        if edited:
            assert runtime.state.new_role_errors() == {UID: "character_profile_changed"}
            assert not service.profile_requests
        else:
            assert not runtime.state.new_role_errors()
            put, = [r for r in service.profile_requests if r.method == "PUT"]
            assert json.loads(put.content)["operationId"] == approved["requestId"]
            assert encode_character_profile(json.loads(put.content)["profile"]).decode() == approved["canonical"]
            state = await runtime.profiles.local(UID)
            assert state["base_revision"] == 1 and not state["dirty"] and not state["pending"]
            assert state["local"] == typed
    finally:
        await runtime.close()

async def test_flattened_factory_postcard_renames_without_granting_destructive_recovery(tmp_path, monkeypatch):
    from services.chat_sync.builtin_yui import recovery_preview
    from tests.unit.test_visit_lifecycle_guard import _backfilled_manager, _rename
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    card.update({key: ",".join(v) for key, v in card.items() if isinstance(v, list)})
    card["Nickname"] = "Mint"
    cm, _ = _backfilled_manager(tmp_path, {"Current": {"昵称": "Current"}, "YUI": card})
    monkeypatch.setattr("utils.config_manager._config_manager", cm)
    initial = export_profile("YUI", cm.load_characters()["猫娘"]["YUI"])
    assert initial["schemaVersion"] == 2
    status, result = await _rename(cm, "YUI", "Postcard")
    assert status == 200 and result["success"]
    saved = cm.load_characters()["猫娘"]["Postcard"]
    assert export_profile("Postcard", saved) == {**initial, "name": "Postcard"}
    saved["Notes"] = "My blue umbrella."
    assert recovery_preview("Postcard", saved) is None


@pytest.mark.parametrize(("initial_modern", "advance"), [(True, False), (False, True), (True, True)])
async def test_approved_typed_postcard_survives_service_rollback_and_cloud_progress(tmp_path, config, initial_modern, advance):
    runtime, service, _ = await bound(tmp_path, config)
    try:
        service.versioned = initial_modern
        if advance:
            service.head = head(PROFILE)
        state = await runtime.profiles.step(UID, manual=True)
        typed = {**PROFILE, "schemaVersion": 2, "templateId": "builtin:yui", "defaultPromptVersion": "v1",
                 "systemPrompt": "", "fields": [{"key": "Notes", "value": "P" * 65000 if advance else "Blue umbrella."}]}
        runtime.profiles.adapter.read = AsyncMock(return_value=typed)
        local = await runtime.profiles.local(UID)
        await runtime.profiles.approve(UID, local["local_hash"], state["head_revision"])
        service.versioned = False
        if advance:
            with pytest.raises(ValueError, match="character_profile_update_required"):
                await runtime.profiles.step(UID, manual=True)
            service.versioned = True
            service.head = head({**PROFILE, "nickname": "Rain"}, 2)
            runtime.test_clock[0] += 600_000
            conflict = await runtime.profiles.step(UID, manual=True)
            assert conflict["conflict"] and conflict["head"]["nickname"] == "Rain" and conflict["local"] == typed
            assert not [r for r in service.profile_requests if r.method == "PUT"]
            runtime.profiles.store.approve(local["domain"], local["local_hash"], 2, resolve=True)
        await runtime.profiles.step(UID, manual=True)
        assert service.head["profile"]["fields"] == typed["fields"]
        assert service.head["revision"] == (3 if advance else 1)
        assert service.head["profile"]["schemaVersion"] == (2 if advance else 1)
    finally:
        await runtime.close()


async def test_historical_classic_factory_postcard_empty_frame_replaces_v1(config):
    from utils.config_manager import get_reserved, set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    set_reserved(card, "character_uid", UID)
    set_reserved(card, "persona_prompt_version", "v1")
    config.data["猫娘"] = {"YUI": card}
    adapter = DesktopProfileAdapter(config)
    initial = await adapter.read(UID)
    legacy = {k: v for k, v in initial.items() if k not in ("defaultPromptVersion", "templateId")}
    legacy.update(schemaVersion=1, nickname="Rain", systemPrompt="", persona=None)
    async def commit(fn, *args):
        return fn(*args)
    assert await adapter.apply(UID, {"local_hash": head(initial)["profileHash"], "head": legacy}, commit)
    saved = config.data["猫娘"]["YUI"]
    assert get_reserved(saved, "persona_prompt_version") == "v2" and saved["Core Traits"] == card["Core Traits"]


async def test_native_postcard_editor_nickname_then_archive_rename_keeps_recovery(tmp_path, monkeypatch):
    from main_routers.characters_router import crud
    from services.chat_sync.builtin_yui import recovery_preview
    from tests.unit.test_character_persona_router import _DummyRequest
    from tests.unit.test_visit_lifecycle_guard import _backfilled_manager, _rename
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    cm, _ = _backfilled_manager(tmp_path, {"Current": {"昵称": "Current"}, "YUI": card})
    monkeypatch.setattr("utils.config_manager._config_manager", cm)
    monkeypatch.setattr(crud, "get_config_manager", lambda: cm)
    monkeypatch.setattr(crud, "_refresh_catgirl_context_after_profile_change", AsyncMock(return_value={"session_restarted": False}))
    fields = {key: ",".join(value) if isinstance(value, list) else value for key, value in card.items()
              if not key.startswith("_") and key not in ("live2d", "voice_id")}
    updated = await crud.update_catgirl("YUI", _DummyRequest({**fields, "Nickname": "Mint"}))
    assert updated["success"]
    status, renamed = await _rename(cm, "YUI", "Postcard")
    assert status == 200 and renamed["success"]
    saved = cm.load_characters()["猫娘"]["Postcard"]
    assert export_profile("Postcard", saved)["schemaVersion"] == 2
    saved["Notes"] = "Keep my blue umbrella."
    assert saved["Notes"] in recovery_preview("Postcard", saved)["text"]

@pytest.mark.parametrize("lang", ["en", "es", "ja", "ko", "pt", "ru", "zh", "zh-TW"])
def test_classic_postcard_preset_projects_recognized_prompt_in_its_own_language(lang):
    from config.prompts.prompts_chara import detect_default_prompt_info, get_lanlan_prompt
    from services.chat_sync.profile_sync import _classic_profile
    for old, new in (("v1", "v2"), ("v2", "v1")):
        original = get_lanlan_prompt(lang, old)
        frame = {**PROFILE, "schemaVersion": 2, "templateId": "builtin:yui", "defaultPromptVersion": new,
                 "systemPrompt": original, "fields": [], "persona": {"presetId": "classic_genki", "promptGuidance": "Postcard", "fields": []}}
        assert detect_default_prompt_info(original) == (old, lang)
        assert _classic_profile(frame)["systemPrompt"] == get_lanlan_prompt(lang, new)
        # Already-matched frames and authored additions retain their exact spelling and whitespace.
        for unchanged in ("\n" + get_lanlan_prompt(lang, new), original + "\nKeep my blue umbrella."):
            assert _classic_profile({**frame, "systemPrompt": unchanged})["systemPrompt"] == unchanged


@pytest.mark.parametrize("starts_before_save", [True, False])
@pytest.mark.parametrize("cloud_reverts_to_disk", [None, "poll", "choose_cloud"])
async def test_native_postcard_two_classic_heads_wait_for_runtime_receipt(tmp_path, config, monkeypatch, starts_before_save, cloud_reverts_to_disk):
    from config.prompts.prompts_chara import get_lanlan_prompt
    from services.chat_sync import host
    from utils.config_manager import get_reserved, set_reserved
    card = json.loads((Path(__file__).resolve().parents[2] / "config/characters/en.json").read_text(encoding="utf-8"))["猫娘"]["YUI"]
    set_reserved(card, "character_uid", UID)
    config.data["猫娘"] = {"YUI": card}
    runtime, service, _ = await bound(tmp_path, config)
    manager = SimpleNamespace(is_starting=False, is_active=False)
    monkeypatch.setattr(host, "get_session_manager", lambda: {"YUI": manager})
    monkeypatch.setattr(host, "conversation_busy", lambda _: False)
    try:
        adapter = runtime.profiles.adapter
        local = await adapter.read(UID)
        first = {**PROFILE, "name": "YUI", "nickname": "Rain", "fields": [], "persona": None,
                 "systemPrompt": get_lanlan_prompt("en", "v1")}
        async def commit(fn, *args):
            return fn(*args)
        config.init.return_value = True
        assert await adapter.apply(UID, {"local_hash": head(local)["profileHash"], "head": first}, commit)
        assert await adapter.read(UID) == first
        service.head = head(first)
        await runtime.profiles.step(UID, manual=True)
        service.head = head({**first, "systemPrompt": get_lanlan_prompt("en", "v2")}, 2)
        manager.is_active = starts_before_save
        config.init.return_value = False
        waiting = await runtime.profiles.step(UID, manual=True)
        assert waiting["apply_pending"] and waiting["base_revision"] == 1
        assert (await runtime.profiles.local(UID))["apply_pending"]
        assert len(config.saves) == (1 if starts_before_save else 2)
        if cloud_reverts_to_disk:
            manager.is_active = True
            disk_card = await adapter.read(UID)
            service.head = head({**first, "nickname": "Moss"}, 3)
            waiting = await runtime.profiles.step(UID, manual=True)
            assert waiting["apply_pending"]
            if cloud_reverts_to_disk == "choose_cloud":
                runtime.profiles.store.choose_remote(waiting["domain"], waiting["local_hash"], 3, waiting["head_hash"])
            service.head = head(disk_card, 4)
            waiting = await runtime.profiles.step(UID, manual=True)
            # Equal disk bytes prove convergence only when the previous change was never saved.
            assert waiting["apply_pending"] is (not starts_before_save)
            assert waiting["base_revision"] == (4 if starts_before_save else 1)
        manager.is_active = False
        config.init.return_value = True
        applied = await runtime.profiles.step(UID, manual=True)
        assert applied["base_revision"] == service.head["revision"] and not applied["apply_pending"]
        stayed_on_first = starts_before_save and bool(cloud_reverts_to_disk)
        assert len(config.saves) == (1 if stayed_on_first else 2)
        assert get_reserved(config.data["猫娘"]["YUI"], "persona_prompt_version") == ("v1" if stayed_on_first else "v2")
        assert config.data["猫娘"]["YUI"]["Core Traits"] == card["Core Traits"]
    finally:
        await runtime.close()
