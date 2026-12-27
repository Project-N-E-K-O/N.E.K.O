"""Local HTTP controls use synthetic roots, never a desktop login or user chat."""

import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from main_routers import chat_sync_router as routes
from services.chat_sync.writer import WriterQuarantined


UID = "a" * 32
OWNER = "00000000-0000-4000-8000-000000000001"


class SyntheticRuntime:
    """Expose route calls without starting services, HTTP clients or databases."""

    def __init__(self):
        """Keep exact IDs observable for binding and deletion assertions."""
        self.calls = []
        self.originals = [{"messageId": "b" * 32, "text": "synthetic"}]
        self.local_reply_records = []
        self.state = SimpleNamespace(binding=lambda _uid: None, bindings=lambda: [])

    async def status(self):
        """Return a bound role and an unrelated stale role to check local projection."""
        return {"serviceUrl": "https://sync.test", "deviceId": "c" * 32, "bindings": [{
            "character_uid": UID, "owner_id": OWNER, "binding_id": "d" * 32, "enabled": 0, "generation": 3,
            "pendingOriginals": 0, "pendingDeletions": 0, "cursor": 0, "hasSealedBatch": False,
            "localOnlyOriginals": 0,
        }]}

    async def request_catchup(self):
        """Represent a local-only wake across all opted-in roles."""
        self.calls.append(("wake",))

    def wake_scheduler(self):
        self.calls.append(("recent-changed",))

    async def history(self, uid):
        """Return known records without invoking the memory server."""
        self.calls.append(("history", uid))
        return list(self.originals)

    async def local_replies(self, uid):
        """Return local-only raw replies separately from canonical sync originals."""
        self.calls.append(("local_replies", uid))
        return list(self.local_reply_records)


@pytest.fixture
def local_client(monkeypatch):
    """Override only runtime and character loading inside the temporary FastAPI app."""
    runtime = SyntheticRuntime()

    async def characters():
        """Represent a saved UID and a display name from a disposable config manager."""
        return {"猫娘": {"Neko": {"_reserved": {"character_uid": UID}}}}

    monkeypatch.setattr(routes, "get_config_manager", lambda: SimpleNamespace(aload_characters=characters))
    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes._runtime] = lambda: runtime
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 12345)) as client:
        yield client, runtime


def test_status_exposes_saved_uid_and_local_pause(local_client):
    """A saved role keeps its UID and owner even when this device is paused."""
    client, _ = local_client
    response = client.get("/api/chat-sync/status")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["characters"] == [{
        "characterSyncId": UID, "displayName": "Neko", "syncEnabled": False, "syncPending": False,
        "binding": {"ownerId": OWNER, "bindingId": "d" * 32, "enabled": False, "generation": 3,
                    "pendingOriginals": 0, "pendingDeletions": 0, "cursor": 0, "hasSealedBatch": False,
                    "localOnlyOriginals": 0,
                    "lastSyncError": None, "channelStatus": None, "writerRecoveryRequired": False, "localMemoryDiagnostics": [], "profile": None},
    }]




@pytest.mark.parametrize('choices,expected', [({}, False), ({UID: False}, False), ({UID: True}, True)])
def test_status_defaults_an_unconfigured_role_to_off(local_client, choices, expected):
    """New and existing roles without a saved choice stay Off until the user opts in."""
    from unittest.mock import AsyncMock
    client, runtime = local_client
    runtime.status = AsyncMock(return_value={'bindings': [], 'syncChoices': choices, 'syncPendingChoices': {}})
    role = client.get('/api/chat-sync/status').json()['characters'][0]
    assert role['syncEnabled'] is expected and role['syncPending'] is False
    assert role['binding'] is None


def test_status_route_carries_local_memory_diagnostics(local_client):
    """The settings page explains a paused long-term sync from this field."""
    from unittest.mock import AsyncMock
    client, runtime = local_client
    state = client.get('/api/chat-sync/status').json()
    runtime.status = AsyncMock(return_value={
        'bindings': [{'character_uid': UID, 'owner_id': OWNER, 'binding_id': 'd' * 32, 'enabled': 1, 'generation': 1,
                      'pendingOriginals': 0, 'pendingDeletions': 0, 'cursor': 0, 'hasSealedBatch': False,
                      'localOnlyOriginals': 0, 'localMemoryDiagnostics': ['long_term_memory_capacity_exceeded']}],
        'syncChoices': {}, 'syncPendingChoices': {},
        'serviceUrl': state['serviceUrl'], 'deviceId': state['deviceId'],
    })
    binding = client.get('/api/chat-sync/status').json()['characters'][0]['binding']
    assert binding['localMemoryDiagnostics'] == ['long_term_memory_capacity_exceeded']


