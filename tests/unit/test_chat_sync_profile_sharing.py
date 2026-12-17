import copy
import json

import pytest

from services.chat_sync.profile_sharing import sync_profile_sharing
from memory.user_profile import is_character_profile_shared


@pytest.mark.asyncio
async def test_mobile_disable_survives_restart_and_desktop_can_explicitly_reenable():
    uid = 'a' * 32
    binding = {'character_uid': uid, 'owner_id': 'owner'}
    data = {'猫娘': {'Cat': {'_reserved': {'character_uid': uid}}}}
    head = {'enabled': False, 'revision': 1, 'characterSyncId': uid, 'ownerId': 'owner'}
    writes = []

    class Config:
        async def aload_characters(self):
            return copy.deepcopy(data)

        def save_characters(self, value):
            data.update(copy.deepcopy(value))

    async def request(method, path, body):
        assert path.endswith(f'/{uid}/profile-sharing')
        if method == 'PUT':
            update = json.loads(body)
            assert body == json.dumps(update, sort_keys=True, separators=(',', ':')).encode()
            assert update['baseRevision'] == head['revision']
            writes.append(update['enabled'])
            head.update(enabled=update['enabled'], revision=head['revision'] + 1)
        return dict(head)

    async def commit(callback, *args):
        callback(*args)

    async def sync():
        await sync_profile_sharing(Config(), binding, request, commit)

    await sync()
    assert not is_character_profile_shared(data, 'Cat') and not writes
    await sync()
    assert not writes
    data['猫娘']['Cat']['_reserved']['share_user_profile'] = True
    assert not is_character_profile_shared(data, 'Cat')
    await sync()
    assert is_character_profile_shared(data, 'Cat') and head['enabled'] and writes == [True]
    head.update(enabled=False, revision=3)
    await sync()
    assert not is_character_profile_shared(data, 'Cat') and writes == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_import_waits_for_first_receipt_before_using_shared_profile(tmp_path, enabled):
    from unittest.mock import AsyncMock, patch
    from types import SimpleNamespace
    from pathlib import Path
    from memory.user_profile import UserProfileStore
    from services.chat_sync import profile_sync

    uid = 'a' * 32
    characters = {'猫娘': {'Peer': {}}}
    config = SimpleNamespace(memory_dir=str(tmp_path), aload_characters=AsyncMock(return_value=characters),
                             save_characters=lambda value: None)
    store = UserProfileStore(config)
    Path(store.profile_path).write_text(json.dumps({'identity': [{'id': 'p', 'text': 'Shared hobby.'}]}))
    profile = {'name': 'Cat', 'nickname': 'Cat', 'fields': [], 'systemPrompt': '', 'persona': None}

    async def commit(operation, *args):
        operation(*args)

    async def request(method, path, body):
        assert method == 'GET'
        return dict(ownerId='owner', characterSyncId=uid, revision=1, enabled=enabled)

    def render():
        return store.render_for_dialog('en', character_name='Cat', characters_data=characters)

    with patch.object(profile_sync._host, 'get_init_one_catgirl', return_value=AsyncMock()), \
            patch('utils.api_config_loader.get_new_character_default_voice_id', return_value=''):
        await profile_sync.DesktopProfileAdapter(config).import_new(uid, profile, commit)
    assert render() == ''
    await sync_profile_sharing(config, dict(owner_id='owner', character_uid=uid), request, commit)
    assert ('Shared hobby.' in render()) is enabled

