"""Static profile sync uses synthetic identities/configs and in-memory HTTP only."""

import asyncio
import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx2 as httpx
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

    async def request(self, request):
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


def assert_only_first_sharing_receipt_saved(config, before):
    expected = copy.deepcopy(before)
    expected["猫娘"]["Synthetic"]["_reserved"]["profile_sharing_receipt"] = {"awaitingFirstRead": True}
    assert config.saves == [expected]


async def bound(tmp_path, config):
    """Use production binding/scheduler admission with an injected raw-config adapter."""
    runtime, service, session = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    await runtime.configure("https://sync.test")
    before = copy.deepcopy(config.data)
    await runtime.enable(UID, "Synthetic")
    assert_only_first_sharing_receipt_saved(config, before)
    # Subsequent assertions count writes made after binding.
    config.saves.clear()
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
async def test_only_exact_profile_cas_error_opens_conflict(tmp_path, config, detail, expected_conflict):
    runtime, service, _ = await bound(tmp_path, config)
    try:
        local = await runtime.profiles.local(UID)
        await runtime.profiles.approve(UID, local["local_hash"], 0)
        cloud = {**copy.deepcopy(PROFILE), "systemPrompt": "third cloud setting"}
        service.head, service.reject_detail = head(cloud), detail
        if expected_conflict:
            state = await runtime.profiles.step(UID, manual=True)
            assert state["conflict"] and state["head"] == cloud
        else:
            with pytest.raises(ValueError, match="chat_sync_service_rejected"):
                await runtime.profiles.step(UID, manual=True)
            assert runtime.profiles.store.next_operation(local["domain"]) is not None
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
async def test_import_initializes_the_manager_with_the_cloud_selector(tmp_path, config, monkeypatch):
    from config.prompts.prompts_chara import get_character_prompt
    from utils.config_manager.persona_payload import _resolve_effective_character_prompt

    config.data["猫娘"].pop("Synthetic")
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    monkeypatch.setattr("utils.api_config_loader.get_new_character_default_voice_id", lambda: "local")
    path = f"/prototype/chat-sync/characters/{UID}/default-prompt-version"
    service.versions[path] = "v1"
    service.head = head({**PROFILE, "systemPrompt": get_character_prompt(None, "v2"), "persona": None})
    observed = []
    async def initialize(name, **kwargs):
        observed.append(_resolve_effective_character_prompt(config.data["猫娘"][name]))
    config.init.side_effect = initialize
    try:
        await runtime.configure("https://sync.test")
        await runtime.profiles.import_role(UID, 1, service.head["profileHash"])
        assert [prompt.strip() for prompt in observed] == [get_character_prompt(None, "v1").strip()]
        assert config.data["猫娘"]["Synthetic"]["_reserved"]["default_prompt_version"] == "v1"
        assert runtime.profiles.store.pending_default_version(runtime.state.binding(UID)["binding_id"]) is None
        assert config.data["当前猫娘"] == "Other"
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_first_enable_queues_saved_version_despite_post_activation_marker(tmp_path, config):
    """The binding POST marker must not look like an external binding change."""
    config.data["猫娘"]["Synthetic"]["_reserved"]["default_prompt_version"] = "v1"
    config.data["猫娘"]["Synthetic"]["_reserved"]["default_prompt_version_pending"] = True
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    path = f"/prototype/chat-sync/characters/{UID}/default-prompt-version"
    try:
        await runtime.configure("https://sync.test")
        binding = await runtime.enable(UID, "Synthetic")
        assert binding["enabled"]
        assert runtime.profiles.store.pending_default_version(binding["binding_id"]) == "v1"
        await runtime.profiles.step(UID, manual=True)
        assert service.versions[path] == "v1"
        assert runtime.profiles.store.pending_default_version(binding["binding_id"]) is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 503])
