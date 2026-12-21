"""Upgrade and cross-device consent replay using synthetic chats and disposable bindings."""
import asyncio
import json
import threading
import sqlite3
from contextlib import closing
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2 as httpx
import pytest

from memory.user_profile import USER_PROFILE_RHYTHM_MIN_SAMPLES
from services.chat_sync.profile_sharing import sync_profile_sharing
from tests.chat_sync_writer_fixture import isolated_chat_sync_writer  # noqa: F401
from tests.unit.test_chat_sync_runtime import DOMAIN, OTHER_UID, OWNER, UID, SyntheticService, setup_runtime
from tests.unit.test_shared_user_profile import _make_store, _write_char_json


def old_profile(tmp_path):
    roles = {"猫娘": {"Neko": {"_reserved": {"character_uid": UID}}, "Peer": {}}}
    store = _make_store(tmp_path, characters=roles)
    store._config_manager.app_docs_dir = tmp_path
    _write_char_json(tmp_path, "Neko", "persona.json", {"master": {"facts": [
        {"id": "m1", "text": "I collect paper lighthouses."},
    ]}})
    evidence, _ = store.collect_private_user_evidence()
    profile = store.load_profile()
    profile["identity"] = [{"id": "lighthouses", "text": "Collects paper lighthouses.",
                            "source_keys": evidence[0]["source_keys"]}]
    Path(store.profile_path).write_text(json.dumps(profile))
    return roles, store


async def receipt(roles, runtime, enabled):
    config = SimpleNamespace(aload_characters=AsyncMock(side_effect=lambda: deepcopy(roles)),
                             save_characters=lambda value: roles.update(deepcopy(value)))
    async def commit(save, value):
        save(value)
    request = AsyncMock(return_value={"ownerId": OWNER, "characterSyncId": UID, "enabled": enabled, "revision": 2})
    await sync_profile_sharing(config, runtime.state.binding(UID), request, commit)
    assert request.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('when', ['before-read', 'after-get', 'temporarily-absent', 'removed-during-identity', 'previously-blocked'])