def test_status_route_preserves_independent_channel_outcomes(local_client):
    client, runtime = local_client
    channels = {'pull': {'status': 'success', 'lastSuccessAt': 1000, 'lastError': None},
                'model': {'status': 'error', 'lastSuccessAt': None, 'lastError': 'chat_sync_internal_error'}}
    original_status = runtime.status

    async def status():
        state = await original_status()
        state['bindings'][0]['channelStatus'] = channels
        return state

    runtime.status = status
    result = client.get('/api/chat-sync/status').json()['characters'][0]['binding']
    assert result['channelStatus'] == channels


def test_status_preserves_a_paused_roles_durable_pending_on_choice(local_client):
    """Reopening an editor cannot turn a pending explicit resume into a new Off save."""
    from unittest.mock import AsyncMock
    client, runtime = local_client
    state = client.get('/api/chat-sync/status').json()
    runtime.status = AsyncMock(return_value={
        'bindings': [{'character_uid': UID, 'owner_id': OWNER, 'binding_id': 'd' * 32, 'enabled': 0, 'generation': 3,
                      'pendingOriginals': 0, 'pendingDeletions': 0, 'cursor': 0, 'hasSealedBatch': False,
                      'localOnlyOriginals': 0}],
        'syncChoices': {UID: True}, 'syncPendingChoices': {UID: True},
        'serviceUrl': state['serviceUrl'], 'deviceId': state['deviceId'],
    })
    role = client.get('/api/chat-sync/status').json()['characters'][0]
    assert role['syncEnabled'] and role['syncPending']
    assert role['binding']['enabled'] is False


def test_history_keeps_local_only_replies_outside_canonical_originals(local_client):
    """Passive display can restore local replies without making them sync originals."""
    client, runtime = local_client
    local = {"messageId": "e" * 32, "characterSyncId": UID, "role": "assistant",
             "text": "  synthetic local reply\r\n🙂  ", "originalTime": "1791540000123"}
    runtime.local_reply_records = [local]
    response = client.get(f"/api/chat-sync/characters/{UID}/history")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"characterSyncId": UID, "originals": runtime.originals, "localReplies": [local]}
    assert runtime.calls == [("history", UID), ("local_replies", UID)]
    runtime.calls.clear()
    assert client.get(f"/api/chat-sync/characters/{'f' * 32}/history").status_code == 404
    assert runtime.calls == []


def test_recent_write_hint_is_local_only_content_free_and_does_not_force_catchup(local_client):
    client, runtime = local_client
    path = '/api/chat-sync/recent-changed'
    assert client.post(path).json() == {'scheduled': True}
    assert runtime.calls == [('recent-changed',)]
    assert client.post(path, headers={'Origin': 'https://foreign.test'}).status_code == 403
    assert client.post(path, json={'text': 'private chat'}).status_code == 422
    assert runtime.calls == [('recent-changed',)]


def test_foreground_wake_is_local_only_and_retains_origin_gate(local_client):
    """Foreground cannot pass a foreign origin or expose a bearer in the response."""
    client, runtime = local_client
    result = client.post("/api/chat-sync/wake")
    assert result.status_code == 200 and result.json() == {"scheduled": True}
    assert result.headers["Cache-Control"] == "no-store"
    assert runtime.calls == [("wake",)]
    assert client.post("/api/chat-sync/wake", headers={"Origin": "https://foreign.test"}).status_code == 403
    assert client.post("/api/chat-sync/wake", json={"ownerId": OWNER}).status_code == 422
    assert runtime.calls == [("wake",)]


def test_foreground_wake_io_failure_exposes_only_fixed_error(local_client):
    """Optional local witness/storage faults must not expose a private path."""
    from unittest.mock import AsyncMock
    client, runtime = local_client
    runtime.request_catchup = AsyncMock(side_effect=OSError("private synthetic path"))
    result = client.post("/api/chat-sync/wake")
    assert result.status_code == 503
    assert result.json() == {"detail": "chat_sync_unavailable"}