async def test_import_selector_absence_or_transient_failure(tmp_path, config, monkeypatch, status):
    """A legacy server can import. An outage must not expose an incorrectly initialized card."""
    from services.chat_sync.runtime import ChatSyncServiceError

    config.data["猫娘"].pop("Synthetic")
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    monkeypatch.setattr("utils.api_config_loader.get_new_character_default_voice_id", lambda: "local")
    request = runtime._request
    async def unavailable(method, path, *args, **kwargs):
        if path.endswith("/default-prompt-version"):
            raise ChatSyncServiceError(status)
        return await request(method, path, *args, **kwargs)
    try:
        await runtime.configure("https://sync.test")
        service.head = head()
        monkeypatch.setattr(runtime, "_request", unavailable)
        if status == 503:
            with pytest.raises(ChatSyncServiceError):
                await runtime.profiles.import_role(UID, 1, service.head["profileHash"])
            assert "Synthetic" not in config.data["猫娘"]
            config.init.assert_not_awaited()
            monkeypatch.setattr(runtime, "_request", request)
        result = await runtime.profiles.import_role(UID, 1, service.head["profileHash"])
        assert result["enabled"]
        config.init.assert_awaited_once_with("Synthetic", is_new=False)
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
        original_activate = runtime._activate
        monkeypatch.setattr(runtime, "_activate", MagicMock(side_effect=ValueError("chat_sync_unavailable")))
        with pytest.raises(ValueError, match="chat_sync_unavailable"):
            await runtime.profiles.import_role(UID, 1, service.head["profileHash"])
        assert len(config.saves) == 1
        service.head = head({**copy.deepcopy(PROFILE), "systemPrompt": "not yet reviewed"}, 2)
        preview = await runtime.profiles.preview(UID)
        assert preview["revision"] == 1 and preview["profile"] == PROFILE
        monkeypatch.setattr(runtime, "_activate", original_activate)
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
        assert not any(req.url.path.endswith("/bindings") for req in service.requests)
        assert not (runtime.state.binding(UID) or {}).get("enabled")
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_import_case_insensitive_name_collision_blocks_cloud_create(tmp_path, config):
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    try:
        await runtime.configure("https://sync.test")
        config.data["猫娘"]["Synthetic"]["_reserved"]["character_uid"] = "b" * 32
        config.data["猫娘"]["YUI"] = {
            "昵称": "YUI",
            "_reserved": {"character_uid": "d" * 32},
        }
        cloud_yui = {**copy.deepcopy(PROFILE), "name": "Yui", "nickname": "Yui"}
        service.head = head(cloud_yui)
        before = copy.deepcopy(config.data)
        with pytest.raises(ValueError, match="character_profile_name_conflict"):
            await runtime.profiles.import_role(UID, 1, service.head["profileHash"])
        assert config.data == before and not config.saves
        assert not any(req.url.path.endswith("/bindings") for req in service.requests)
        assert not (runtime.state.binding(UID) or {}).get("enabled")

        # Recheck under character_config_mutation_lock during installation also rejects case-only collisions.
        commit = AsyncMock()
        with pytest.raises(ValueError, match="character_profile_name_conflict"):
            await runtime.profiles.adapter.import_new(UID, cloud_yui, commit)
        assert config.data == before and not config.saves
        commit.assert_not_awaited()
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

    config.data["猫娘"]["Synthetic"]["_reserved"]["default_prompt_version"] = "v1"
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
        assert service.versions.get(f"/prototype/chat-sync/characters/{UID}/default-prompt-version") == "v1"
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
        before = copy.deepcopy(config.data)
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
        assert_only_first_sharing_receipt_saved(config, before)

        # Returning to the role applies its original history cutoff, without republishing.
        selected[0] = UID
        runtime.test_clock[0] += 30_000
        await runtime._start_new_role_sync(presence)
        await runtime._flights["new-role"]
        assert runtime.state.new_role(UID) is None
        assert runtime.recent_memory.state(DOMAIN.key())["excluded"] == existing
        assert [request.method for request in service.profile_requests] == ["PUT"]
        assert_only_first_sharing_receipt_saved(config, before)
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
        await asyncio.wait_for(task, 10)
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
@pytest.mark.parametrize("sharing_supported", [True, False])
async def test_sync_never_depends_on_an_account_character_policy_route(tmp_path, config, sharing_supported):
    """A service without any character policy route still enables and syncs profiles."""
    from memory.user_profile import is_character_profile_shared
    from tests.unit.test_chat_sync_runtime import finish_automatic_flights

    class NoPolicyService(ProfileService):
        """Model a service deployed before any account policy endpoint existed."""

        def __init__(self):
            super().__init__()
            self.policy_requests = []
            self.sharing_reads = 0

        async def request(self, request):
            if request.url.path.endswith(f'/{UID}/profile-sharing'):
                assert request.method == 'GET'
                self.sharing_reads += 1
                if sharing_supported:
                    return httpx.Response(200, json={'ownerId': OWNER, 'characterSyncId': UID,
                                                     'revision': 0, 'enabled': True})
                return httpx.Response(404, json={'detail': 'Not Found'})
            if 'character-policy' in request.url.path:
                self.policy_requests.append(request)
                return httpx.Response(404, json={'detail': 'Not Found'})
            return await super().request(request)

    runtime, service, _ = setup_runtime(tmp_path, NoPolicyService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    runtime.recent_character_name = AsyncMock(return_value="Synthetic")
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
        binding = status['bindings'][0]
        assert binding['enabled'] and service.sharing_reads > 0
        assert is_character_profile_shared(config.data, 'Synthetic') is sharing_supported
        sharing_error = None if sharing_supported else 'chat_sync_service_rejected'
        assert binding['lastSyncError'] == sharing_error
        assert binding['channelStatus']['profile']['lastError'] is None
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
        await runtime.profiles.local(UID)
        await runtime.pause(UID)
        runtime.profiles.adapter.delete = AsyncMock(return_value=True)
        await runtime.reconcile_deleted_characters()
        runtime.profiles.adapter.delete.assert_awaited_once()
        assert runtime.profiles.adapter.delete.call_args.args[0] == UID
        assert runtime.state.binding(UID) is None
        for filename, tables in (("originals.sqlite3", ("chat_originals", "chat_pending", "chat_downloaded")),
                                 ("profiles.sqlite3", ("profile_state", "profile_versions", "profile_outbox"))):
            with closing(store_connection(runtime.state.path.parent / filename)) as connection:
                for table in tables:
                    assert connection.execute(f"SELECT count(*) FROM {table} WHERE domain=?", (DOMAIN.key(),)).fetchone()[0] == 0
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
    from config.prompts.prompts_chara import get_character_prompt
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
    exported_v2["systemPrompt"] = get_character_prompt("zh", "v2")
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
    assert exported_v1["systemPrompt"] == get_character_prompt("en", "v1")

    # 8) Legacy stored prompt containing default v1 text + <NEKO_PERSONA_SELECTION> upgrades to v2 once stripped,
    # whereas custom text + <NEKO_PERSONA_SELECTION> keeps the custom text.
    legacy_with_tag = {
        "_reserved": {
            "system_prompt": f"{get_character_prompt('zh', 'v1')}\n\n<NEKO_PERSONA_SELECTION>\n- old\n</NEKO_PERSONA_SELECTION>"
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


@pytest.mark.asyncio
async def test_version_only_roundtrip_on_a_custom_role_keeps_profile_and_active_preset(tmp_path, config):
    from utils.config_manager.persona_payload import _resolve_character_prompt_version
    runtime, service, _ = await bound(tmp_path, config)
    adapter, store = runtime.profiles.adapter, runtime.profiles.store
    binding = runtime.state.binding(UID)
    _, request, commit = await runtime._bound_transport(UID)
    original = await adapter.read(UID)
    key = binding["binding_id"]
    store.queue_default_version(key, "v2")
    await adapter.sync_default_version(UID, key, store, request, commit)
    assert store.pending_default_version(key) is None
    path = f"/prototype/chat-sync/characters/{UID}/default-prompt-version"
    assert service.versions[path] == "v2"
    raw = config.data["猫娘"]["Synthetic"]
    raw["_reserved"]["persona_override"] = {"preset_id": "classic_genki", "prompt_version": "v2"}
    service.versions[path] = "v1"
    await adapter.sync_default_version(UID, key, store, request, commit)
    saved = config.data["猫娘"]["Synthetic"]
    assert _resolve_character_prompt_version(saved) == "v2"
    del saved["_reserved"]["persona_override"]
    assert _resolve_character_prompt_version(saved) == "v1"
    assert await adapter.read(UID) == original
    assert config.data["猫娘"]["Other"]["_reserved"] == {"character_uid": "b" * 32}


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", ["I restore silver postcards at a lighthouse.", "你是古书店老板 Clara，从不使用猫娘口癖。"])
async def test_authored_card_recovers_its_own_prompt_after_remote_v1(tmp_path, config, monkeypatch, setting):
    from utils.config_manager.persona_payload import _resolve_effective_character_prompt
    from config.prompts.prompts_chara import get_character_prompt

    # Both a mobile biography and a hand-written desktop instruction use the same static field.
    profile = {**PROFILE, "name": "Clara", "systemPrompt": setting, "fields": []}
    config.data["猫娘"].pop("Synthetic")
    adapter = DesktopProfileAdapter(config)
    monkeypatch.setattr("utils.api_config_loader.get_new_character_default_voice_id", lambda: "local")

    async def commit(fn, *args):
        return fn(*args)

    await adapter.import_new(UID, profile, commit)
    store = ProfileStore(tmp_path / "selector.sqlite")
    for version in ("v2", "v1"):
        await adapter.sync_default_version(UID, "grant", store, AsyncMock(return_value={"defaultPromptVersion": version}), commit)
        prompt = _resolve_effective_character_prompt(config.data["猫娘"]["Clara"])
        assert prompt == (get_character_prompt(version=version) + "\n\n" + setting if version == "v2" else setting)
        assert await adapter.read(UID) == profile


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [400, 404, 409, 422, 503, {}, {"defaultPromptVersion": "v2"}])
async def test_unavailable_selector_keeps_queued_switch_and_publishes_approved_profile(tmp_path, config, response):
    runtime, service, _ = await bound(tmp_path, config)
    try:
        binding = runtime.state.binding(UID)
        key = binding["binding_id"]
        runtime.profiles.store.queue_default_version(key, "v1")
        original = service.request
        offline = True

        async def older(request):
            if request.url.path.endswith("/default-prompt-version"):
                if offline:
                    raise httpx.ReadError("synthetic connection loss")
                if response is not None:
                    return httpx.Response(response, json={}) if isinstance(response, int) else httpx.Response(200, json=response)
            return await original(request)

        await runtime.http.aclose()
        runtime.http = httpx.AsyncClient(transport=httpx.MockTransport(older))
        local = await runtime.profiles.local(UID)
        await runtime.profiles.approve(UID, local["local_hash"], 0)
        with pytest.raises(ValueError, match="^chat_sync_network_unavailable$"):
            await runtime.profiles.step(UID, manual=True)
        assert runtime.scheduler.last_error(DOMAIN.key()) == "chat_sync_network_unavailable"

        offline = False
        runtime.test_clock[0] += 180_000
        await runtime.profiles.step(UID, manual=True)
        assert service.head["profile"] == local["local"]
        assert runtime.profiles.store.pending_default_version(key) == "v1"
        # An answered selector defer (404/5xx/bad body) retires the stale outage while the choice stays queued.
        assert runtime.scheduler.channel_status(DOMAIN.key())["profile"] == {
            "status": "success", "lastSuccessAt": runtime.test_clock[0], "lastError": None,
        }
        assert runtime.scheduler.last_error(DOMAIN.key()) is None

        # A later valid receipt still delivers the queued choice after normal profile sync resumed.
        response = None
        await runtime.profiles.step(UID, manual=True)
        assert service.versions[f"/prototype/chat-sync/characters/{UID}/default-prompt-version"] == "v1"
        assert runtime.profiles.store.pending_default_version(key) is None
        assert runtime.scheduler.channel_status(DOMAIN.key())["profile"]["lastError"] is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_unbound_and_paused_version_choices_publish_only_after_consent(tmp_path, config, monkeypatch):
    from services.chat_sync.runtime import queue_default_prompt_version

    config.data["猫娘"]["Synthetic"]["_reserved"]["default_prompt_version"] = "v1"
    config.app_docs_dir = tmp_path
    runtime, service, _ = await bound(tmp_path, config)
    monkeypatch.setattr("services.chat_sync.runtime.get_desktop_chat_sync_runtime", AsyncMock(return_value=runtime))
    path = f"/prototype/chat-sync/characters/{UID}/default-prompt-version"
    try:
        await runtime.profiles.step(UID, manual=True)
        assert service.versions[path] == "v1"
        await runtime.pause(UID)
        await queue_default_prompt_version(config, UID, "v2")
        assert service.versions[path] == "v1"
        await runtime.enable(UID, "Synthetic")
        await runtime.profiles.step(UID, manual=True)
        assert service.versions[path] == "v2"
        assert not any(r.method == "PUT" for r in service.profile_requests)
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_field", ["x" * 65537, {"structured": "value"}], ids=["oversized", "structured"])
async def test_invalid_local_profile_keeps_subsequent_version_polls_eligible(tmp_path, config, bad_field):
    runtime, service, _ = await bound(tmp_path, config)
    try:
        key = runtime.state.binding(UID)["binding_id"]
        from services.chat_sync.ledger import ChatDomain
        domain = ChatDomain(runtime.state.binding(UID)["owner_id"], UID).key()
        await runtime.profiles.step(UID, manual=True)
        before = runtime.scheduler.channel_status(domain)["profile"]["lastSuccessAt"]
        assert before is not None
        config.data["猫娘"]["Synthetic"]["背景"] = bad_field
        for version in ("v1", "v2"):
            runtime.profiles.store.queue_default_version(key, version)
            with pytest.raises(ValueError, match="invalid_character_profile|character_profile_unsupported_value"):
                await runtime.profiles.step(UID, manual=True)
            assert service.versions[f"/prototype/chat-sync/characters/{UID}/default-prompt-version"] == version
            status = runtime.scheduler.channel_status(domain)["profile"]
            assert status["lastError"] in {"invalid_character_profile", "character_profile_unsupported_value"}
            assert status["lastSuccessAt"] == before
            for _ in range(5):
                runtime.scheduler.request_check(domain, "profile")
                assert not runtime.scheduler.ready(domain, "profile", runtime.state.binding(UID)["generation"], "session")
            runtime.test_clock[0] += 120_000
        del config.data["猫娘"]["Synthetic"]["背景"]
        await runtime.profiles.step(UID, manual=True)
        assert runtime.scheduler.channel_status(domain)["profile"]["lastError"] is None
        assert service.profile_requests
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_first_grant_retries_the_saved_choice_after_queue_storage_interruption(tmp_path, config, monkeypatch):
    import sqlite3
    runtime, service, _ = setup_runtime(tmp_path, ProfileService())
    runtime.profiles.adapter = DesktopProfileAdapter(config)
    config.data["猫娘"]["Synthetic"]["_reserved"]["default_prompt_version"] = "v1"
    try:
        await runtime.configure("https://sync.test")
        with monkeypatch.context() as faults:
            def interrupted(*args, **kwargs):
                raise sqlite3.OperationalError("synthetic queue interruption")
            faults.setattr(runtime.profiles.store, "queue_default_version", interrupted)
            with pytest.raises(sqlite3.OperationalError):
                await runtime.enable(UID, "Synthetic")
        await runtime.enable(UID, "Synthetic")
        await runtime.profiles.step(UID, manual=True)
        assert service.versions.get(f"/prototype/chat-sync/characters/{UID}/default-prompt-version") == "v1"
        assert not any(r.method == "PUT" for r in service.profile_requests)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_recovered_writer_sends_local_choice_before_a_stale_cloud_read(tmp_path, config):
    runtime, service, _ = await bound(tmp_path, config)
    path = f"/prototype/chat-sync/characters/{UID}/default-prompt-version"
    try:
        # The persona router saved the tap while the optional SQLite writer was quarantined.
        config.data["猫娘"]["Synthetic"]["_reserved"].update(default_prompt_version="v1", default_prompt_version_pending=True)
        service.versions[path] = "v2"
        await runtime.profiles.step(UID, manual=True)
        saved = config.data["猫娘"]["Synthetic"]["_reserved"]
        assert saved["default_prompt_version"] == service.versions[path] == "v1"
        assert "default_prompt_version_pending" not in saved
        service.versions[path] = "v2"
        await runtime.profiles.step(UID, manual=True)
        assert config.data["猫娘"]["Synthetic"]["_reserved"]["default_prompt_version"] == "v2"
    finally:
        await runtime.close()

@pytest.mark.asyncio
async def test_recovery_does_not_upload_an_acknowledged_version(tmp_path, config):
    from services.chat_sync.recovery import stage_authority
    runtime, service, _ = await bound(tmp_path, config)
    path = f"/prototype/chat-sync/characters/{UID}/default-prompt-version"
    try:
        service.versions[path] = "v1"
        await runtime.profiles.step(UID, manual=True)
        assert config.data["猫娘"]["Synthetic"]["_reserved"]["default_prompt_version"] == "v1"
        stage_authority(runtime)
        service.versions[path] = "v2"
        await runtime.enable(UID, "Synthetic")
        binding = runtime.state.binding(UID)
        assert runtime.profiles.store.pending_default_version(binding["binding_id"]) is None
        await runtime.profiles.step(UID, manual=True)
        assert config.data["猫娘"]["Synthetic"]["_reserved"]["default_prompt_version"] == "v2"
        assert service.versions[path] == "v2"
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_inactive_role_finishes_only_the_selector_after_first_upload(tmp_path, config):
    from tests.unit.test_chat_sync_runtime import select_runtime_current
    config.data["猫娘"]["Synthetic"]["_reserved"]["default_prompt_version"] = "v1"
    runtime, service, _ = await bound(tmp_path, config)
    path = f"/prototype/chat-sync/characters/{UID}/default-prompt-version"
    calls = []
    unavailable = True
    async def request(req):
        calls.append((req.method, req.url.path))
        if unavailable and req.url.path == path:
            return httpx.Response(503)
        return await service.request(req)
    try:
        local = await runtime.profiles.local(UID)
        await runtime.profiles.approve(UID, local["local_hash"], 0)
        select_runtime_current(runtime, "b"*32)
        await runtime.http.aclose()
        runtime.http = httpx.AsyncClient(transport=httpx.MockTransport(request))
        presence = await runtime.session_presence_provider()
        await runtime._automatic_profiles(runtime.state.bindings(), presence)
        assert service.head["revision"] == 1
        config.data["猫娘"]["Synthetic"]["背景"] = "A later unpublished postcard."
        calls.clear()
        unavailable = False
        runtime.test_clock[0] += 180_000
        await runtime._automatic_profiles(runtime.state.bindings(), presence)
        assert service.versions[path] == "v1"
        assert [(m, p) for m,p in calls if p.endswith(("/profile", "/default-prompt-version"))] == [("PUT", path)]
        assert service.head["revision"] == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("draft_error", [False, True])
async def test_background_selector_receipt_keeps_the_last_full_profile_result(tmp_path, config, draft_error):
    from tests.unit.test_chat_sync_runtime import select_runtime_current

    runtime, service, _ = await bound(tmp_path, config)
    path = f"/prototype/chat-sync/characters/{UID}/default-prompt-version"
    offline = True

    async def request(req):
        if req.url.path == path and offline:
            raise httpx.ReadError("offline")
        return await service.request(req)

    try:
        await runtime.profiles.step(UID, manual=True)
        previous = runtime.scheduler.channel_status(DOMAIN.key())["profile"]
        if draft_error:
            config.data["猫娘"]["Synthetic"]["背景"] = {"unsupported": "unpublished draft"}
            with pytest.raises(ValueError, match="character_profile_unsupported_value"):
                await runtime.profiles.step(UID, manual=True)
        binding = runtime.state.binding(UID)
        runtime.profiles.store.queue_default_version(binding["binding_id"], "v1")
        select_runtime_current(runtime, "b" * 32)
        await runtime.http.aclose()
        runtime.http = httpx.AsyncClient(transport=httpx.MockTransport(request))
        presence = await runtime.session_presence_provider()
        runtime.test_clock[0] += 180_000
        await runtime._automatic_profiles([binding], presence)
        assert runtime.scheduler.last_error(DOMAIN.key())
        offline = False
        runtime.test_clock[0] += 180_000
        await runtime._automatic_profiles([binding], presence)
        assert service.versions[path] == "v1"
        status = runtime.scheduler.channel_status(DOMAIN.key())["profile"]
        assert status["lastSuccessAt"] == previous["lastSuccessAt"]
        assert status["lastError"] == runtime.scheduler.last_error(DOMAIN.key()) == (
            "character_profile_unsupported_value" if draft_error else None)
        assert status["status"] == ("error" if draft_error else "success")
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_repaired_draft_stops_export_error_from_masking_selector_outage(tmp_path, config):
    runtime, service, _ = await bound(tmp_path, config)
    path = f"/prototype/chat-sync/characters/{UID}/default-prompt-version"
    offline = False

    async def request(req):
        if offline and req.url.path == path:
            raise httpx.ReadError("offline")
        return await service.request(req)

    try:
        await runtime.profiles.step(UID, manual=True)
        config.data["猫娘"]["Synthetic"]["背景"] = {"unsupported": "unpublished draft"}
        with pytest.raises(ValueError, match="character_profile_unsupported_value"):
            await runtime.profiles.step(UID, manual=True)
        assert runtime.scheduler.last_error(DOMAIN.key()) == "character_profile_unsupported_value"
        del config.data["猫娘"]["Synthetic"]["背景"]
        offline = True
        await runtime.http.aclose()
        runtime.http = httpx.AsyncClient(transport=httpx.MockTransport(request))
        runtime.test_clock[0] += 180_000
        with pytest.raises(ValueError, match="chat_sync_network_unavailable"):
            await runtime.profiles.step(UID, manual=True)
        assert runtime.scheduler.last_error(DOMAIN.key()) == "chat_sync_network_unavailable"
        assert runtime.scheduler.channel_status(DOMAIN.key())["profile"]["lastError"] == (
            "chat_sync_network_unavailable")
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_background_selector_uploads_card_only_intent_without_reading_a_draft(tmp_path, config):
    from tests.unit.test_chat_sync_runtime import select_runtime_current

    runtime, service, _ = await bound(tmp_path, config)
    try:
        await runtime.profiles.step(UID, manual=True)
        service.profile_requests.clear()
        raw = config.data["猫娘"]["Synthetic"]
        raw["_reserved"].update(default_prompt_version="v1", default_prompt_version_pending=True)
        raw["背景"] = "A later unpublished postcard."
        select_runtime_current(runtime, "b" * 32)
        runtime.test_clock[0] += 180_000
        await runtime._automatic_profiles(runtime.state.bindings(), await runtime.session_presence_provider())
        assert service.versions.get(f"/prototype/chat-sync/characters/{UID}/default-prompt-version") == "v1"
        assert "default_prompt_version_pending" not in config.data["猫娘"]["Synthetic"]["_reserved"]
        assert service.profile_requests == []
    finally:
        await runtime.close()