async def test_renamed_contributor_receives_remote_opt_out_in_same_generation(tmp_path, when):
    from services.chat_sync.scheduler import ChatSyncScheduler, PULL_INTERVAL_MS

    roles = {'猫娘': {'Neko': {'_reserved': {'character_uid': UID, 'share_user_profile': True}}}}
    other = {'_reserved': {'character_uid': OTHER_UID, 'share_user_profile': True}}
    config = SimpleNamespace(aload_characters=AsyncMock(side_effect=lambda: deepcopy(roles)),
                             save_characters=lambda value: roles.update(deepcopy(value)))
    runtime, service, _ = setup_runtime(tmp_path)
    try:
        await runtime.configure('https://sync.test')
        grant = await runtime.enable(UID, 'Neko')
        runtime.profiles.adapter = SimpleNamespace(config=config)
        original = roles['猫娘']['Neko']
        reads = []
        service.requests.clear()

        def rename():
            roles['猫娘']['Neko'] = other
            roles['猫娘']['Renamed'] = original

        async def request(method, path, body):
            assert method == 'GET' and path.endswith(f'/{UID}/profile-sharing')
            reads.append(method)
            if when == 'after-get':
                rename()
            return dict(ownerId=OWNER, characterSyncId=UID, enabled=False, revision=2)

        bound_transport = runtime._bound_transport

        async def transport(*args, **kwargs):
            domain, _, commit = await bound_transport(*args, **kwargs)
            if when == 'before-read':
                rename()
            return domain, request, commit

        runtime._bound_transport = transport
        if when == 'temporarily-absent':
            roles['猫娘']['Neko'] = other
            for _ in range(2):
                await runtime._poll_profile_sharing([grant], 'session')
                assert runtime.scheduler.last_error(DOMAIN.key()) == 'chat_sync_retry_later'
                assert not service.requests and not reads
                runtime.test_clock[0] += PULL_INTERVAL_MS + 1
            rename()
        if when == 'removed-during-identity':
            async def disappear(request):
                assert request.url.path == '/v1/chat-sync/identity'
                roles['猫娘']['Neko'] = other

            service.on_request = disappear
            await runtime._poll_profile_sharing([grant], 'session')
            assert len(service.requests) == 1 and not reads
            service.on_request = None
            service.requests.clear()
            rename()
        if when == 'previously-blocked':
            runtime.scheduler.failure(DOMAIN.key(), 'profile_sharing', grant['generation'], 'session',
                                      ValueError('chat_sync_character_not_found'))
            runtime.scheduler = ChatSyncScheduler(runtime.scheduler.path, clock=lambda: runtime.test_clock[0])
            rename()
        runtime.test_clock[0] += PULL_INTERVAL_MS + 1
        await runtime._poll_profile_sharing([grant], 'session')
        assert [r.url.path for r in service.requests] == ['/v1/chat-sync/identity']
        assert reads == ['GET']
        assert roles['猫娘']['Renamed']['_reserved']['share_user_profile'] is False
        assert roles['猫娘']['Neko'] == other
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('interruption', ['pause', 'save-error', 'commit-error'])
async def test_interrupted_reenable_preserves_confirmed_sharing(tmp_path, monkeypatch, interruption):
    from utils.cloudsave_runtime import MaintenanceModeError, ROOT_MODE_MAINTENANCE_READONLY

    roles, store = old_profile(tmp_path)
    runtime, _, _ = setup_runtime(tmp_path)
    saves = []

    async def load_roles():
        snapshot = deepcopy(roles)
        if interruption == 'pause':
            await runtime.pause(UID)
        return snapshot

    def save_roles(snapshot):
        # An independent reader must still see the paused binding while consent is being saved.
        with closing(sqlite3.connect(runtime.state.path)) as reader:
            assert reader.execute('SELECT enabled FROM sync_bindings WHERE character_uid=?', (UID,)).fetchone() == (0,)
        saves.append(snapshot)
        if interruption == 'save-error':
            raise MaintenanceModeError(ROOT_MODE_MAINTENANCE_READONLY, operation='save', target='characters.json')
        (tmp_path / 'characters.json').write_text(json.dumps(snapshot))
        roles.update(deepcopy(snapshot))

    if interruption == 'commit-error':
        connect = runtime.state._connect

        def connect_with_commit_failure():
            conn = connect()
            conn.set_authorizer(lambda op, name, *_: sqlite3.SQLITE_DENY if
                                op == sqlite3.SQLITE_TRANSACTION and name == 'COMMIT' and interruption == 'commit-error' and saves
                                else sqlite3.SQLITE_OK)
            return conn

        monkeypatch.setattr(runtime.state, '_connect', connect_with_commit_failure)

    def visible():
        return 'paper lighthouses' in store.render_for_dialog('en', character_name='Peer', characters_data=roles)

    try:
        await runtime.configure('https://sync.test')
        await runtime.enable(UID, 'Neko')
        await receipt(roles, runtime, True)
        await runtime.pause(UID)
        confirmed = deepcopy(roles)
        assert visible()
        runtime.profiles.adapter = SimpleNamespace(config=SimpleNamespace(
            aload_characters=load_roles, save_characters=save_roles))
        if interruption == 'pause':
            with pytest.raises(ValueError, match='^chat_sync_binding_changed$'):
                await runtime.enable(UID, 'Neko')
        elif interruption == 'commit-error':
            with pytest.raises(sqlite3.DatabaseError):
                await runtime.enable(UID, 'Neko')
        else:
            with pytest.raises(MaintenanceModeError):
                await runtime.enable(UID, 'Neko')
        assert not runtime.state.binding(UID)['enabled']
        assert visible() == (interruption != 'commit-error')
        if interruption == 'commit-error':
            saved = json.loads((tmp_path / 'characters.json').read_text())
            assert saved['猫娘']['Neko']['_reserved']['profile_sharing_receipt']['awaitingFirstRead']
        else:
            assert roles == confirmed
        assert len(saves) == (0 if interruption == 'pause' else 1)

        interruption = None
        assert (await runtime.enable(UID, 'Neko'))['enabled']
        assert not visible()
        await receipt(roles, runtime, True)
        assert visible()
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('recover', [False, True], ids=['pause', 'writer-recovery'])
@pytest.mark.parametrize('failure', ['registration', 'not-sent', 'rejected', 'connect', 'connect-timeout',
                                     'pool-timeout', 'write-timeout', 'lost-response', 'server-error'])