def test_profile_consent_accepts_only_reviewed_local_hash_and_revision(local_client):
    """The local UI cannot inject raw settings, account IDs or credentials."""
    from unittest.mock import AsyncMock
    client, runtime = local_client
    runtime.profiles = SimpleNamespace(approve=AsyncMock(return_value={"pending": True}))
    base = f"/api/chat-sync/characters/{UID}/profile/approve"
    for extra in ({"ownerId": OWNER}, {"profile": {}}, {"accessToken": "synthetic"}):
        assert client.post(base, json={"localHash": "e" * 64, "revision": 2, **extra}).status_code == 422
    assert client.post(base, json={"localHash": "e" * 64, "revision": True}).status_code == 422
    result = client.post(base, json={"localHash": "e" * 64, "revision": 2})
    assert result.status_code == 200 and result.headers["Cache-Control"] == "no-store"
    runtime.profiles.approve.assert_awaited_once_with(UID, "e" * 64, 2)


def test_remote_choice_keeps_rename_confirmation_and_backpressure_error(local_client):
    """An unresolved/backpressured choice cannot return a successful UI receipt."""
    from unittest.mock import AsyncMock
    client, runtime = local_client
    runtime.profiles = SimpleNamespace(step=AsyncMock(side_effect=ValueError("chat_sync_retry_later")))
    result = client.post(f"/api/chat-sync/characters/{UID}/profile/resolve", json={
        "localHash": "e" * 64, "revision": 2, "choice": "remote", "confirmRename": True})
    assert result.status_code == 503 and result.json()["detail"] == "chat_sync_retry_later"
    runtime.profiles.step.assert_awaited_once_with(UID, manual=True, choose_remote=True,
                                                 local_hash="e" * 64, revision=2, confirm_rename=True)


def test_cloud_discovery_preview_and_explicit_import_do_not_require_existing_local_uid(local_client):
    """The new-character path is explicit, separate from existing-role controls."""
    from unittest.mock import AsyncMock
    client, runtime = local_client
    cloud_uid = "f" * 32
    runtime.profiles = SimpleNamespace(cloud_roles=AsyncMock(return_value={"characters": []}),
                                      preview=AsyncMock(return_value={"profile": None}),
                                      import_role=AsyncMock(return_value={"existing": False}))
    assert client.get("/api/chat-sync/cloud/characters").status_code == 200
    assert client.get(f"/api/chat-sync/cloud/characters/{cloud_uid}/profile").status_code == 200
    runtime.profiles.import_role.assert_not_awaited()
    result = client.post(f"/api/chat-sync/cloud/characters/{cloud_uid}/import", json={"revision": 1, "profileHash": "d" * 64})
    assert result.status_code == 200
    runtime.profiles.import_role.assert_awaited_once_with(cloud_uid, 1, "d" * 64)
    runtime.profiles.import_role.side_effect = OSError("locked snapshot")
    unavailable = client.post(f"/api/chat-sync/cloud/characters/{cloud_uid}/import",
                              json={"revision": 1, "profileHash": "d" * 64})
    assert unavailable.status_code == 503
    assert unavailable.json() == {"detail": "chat_sync_unavailable"}
    assert client.post(f"/api/chat-sync/cloud/characters/{cloud_uid}/import", json={
        "revision": 1, "profileHash": "d" * 64, "profile": {}}).status_code == 422


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.test"}, {"Sec-Fetch-Site": "cross-site"},
    {"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"},
])
def test_cross_origin_local_requests_are_rejected(local_client, headers):
    """Loopback transport alone does not authorize a browser to expose originals."""
    client, runtime = local_client
    response = client.get("/api/chat-sync/status", headers=headers)
    assert response.status_code == 403
    assert response.headers["Cache-Control"] == "no-store"
    assert runtime.calls == []


@pytest.mark.parametrize("suffix,method", [("history", "get"), ("profile/local", "post")])
def test_unknown_local_character_cannot_address_bound_cloud_role(local_client, suffix, method):
    """A path UID must belong to a current saved desktop profile."""
    client, runtime = local_client
    response = getattr(client, method)(f"/api/chat-sync/characters/{'f' * 32}/{suffix}")
    assert response.status_code == 404
    assert runtime.calls == []