@pytest.mark.asyncio
@pytest.mark.parametrize('lost_response', [False, True])
async def test_inflight_enable_preserves_newer_opt_out(lost_response):
    uid = 'a' * 32
    head = {'enabled': False, 'revision': 1, 'ownerId': 'owner', 'characterSyncId': uid}
    data = {'猫娘': {'Cat': {'_reserved': {'character_uid': uid, 'share_user_profile': True,
            'profile_sharing_receipt': {'uid': uid, 'owner': 'owner', 'enabled': False, 'revision': 1}}}}}
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    config = SimpleNamespace(aload_characters=AsyncMock(side_effect=lambda: copy.deepcopy(data)), save_characters=data.update)

    async def request(method, path, body):
        if method == 'PUT':
            enabled = json.loads(body)['enabled']
            head.update(enabled=enabled, revision=head['revision'] + 1)
            if enabled:
                data['猫娘']['Cat']['_reserved']['share_user_profile'] = False
                if lost_response:
                    raise ConnectionError('response lost after accepting the change')
        return dict(head)

    async def commit(save, value):
        save(value)

    async def sync():
        await sync_profile_sharing(config, {'owner_id': 'owner', 'character_uid': uid}, request, commit)

    if lost_response:
        with pytest.raises(ConnectionError):
            await sync()
    else:
        await sync()
    assert not is_character_profile_shared(data, 'Cat')
    await sync()
    assert not is_character_profile_shared(data, 'Cat')
    assert not head['enabled'] and head['revision'] == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('staging', [True, False], ids=['pending-write', 'acknowledgement'])
async def test_cancelled_consent_save_cannot_overwrite_a_queued_opt_out(tmp_path, staging):
    import asyncio
    import threading
    from utils.character_memory import character_config_mutation_lock

    uid = 'a' * 32
    reserved = {'character_uid': uid, 'share_user_profile': True}
    if staging:
        reserved['profile_sharing_receipt'] = {'uid': uid, 'owner': 'owner', 'enabled': False, 'revision': 1}
    path = tmp_path / 'characters.json'
    path.write_text(json.dumps({'猫娘': {'Cat': {'_reserved': reserved}}}))
    loop = asyncio.get_running_loop()
    started, finished = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    requests = []

    class Config:
        async def aload_characters(self):
            return json.loads(path.read_text())

        def save_characters(self, characters):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5)
            path.write_text(json.dumps(characters))
            loop.call_soon_threadsafe(finished.set)

    async def request(method, route, body):
        requests.append(method)
        return dict(ownerId='owner', characterSyncId=uid, revision=1, enabled=not staging)

    async def opt_out():
        async with character_config_mutation_lock:
            characters = json.loads(path.read_text())
            characters['猫娘']['Cat']['_reserved']['share_user_profile'] = False
            path.write_text(json.dumps(characters))

    poll = asyncio.create_task(sync_profile_sharing(
        Config(), {'owner_id': 'owner', 'character_uid': uid}, request, asyncio.to_thread))
    await asyncio.wait_for(started.wait(), 5)
    try:
        poll.cancel()
        await asyncio.sleep(0)
        edit = asyncio.create_task(opt_out())
        poll.cancel()
        await asyncio.sleep(0)
        edit_completed_during_save = edit.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await poll
    await edit
    await asyncio.wait_for(finished.wait(), 5)
    assert not json.loads(path.read_text())['猫娘']['Cat']['_reserved']['share_user_profile']
    assert not edit_completed_during_save
    assert requests == ['GET']


@pytest.mark.asyncio
@pytest.mark.parametrize('blocked_method', ['GET', 'PUT'])
async def test_cancelled_sharing_request_keeps_only_the_already_staged_intent(blocked_method):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    uid = 'a' * 32
    receipt = {'uid': uid, 'owner': 'owner', 'enabled': False, 'revision': 1}
    data = {'猫娘': {'Cat': {'_reserved': {'character_uid': uid, 'share_user_profile': True,
                                      'profile_sharing_receipt': receipt}}}}
    config = SimpleNamespace(aload_characters=AsyncMock(side_effect=lambda: copy.deepcopy(data)),
                             save_characters=data.update)
    waiting = asyncio.Event()

    async def request(method, route, body):
        if method == blocked_method:
            waiting.set()
            await asyncio.Future()
        return dict(ownerId='owner', characterSyncId=uid, revision=1, enabled=False)

    poll = asyncio.create_task(sync_profile_sharing(config, {'owner_id': 'owner', 'character_uid': uid},
                                                    request, asyncio.to_thread))
    await asyncio.wait_for(waiting.wait(), 5)
    poll.cancel()
    with pytest.raises(asyncio.CancelledError):
        await poll
    expected = {**receipt, 'pendingWrite': True} if blocked_method == 'PUT' else receipt
    assert data['猫娘']['Cat']['_reserved']['profile_sharing_receipt'] == expected
    assert not is_character_profile_shared(data, 'Cat')