async def test_binding_result_controls_sharing_after_pause_or_recovery(tmp_path, recover, failure):
    from services.chat_sync.recovery import stage_authority
    roles, store = old_profile(tmp_path)
    render = lambda: store.render_for_dialog('en', character_name='Peer', characters_data=roles)
    service = SyntheticService()
    send = service.request
    mode = failure
    posts = []
    registrations = []

    async def before_send():
        if mode == 'not-sent' and registrations:
            raise ValueError('cancelled before binding POST')

    async def request(req):
        if req.method == 'PUT':
            registrations.append(req.url.path)
        if req.method == 'PUT' and mode == 'registration':
            return httpx.Response(503)
        if req.url.path.endswith('/bindings'):
            posts.append(json.loads(req.content)['requestId'])
            assert not render()
            errors = {'connect': httpx.ConnectError, 'connect-timeout': httpx.ConnectTimeout,
                      'pool-timeout': httpx.PoolTimeout, 'write-timeout': httpx.WriteTimeout}
            if mode in errors:
                raise errors[mode]('synthetic transport failure', request=req)
            if mode == 'rejected':
                return httpx.Response(403)
            response = await send(req)
            if mode == 'lost-response':
                raise httpx.ReadError('synthetic response loss', request=req)
            if mode == 'server-error':
                return httpx.Response(502)
            return response
        return await send(req)

    service.request = request
    runtime, _, _ = setup_runtime(tmp_path, service)
    try:
        await runtime.configure('https://sync.test')
        with pytest.raises(ValueError):
            await runtime.enable(UID, 'Neko', before_send=before_send)
        assert bool(posts) == (failure not in ('registration', 'not-sent'))
        assert runtime.state.binding(UID)['binding_id'] is None
        unbound = failure in ('registration', 'not-sent', 'rejected', 'connect', 'connect-timeout', 'pool-timeout')
        assert ('paper lighthouses' in render()) == unbound
        if recover:
            stage_authority(runtime)
        else:
            await runtime.pause(UID)
        assert ('paper lighthouses' in render()) == unbound
        roles['猫娘']['Neko']['_reserved']['share_user_profile'] = False
        assert not render()
        roles['猫娘']['Neko']['_reserved']['share_user_profile'] = True
        # A later offline attempt or denial cannot disprove an earlier delivery.
        mode = 'connect'
        with pytest.raises(ValueError, match='^chat_sync_network_unavailable$'):
            await runtime.enable(UID, 'Neko')
        assert ('paper lighthouses' in render()) == unbound
        mode = 'rejected'
        with pytest.raises(ValueError):
            await runtime.enable(UID, 'Neko')
        assert ('paper lighthouses' in render()) == unbound
        mode = 'success'
        await runtime.enable(UID, 'Neko')
        assert not render()
        await receipt(roles, runtime, True)
        assert 'paper lighthouses' in render()
        if not recover:
            assert len(set(posts)) == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(('in_transport', 'cleanup_fails'), [(False, False), (True, False), (False, True)],
                         ids=['before-send', 'possibly-sent', 'unsent-cleanup-failed'])