def test_writer_recovery_reports_kept_deletions_without_a_separate_approval_route(local_client):
    """Recovery itself keeps earlier local deletions; no later request can send them to the cloud."""
    from unittest.mock import AsyncMock
    client, runtime = local_client
    runtime.recover_writer_role = AsyncMock(return_value={"deletions": {"count": 2}})
    path = f"/api/chat-sync/characters/{UID}/recovery"
    result = client.post(path + "/preview")
    assert result.status_code == 200 and result.headers["Cache-Control"] == "no-store"
    assert result.json() == {"deletions": {"count": 2}}
    runtime.recover_writer_role.assert_awaited_once_with(UID, "Neko")
    response = client.post(path + "/deletions/approve", json={"taskId": "e" * 32})
    assert response.status_code in (404, 405)
    assert not [route.path for route in routes.router.routes if route.path.endswith("/approve") and "/recovery/" in route.path]
    assert client.post(f"/api/chat-sync/characters/{'f' * 32}/recovery/preview").status_code == 404
    assert runtime.recover_writer_role.await_count == 1


@pytest.mark.parametrize('enabled', [True, False])
def test_card_save_choice_is_local_authorized_and_rejects_extra_fields(local_client, enabled):
    from unittest.mock import AsyncMock
    client, runtime = local_client
    runtime.save_character_sync_choice = AsyncMock(return_value={'pending': enabled, 'enabled': enabled})
    path = '/api/chat-sync/characters/' + UID + '/sync-choice'
    response = client.post(path, json={'enabled': enabled})
    assert response.status_code == 200
    runtime.save_character_sync_choice.assert_awaited_once_with(UID, 'Neko', enabled, include_history=False)
    assert client.post(path, json={'enabled': enabled, 'ownerId': OWNER}).status_code == 422
    assert client.post(path, json={'enabled': enabled}, headers={'Origin': 'https://foreign.test'}).status_code == 403
    assert client.post('/api/chat-sync/characters/' + 'b' * 32 + '/sync-choice', json={'enabled': enabled}).status_code == 404
    assert runtime.save_character_sync_choice.await_count == 1


@pytest.mark.parametrize("origin", ["https://untrusted.invalid", "https://sync.project-neko.cn.untrusted.invalid", "http://sync.project-neko.cn"])
def test_browser_cannot_choose_the_oauth_destination(local_client, origin):
    """A supplied origin never reaches the runtime; recovery always uses its built-in service."""
    from unittest.mock import AsyncMock
    client, runtime = local_client
    runtime.recover_writer_role = AsyncMock(return_value={"deletions": None})
    path = f'/api/chat-sync/characters/{UID}/recovery/preview'
    assert client.post(path, json={'serviceUrl': origin}).status_code == 200
    runtime.recover_writer_role.assert_awaited_once_with(UID, "Neko")
    assert runtime.calls == []



def test_status_and_routes_expose_no_account_character_policy(local_client):
    """Synchronization status and routes never depend on an account policy endpoint."""
    client, runtime = local_client
    response = client.get('/api/chat-sync/status')
    assert response.status_code == 200
    assert 'characterPolicy' not in response.json()
    binding = response.json()['characters'][0]['binding']
    assert 'cloudPolicyError' not in binding and 'retired' not in binding
    assert client.get('/api/chat-sync/cloud/character-policy').status_code == 404
    assert client.post('/api/chat-sync/cloud/character-policy', json={}).status_code == 404
    assert client.post('/api/chat-sync/cloud/characters/' + UID + '/delete', json={}).status_code == 404
    assert runtime.calls == []


@pytest.mark.parametrize('path', [
    f'/api/chat-sync/characters/{UID}/model-sync',
    '/api/chat-sync/status',
])
def test_runtime_initialization_reports_writer_quarantine(local_client, monkeypatch, path):
    client, runtime = local_client
    initialize = AsyncMock(side_effect=WriterQuarantined())
    monkeypatch.setattr(routes, 'get_desktop_chat_sync_runtime', initialize)
    client.app.dependency_overrides.pop(routes._runtime)
    response = client.get(path)
    assert response.status_code == 409
    assert response.json() == {'detail': 'chat_sync_writer_recovery_required'}
    assert response.headers['Cache-Control'] == 'no-store'
    initialize.assert_awaited_once()
    assert runtime.calls == []


def test_model_status_preserves_result_without_waking(local_client):
    client, runtime = local_client
    expected = {'conflict': True, 'failed': False}
    runtime.models = SimpleNamespace(status=AsyncMock(return_value=expected))
    response = client.get(f'/api/chat-sync/characters/{UID}/model-sync')
    assert response.status_code == 200 and response.json() == expected
    runtime.models.status.assert_awaited_once_with(UID)
    assert runtime.calls == []


@pytest.mark.parametrize('error,status,code', [
    (WriterQuarantined(), 409, 'chat_sync_writer_recovery_required'),
    (ValueError('chat_sync_login_required'), 401, 'chat_sync_login_required'),
    (ValueError('chat_sync_unavailable'), 503, 'chat_sync_unavailable'),
    (ValueError('chat_sync_network_unavailable'), 503, 'chat_sync_network_unavailable'),
    (ValueError('chat_sync_internal_error'), 503, 'chat_sync_internal_error'),
    (ValueError('chat_sync_character_not_found'), 404, 'chat_sync_character_not_found'),
    (ValueError('private malformed state'), 503, 'chat_sync_unavailable'),
    (json.JSONDecodeError('Expecting value', 'private malformed state', 0), 503, 'chat_sync_unavailable'),
    (OSError('private local path'), 503, 'chat_sync_unavailable'),
    (sqlite3.OperationalError('private database path'), 503, 'chat_sync_unavailable'),
])
def test_model_status_reports_controlled_errors_without_waking(local_client, error, status, code):
    client, runtime = local_client
    runtime.models = SimpleNamespace(status=AsyncMock(side_effect=error))
    response = client.get(f'/api/chat-sync/characters/{UID}/model-sync')
    assert response.status_code == status
    assert response.json() == {'detail': code}
    assert response.headers['Cache-Control'] == 'no-store'
    runtime.models.status.assert_awaited_once_with(UID)
    assert runtime.calls == []


def test_wipe_decision_forwards_only_a_pinned_explicit_choice(local_client):
    client, runtime = local_client
    path = f'/api/chat-sync/characters/{UID}/long-term-memory/wipe-decision'
    answer = {'choice': 'keep', 'bindingId': 'd' * 32, 'generation': 3, 'revision': 7, 'completedAt': 2000}
    runtime.decide_long_term_wipe = AsyncMock(return_value={'accepted': True, 'applied': False})
    for invalid in ({**answer, 'choice': 'later'}, {**answer, 'revision': '7'}, {**answer, 'extra': 1},
                    {'choice': 'keep', 'revision': 7, 'completedAt': 2000}):
        assert client.post(path, json=invalid).status_code == 422
    runtime.decide_long_term_wipe.assert_not_awaited()

    response = client.post(path, json=answer)
    assert response.status_code == 200 and response.json() == {'accepted': True, 'applied': False}
    runtime.decide_long_term_wipe.assert_awaited_once_with(UID, 'keep', 7, 2000, binding_id='d' * 32, generation=3)

    runtime.decide_long_term_wipe = AsyncMock(side_effect=ValueError('long_term_memory_wipe_changed'))
    response = client.post(path, json=answer)
    assert response.status_code == 409 and response.json() == {'detail': 'long_term_memory_wipe_changed'}


@pytest.mark.parametrize('action', [[], {}, None, True, 1, '', 'unknown'])
def test_model_action_rejects_invalid_types_without_resolving(local_client, action):
    client, runtime = local_client
    runtime.models = SimpleNamespace(resolve=AsyncMock())
    response = client.post(f'/api/chat-sync/characters/{UID}/model-sync-action', json={'action': action})
    assert response.status_code == 400
    assert response.json() == {'detail': 'invalid_model_response'}
    runtime.models.resolve.assert_not_awaited()
    assert runtime.calls == []


@pytest.mark.parametrize('action', ['cloud', 'local', 'retry'])
def test_model_action_resolves_valid_choice_once(local_client, action):
    client, runtime = local_client
    runtime.models = SimpleNamespace(resolve=AsyncMock())
    response = client.post(f'/api/chat-sync/characters/{UID}/model-sync-action', json={'action': action})
    assert response.status_code == 200 and response.json() == {'accepted': True}
    runtime.models.resolve.assert_awaited_once_with(UID, action)
    assert runtime.calls == [('recent-changed',)]