async def test_cancelled_binding_retains_only_possible_delivery(tmp_path, monkeypatch, in_transport, cleanup_fails):
    roles, store = old_profile(tmp_path)
    runtime, service, _ = setup_runtime(tmp_path)
    loop = asyncio.get_running_loop()
    reached = asyncio.Event()
    resume = threading.Event()
    recorded = threading.Event()
    posts = []
    original = runtime.state.begin_binding_post

    def begin(*args):
        if not in_transport:
            loop.call_soon_threadsafe(reached.set)
            assert resume.wait(5)
        original(*args)
        recorded.set()

    async def on_request(req):
        if req.url.path.endswith('/bindings'):
            posts.append(req)
            reached.set()
            await asyncio.Event().wait()

    monkeypatch.setattr(runtime.state, 'begin_binding_post', begin)
    if cleanup_fails:
        def fail_cleanup(*_):
            raise sqlite3.OperationalError('cannot update reservation')
        monkeypatch.setattr(runtime.state, 'reject_binding_post', fail_cleanup)
    service.on_request = on_request
    try:
        await runtime.configure('https://sync.test')
        enabling = asyncio.create_task(runtime.enable(UID, 'Neko'))
        await asyncio.wait_for(reached.wait(), 5)
        enabling.cancel()
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await enabling
        assert await asyncio.to_thread(recorded.wait, 5)
        assert bool(posts) == in_transport
        assert (runtime.state.binding(UID)['activation_state'] == 'unbound') == (not in_transport and not cleanup_fails)
        visible = store.render_for_dialog('en', character_name='Peer', characters_data=roles)
        assert ('paper lighthouses' in visible) == (not in_transport and not cleanup_fails)
    finally:
        resume.set()
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('save_fails', [False, True], ids=['saved', 'save-failed'])
async def test_cancelled_activation_finishes_before_a_profile_edit(tmp_path, save_fails):
    from utils.character_memory import character_config_mutation_lock

    runtime, _, _ = setup_runtime(tmp_path)
    path = tmp_path / 'characters.json'
    path.write_text(json.dumps({'猫娘': {'Neko': {'_reserved': {'character_uid': UID}}}}))
    loop = asyncio.get_running_loop()
    saving, editing = asyncio.Event(), asyncio.Event()
    resume, finished = threading.Event(), threading.Event()

    def save_consent(snapshot):
        loop.call_soon_threadsafe(saving.set)
        try:
            assert resume.wait(5)
            if save_fails:
                raise OSError('synthetic save failure')
            path.write_text(json.dumps(snapshot))
        finally:
            finished.set()

    config = SimpleNamespace(aload_characters=AsyncMock(side_effect=lambda: json.loads(path.read_text())),
                             save_characters=save_consent)
    runtime.profiles.adapter = SimpleNamespace(config=config)

    async def edit_profile():
        editing.set()
        async with character_config_mutation_lock:
            snapshot = await config.aload_characters()
            snapshot['主人'] = {'name': 'Changed'}
            path.write_text(json.dumps(snapshot))

    try:
        await runtime.configure('https://sync.test')
        enabling = asyncio.create_task(runtime.enable(UID, 'Neko'))
        await asyncio.wait_for(saving.wait(), 5)
        enabling.cancel('first cancellation')
        await asyncio.sleep(0)
        enabling.cancel('second cancellation')
        await asyncio.sleep(0)
        edit = asyncio.create_task(edit_profile())
        await asyncio.wait_for(editing.wait(), 5)
        edit_was_blocked = not edit.done()
        resume.set()
        with pytest.raises(asyncio.CancelledError, match='first cancellation'):
            await enabling
        await edit
        assert await asyncio.to_thread(finished.wait, 5)
        saved = json.loads(path.read_text())
        assert saved['主人'] == {'name': 'Changed'}
        assert edit_was_blocked
        with closing(sqlite3.connect(runtime.state.path)) as reader:
            enabled, = reader.execute('SELECT enabled FROM sync_bindings WHERE character_uid=?', (UID,)).fetchone()
            assert bool(enabled) == (not save_fails)
        reserved = saved['猫娘']['Neko']['_reserved']
        assert bool(reserved.get('profile_sharing_receipt', {}).get('awaitingFirstRead')) == (not save_fails)
    finally:
        resume.set()
        await runtime.close()


@pytest.mark.parametrize(('generation', 'binding_id', 'old_marker'), [(1, None, None), (1, None, 0), (2, None, None), (2, 'existing', None)])
def test_legacy_binding_history_protects_uncertain_rows_before_and_after_upgrade(tmp_path, generation, binding_id, old_marker):
    from services.chat_sync.runtime import DesktopSyncState
    roles, store = old_profile(tmp_path)
    path = tmp_path / 'chat_sync' / 'state.sqlite3'
    DesktopSyncState(path)  # Keep the installation witness valid while recreating the old table shape.
    with sqlite3.connect(path) as db:
        db.execute('DROP TRIGGER block_pending_delete_activation')
        db.execute('DROP TRIGGER clear_legacy_activation_tombstone')
        for column in ('activation_state', 'activated_once', 'local_deleted_at', 'delete_cleanup_pending'):
            if column in {row[1] for row in db.execute('PRAGMA table_info(sync_bindings)')}:
                db.execute(f'ALTER TABLE sync_bindings DROP COLUMN {column}')
        db.execute('INSERT INTO sync_bindings VALUES (?,?,?,?,0,?)', (UID, OWNER, 'request', binding_id, generation))
        if old_marker is not None:
            db.execute('ALTER TABLE sync_bindings ADD COLUMN activated_once INTEGER')
            db.execute('UPDATE sync_bindings SET activated_once=?', (old_marker,))
    render = lambda: store.render_for_dialog('en', character_name='Peer', characters_data=roles)
    assert not render()
    state = DesktopSyncState(path)
    state.pause(UID)
    with sqlite3.connect(path) as db:
        db.execute('UPDATE sync_bindings SET binding_id=NULL')
    assert not render()