@pytest.mark.parametrize('error,status,code', [
    (ValueError('chat_sync_not_enabled'), 409, 'chat_sync_not_enabled'),
    (ValueError('chat_sync_login_required'), 401, 'chat_sync_login_required'),
    (ValueError('chat_sync_session_changed'), 409, 'chat_sync_session_changed'),
    (ValueError('chat_sync_writer_recovery_required'), 409, 'chat_sync_writer_recovery_required'),
    (ValueError('chat_sync_unavailable'), 503, 'chat_sync_unavailable'),
    (OSError('private local path'), 409, 'chat_sync_binding_changed'),
])
def test_model_action_reports_controlled_errors_without_waking(local_client, error, status, code):
    client, runtime = local_client
    runtime.models = SimpleNamespace(resolve=AsyncMock(side_effect=error))
    response = client.post(f'/api/chat-sync/characters/{UID}/model-sync-action', json={'action': 'cloud'})
    assert response.status_code == status
    assert response.json() == {'detail': code}
    assert response.headers['Cache-Control'] == 'no-store'
    runtime.models.resolve.assert_awaited_once_with(UID, 'cloud')
    assert runtime.calls == []


def test_retired_recent_display_does_not_read_chat_history(local_client):
    client, runtime = local_client
    result = client.get(f'/api/chat-sync/characters/{UID}/recent-display')
    assert result.status_code == 404
    assert runtime.calls == []


@pytest.mark.parametrize("failure", ["missing", "corrupt"])
def test_cloud_directory_rejects_fallback_or_corrupt_roster(local_client, monkeypatch, failure):
    client, runtime = local_client
    runtime.profiles = SimpleNamespace(cloud_roles=AsyncMock(return_value={
        "characters": [{"characterSyncId": UID, "displayName": "Cloud"}],
    }))

    async def characters(*, require_authoritative=False, allow_missing_default=True):
        if not require_authoritative or allow_missing_default:
            return {"猫娘": {}}
        if failure == "missing":
            raise FileNotFoundError("missing roster")
        return {"猫娘": {"Synthetic": {"_reserved": {"character_uid": "bad"}}}}

    monkeypatch.setattr(routes, "get_config_manager", lambda: SimpleNamespace(aload_characters=characters))
    response = client.get("/api/chat-sync/cloud/characters")
    assert response.status_code == 503
    assert response.json() == {"detail": "chat_sync_unavailable"}


def test_cloud_characters_does_not_report_unknown_binding_as_unbound(local_client):
    client, runtime = local_client
    runtime.profiles = SimpleNamespace(cloud_roles=AsyncMock(return_value={
        "characters": [{"characterSyncId": "f" * 32, "displayName": "Cloud"}],
    }))

    def fail_read():
        raise sqlite3.OperationalError("locked state")

    runtime.state.bindings = fail_read
    response = client.get("/api/chat-sync/cloud/characters")
    assert response.status_code == 503
    assert response.json() == {"detail": "chat_sync_unavailable"}
    assert response.headers["Cache-Control"] == "no-store"


def test_cloud_characters_annotates_bound_and_locally_deleted_roles(local_client):
    """Cloud directory annotations distinguish bound local roles from tombstoned local-deleted roles."""
    client, runtime = local_client
    deleted_uid = "e" * 32
    unbound_uid = "f" * 32
    runtime.state = SimpleNamespace(
        binding=lambda _uid: None,
        bindings=lambda: [
            {"character_uid": UID, "owner_id": OWNER, "local_deleted_at": None},
            {"character_uid": deleted_uid, "owner_id": OWNER, "local_deleted_at": 1700000000000},
        ],
    )
    runtime.profiles = SimpleNamespace(
        cloud_roles=AsyncMock(return_value={"characters": [
            {"characterSyncId": UID, "displayName": "Neko"},
            {"characterSyncId": deleted_uid, "displayName": "DeletedLocally"},
            {"characterSyncId": unbound_uid, "displayName": "CloudOnly"},
        ]}),
    )
    response = client.get("/api/chat-sync/cloud/characters")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {"characters": [
        {"characterSyncId": UID, "displayName": "Neko", "boundLocally": True, "locallyDeleted": False},
        {"characterSyncId": deleted_uid, "displayName": "DeletedLocally", "boundLocally": False, "locallyDeleted": True},
        {"characterSyncId": unbound_uid, "displayName": "CloudOnly", "boundLocally": False, "locallyDeleted": False},
    ]}