@pytest.mark.asyncio
@pytest.mark.parametrize('recover', [False, True])
async def test_paused_pre_upgrade_contributor_waits_for_first_read(tmp_path, recover):
    roles, store = old_profile(tmp_path)
    runtime, _, _ = setup_runtime(tmp_path)
    render = lambda: store.render_for_dialog("en", character_name="Peer", characters_data=roles)
    try:
        assert "paper lighthouses" in render()  # unbound local character
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Neko")
        assert render() == ""  # still awaiting the first read
        # The original installation paused sync; the other device has since opted out.
        await runtime.pause(UID)
        grant = runtime.state.binding(UID)
        assert not grant["enabled"] and grant["binding_id"]
        if recover:
            # Writer recovery keeps the owner association and clears the obsolete grant.
            with runtime.state._connect() as connection:
                connection.execute("UPDATE sync_bindings SET binding_id=NULL")
        # Peer: "What hobbies have I told you about?"
        before_read = render()
        await receipt(roles, runtime, False)
        assert "paper lighthouses" not in render()  # receiving the remote decision hides it
        assert "paper lighthouses" not in before_read
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("maintenance", ["amaintain_incremental", "amaintain_weekly"])
async def test_first_read_delay_does_not_erase_activity_if_the_role_is_still_shared(tmp_path, maintenance):
    roles, store = old_profile(tmp_path)
    # "Good evening, I am here to fold paper." -> "Welcome back, shall we make another lighthouse?"
    at = datetime(2026, 11, 4, 21).timestamp()
    for i in range(USER_PROFILE_RHYTHM_MIN_SAMPLES):
        assert store.record_user_activity("Neko", at=at + i * 60, op_id=f"evening-folding-{i}")
    render = lambda: store.render_for_proactive_phase2("en", character_name="Peer", now=at + 3600)
    expected = render()
    assert expected and store.load_profile()["activity_rhythm"]["total_samples"] == USER_PROFILE_RHYTHM_MIN_SAMPLES
    runtime, _, _ = setup_runtime(tmp_path)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Neko")
        assert render() == ""
        await getattr(store, maintenance)(now=at + 3600)
        assert render() == ""
        assert store.load_profile()["identity"]
        await receipt(roles, runtime, True)
        assert (store.load_profile()["activity_rhythm"]["total_samples"], render()) == (USER_PROFILE_RHYTHM_MIN_SAMPLES, expected)
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_peer_cannot_retain_details_only_supported_by_the_revoked_role(tmp_path, monkeypatch, legacy):
    roles = {"猫娘": {"Neko": {"_reserved": {"character_uid": UID}}, "Peer": {}}}
    store = _make_store(tmp_path, characters=roles)
    store._config_manager.app_docs_dir = tmp_path
    private = "I build paper lighthouses in my workshop."
    public = "I enjoy working with paper."
    for name, turns in (("Neko", [private]), ("Peer", [public, "I draw maps.", "I ride the train."])):
        _write_char_json(tmp_path, name, "persona.json", {"master": {"facts": [
            {"id": str(i), "text": turn} for i, turn in enumerate(turns)]}})
    evidence, _ = store.collect_private_user_evidence()
    cite = {row["text"]: row["id"] for row in evidence}
    async def synthesize(prompt):
        assert private in prompt and public in prompt
        return [{"op": "add", "section": "identity", "text": "Enjoys paper craft and builds paper lighthouses in a workshop.",
                 "evidence_ids": [cite[private], cite[public]]},
                {"op": "add", "section": "identity", "text": "Enjoys working with paper.",
                 "evidence_ids": [cite[public]]}]
    monkeypatch.setattr(store, "_acall_incremental_model", synthesize)
    assert (await store.amaintain_incremental())["added"] == 2
    if legacy:
        profile = store.load_profile()
        for entry in profile["identity"]:
            entry.pop("source_groups", None)
        Path(store.profile_path).write_text(json.dumps(profile))
    render = lambda: store.render_for_dialog("en", character_name="Peer", characters_data=roles)
    assert "lighthouses" in render()
    runtime, _, _ = setup_runtime(tmp_path)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Neko")
        await receipt(roles, runtime, False)
        assert roles["猫娘"]["Neko"]["_reserved"]["profile_sharing_receipt"]["enabled"] is False
        # Peer: "What do you know about my paper crafts?"
        answer = render()
        assert "Enjoys working with paper." in answer
        assert "lighthouses" not in answer
        await store.amaintain_incremental()
        saved = store.load_profile()
        assert len(saved["identity"]) == 1
        public_keys = next(row["source_keys"] for row in evidence if row["text"] == public)
        assert set(public_keys).isdisjoint(saved["meta"]["processed_source_keys"])
    finally:
        await runtime.close()


def test_capped_legacy_provenance_cannot_hide_the_only_witness_for_a_private_detail(tmp_path):
    _, store = old_profile(tmp_path)
    public_keys = [f"Peer|persona:master|paper-{i}" for i in range(12)]
    private_key = f"uid:{UID}|persona:master|lighthouses"
    cite = {"ev_1": public_keys, "ev_2": [private_key]}
    profile = store.load_profile()
    profile["identity"] = []
    counts = store._apply_ops_to_profile(
        profile, [{"op": "add", "section": "identity", "text": "Builds paper lighthouses.",
                   "evidence_ids": list(cite)}],
        allowed_ops=frozenset({"add"}), evidence_id_to_source_keys=cite, now=1,
    )
    assert counts["added"] == 1
    current = profile["identity"][0]
    assert private_key in current["source_keys"] and len(current["source_keys"]) == 12
    # Old versions filled the cap from the first fact before recording the second one.
    profile["identity"].append({**current, "id": "old", "source_keys": public_keys})
    del profile["identity"][1]["source_groups"]
    profile["meta"]["processed_source_keys"] = public_keys
    filtered, removed = store._filter_profile_by_provenance(
        profile, characters_data={"猫娘": {"Peer": {}}}, active_source_keys=set(public_keys),
        recovering_chars=set(),
    )
    assert removed == 2 and not filtered["identity"]
    assert not filtered["meta"]["processed_source_keys"]


@pytest.mark.asyncio
@pytest.mark.parametrize('detail', ['sharing_revision_conflict', 'sharing_revision_exhausted'])
async def test_opt_out_retries_only_a_stale_consent_revision_after_restart(tmp_path, detail):
    from services.chat_sync.scheduler import ChatSyncScheduler, PULL_INTERVAL_MS

    class RacingService(SyntheticService):
        def __init__(self):
            super().__init__()
            self.head = dict(ownerId=OWNER, characterSyncId=UID, revision=2, enabled=True)
            self.writes = []

        async def request(self, request):
            if not request.url.path.endswith('/profile-sharing'):
                return await super().request(request)
            if request.method == 'PUT':
                mutation = json.loads(request.content)
                self.writes.append(mutation)
                if len(self.writes) == 1:
                    self.head['revision'] += 1
                    return httpx.Response(409, json={'detail': detail})
                assert mutation == {'baseRevision': self.head['revision'], 'enabled': False}
                self.head.update(revision=self.head['revision'] + 1, enabled=False)
            return httpx.Response(200, json=self.head)

    roles = {'猫娘': {'Neko': {'_reserved': {'character_uid': UID, 'share_user_profile': False,
             'profile_sharing_receipt': {'owner': OWNER, 'uid': UID, 'revision': 2, 'enabled': True}}}}}
    config = SimpleNamespace(aload_characters=AsyncMock(side_effect=lambda: deepcopy(roles)),
                             save_characters=lambda value: roles.update(deepcopy(value)))
    runtime, service, _ = setup_runtime(tmp_path, RacingService())
    try:
        await runtime.configure('https://sync.test')
        binding = await runtime.enable(UID, 'Neko')
        runtime.profiles.adapter = SimpleNamespace(config=config)
        async def poll():
            await runtime._poll_profile_sharing([binding], 'session')

        await poll()
        assert service.writes == [{'baseRevision': 2, 'enabled': False}]
        assert roles['猫娘']['Neko']['_reserved']['profile_sharing_receipt']['pendingWrite'] is False
        await poll()
        assert len(service.writes) == 1

        runtime.scheduler = ChatSyncScheduler(runtime.scheduler.path, clock=lambda: runtime.test_clock[0])
        runtime.test_clock[0] += PULL_INTERVAL_MS + 1
        await poll()
        receipt = roles['猫娘']['Neko']['_reserved']['profile_sharing_receipt']
        if detail == 'sharing_revision_conflict':
            assert service.writes[-1] == {'baseRevision': 3, 'enabled': False}
            assert service.head['enabled'] is False and receipt['revision'] == 4
            assert 'pendingWrite' not in receipt
        else:
            assert len(service.writes) == 1 and receipt['pendingWrite'] is False
    finally:
        await runtime.close()