def test_delete_cloud_character_enforces_local_access_uid_format_and_error_mapping(local_client):
    """DELETE /api/chat-sync/cloud/characters/{uid} stays local-only and maps adapter error codes."""
    client, runtime = local_client
    cloud_uid = "f" * 32
    runtime.profiles = SimpleNamespace(
        delete_cloud_role=AsyncMock(return_value={"characterSyncId": cloud_uid, "deleted": True}),
    )
    # Cross-origin request is blocked with 403.
    blocked = client.delete(
        f"/api/chat-sync/cloud/characters/{cloud_uid}",
        headers={"Origin": "https://evil.test"},
    )
    assert blocked.status_code == 403
    assert blocked.headers["Cache-Control"] == "no-store"
    runtime.profiles.delete_cloud_role.assert_not_awaited()

    # Invalid UID format fails fast with 400.
    bad = client.delete("/api/chat-sync/cloud/characters/not-a-hex-uid")
    assert bad.status_code == 400
    assert bad.json() == {"detail": "invalid_chat_sync_character"}
    runtime.profiles.delete_cloud_role.assert_not_awaited()

    # Valid unbound deletion succeeds.
    ok = client.delete(f"/api/chat-sync/cloud/characters/{cloud_uid}")
    assert ok.status_code == 200
    assert ok.headers["Cache-Control"] == "no-store"
    assert ok.json() == {"characterSyncId": cloud_uid, "deleted": True}
    runtime.profiles.delete_cloud_role.assert_awaited_once_with(cloud_uid)

    # Bound deletion rejection maps to 409.
    runtime.profiles.delete_cloud_role = AsyncMock(side_effect=ValueError("chat_sync_delete_bound_forbidden"))
    conflict = client.delete(f"/api/chat-sync/cloud/characters/{UID}")
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": "chat_sync_delete_bound_forbidden"}


def test_installation_recovery_route_works_without_local_characters_and_maps_io_errors(local_client, monkeypatch):
    """POST /api/chat-sync/recovery/preview works with zero local characters and enforces local/body gates."""
    client, runtime = local_client
    runtime.recover_writer_installation = AsyncMock(return_value={"deletions": {"count": 0}})

    async def empty_characters():
        return {"猫娘": {}}

    monkeypatch.setattr(routes, "get_config_manager", lambda: SimpleNamespace(aload_characters=empty_characters))

    # Cross-origin request is rejected with 403.
    blocked = client.post("/api/chat-sync/recovery/preview", headers={"Origin": "https://evil.test"})
    assert blocked.status_code == 403
    assert blocked.headers["Cache-Control"] == "no-store"
    runtime.recover_writer_installation.assert_not_awaited()

    # Unexpected body is rejected with 422.
    bad_body = client.post("/api/chat-sync/recovery/preview", json={"serviceUrl": "https://evil.test"})
    assert bad_body.status_code == 422
    runtime.recover_writer_installation.assert_not_awaited()

    # Empty POST succeeds even when there are no local characters.
    ok = client.post("/api/chat-sync/recovery/preview")
    assert ok.status_code == 200
    assert ok.headers["Cache-Control"] == "no-store"
    assert ok.json() == {"deletions": {"count": 0}}
    runtime.recover_writer_installation.assert_awaited_once_with()

    # Storage errors map to 503 chat_sync_unavailable without leaking paths.
    for exc in (OSError("private witness path"), sqlite3.OperationalError("locked db")):
        runtime.recover_writer_installation = AsyncMock(side_effect=exc)
        err = client.post("/api/chat-sync/recovery/preview")
        assert err.status_code == 503
        assert err.headers["Cache-Control"] == "no-store"
        assert err.json() == {"detail": "chat_sync_unavailable"}


def test_per_character_recovery_route_maps_storage_errors_to_503(local_client):
    """Storage failures on per-character recovery map to 503 chat_sync_unavailable."""
    client, runtime = local_client
    for exc in (OSError("private path"), sqlite3.OperationalError("locked db")):
        runtime.recover_writer_role = AsyncMock(side_effect=exc)
        err = client.post(f"/api/chat-sync/characters/{UID}/recovery/preview")
        assert err.status_code == 503
        assert err.headers["Cache-Control"] == "no-store"
        assert err.json() == {"detail": "chat_sync_unavailable"}
