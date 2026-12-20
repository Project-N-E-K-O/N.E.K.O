"""Live2D binding, renderer admission and verified package transfer."""
import asyncio
from contextlib import closing
import hashlib
import json
import zipfile
import httpx2 as httpx
from PIL import Image
import pytest
from tests.chat_sync_writer_fixture import isolated_chat_sync_writer  # noqa: F401
from tests.unit.test_chat_sync_runtime import BINDING, DOMAIN, OWNER, UID, SyntheticService, setup_runtime
from services.chat_sync.model_protocol import canonical, encode

class ModelService(SyntheticService):
    def __init__(self):
        super().__init__()
        self.model = {"schemaVersion": 1, "model": None}
        self.model_revision = 1

    async def request(self, request):
        if request.url.path == "/v1/chat-sync/models/capabilities":
            return httpx.Response(200, json={"schemaVersion": 1, "modelBinding": 1, "resources": False})
        if request.url.path.endswith("/model-binding"):
            assert request.headers["X-Neko-Chat-Binding"] == BINDING
            return httpx.Response(200, json={"ownerId": OWNER, "characterSyncId": UID, "revision": self.model_revision,
                "record": self.model, "recordHash": hashlib.sha256(encode(self.model)).hexdigest()})
        return await super().request(request)


@pytest.mark.asyncio
async def test_inactive_model_bindings_read_the_current_selection_only_once(tmp_path):
    from unittest.mock import AsyncMock
    runtime, service, _ = setup_runtime(tmp_path)
    runtime.current_character_uid_provider = AsyncMock(return_value=None)
    bindings = [{'enabled': True, 'binding_id': 'c' * 32, 'character_uid': f'{index:032x}'} for index in range(100)]
    try:
        await runtime._automatic_models(bindings, 'synthetic-presence')
        runtime.current_character_uid_provider.assert_awaited_once()
        assert service.requests == []
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_automatic_model_pass_checks_only_the_selected_role_and_catches_up_on_switch(tmp_path):
    from tests.unit.test_chat_sync_runtime import OTHER_UID

    class RolesService(ModelService):
        capabilities = 0

        def __init__(self):
            super().__init__()
            self.heads = []

        async def request(self, request):
            path = request.url.path
            if path.endswith('/models/capabilities'):
                self.capabilities += 1
            if path.endswith('/model-binding'):
                uid = path.split('/')[-2]
                self.heads.append(uid)
                return httpx.Response(200, json={'ownerId': OWNER, 'characterSyncId': uid, 'revision': 1,
                    'record': self.model, 'recordHash': hashlib.sha256(encode(self.model)).hexdigest()})
            body = json.loads(request.content) if request.content else {}
            if path.endswith('/bindings'):
                return httpx.Response(200, json={'ownerId': OWNER, 'characterSyncId': path.split('/')[-2],
                    'deviceId': body['deviceId'], 'bindingId': BINDING})
            if path.split('/')[-1] in (UID, OTHER_UID):
                return httpx.Response(200, json={'ownerId': OWNER, 'characterSyncId': path.split('/')[-1], **body})
            return await super().request(request)

    runtime, service, _ = setup_runtime(tmp_path, RolesService())
    selected = [UID]

    async def current_character():
        return selected[0]

    runtime.current_character_uid_provider = current_character

    class Adapter:
        async def read(self, uid):
            return {'name': uid, 'kind': 'live2d', 'path': '', 'selection': '["live2d",""]'}

    runtime.models.adapter = Adapter()
    try:
        await runtime.configure('https://sync.test')
        await runtime.enable(UID, 'First')
        await runtime.enable(OTHER_UID, 'Second')
        service.requests.clear()
        presence = await runtime.session_presence_provider()
        await runtime._automatic_models(runtime.state.bindings(), presence)
        assert service.capabilities == 1
        assert set(service.heads) == {UID}
        assert sum(request.url.path.endswith('/identity') for request in service.requests) == 1
        selected[0] = OTHER_UID
        await runtime.request_catchup()
        await runtime._automatic_models(runtime.state.bindings(), presence)
        assert service.capabilities == 2
        assert set(service.heads) == {UID, OTHER_UID}
        selected[0] = UID
        await runtime.request_catchup()
        await runtime._automatic_models(runtime.state.bindings(), presence)
        assert service.capabilities == 3
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [
    zipfile.BadZipFile('synthetic private path'),
    Image.DecompressionBombError('synthetic private path'),
    KeyError('synthetic private path'),
], ids=lambda error: type(error).__name__)
async def test_automatic_model_failure_outside_adapter_vocabulary_records_the_retry_gate(tmp_path, capsys, error):
    runtime, service, _ = setup_runtime(tmp_path, ModelService())

    class Adapter:
        failure = error

        async def read(self, _uid):
            if self.failure is not None:
                raise self.failure
            return {'name': 'Synthetic', 'kind': 'live2d', 'path': '', 'selection': '["live2d",""]'}

    adapter = Adapter()
    runtime.models.adapter = adapter
    cleanups = []
    cleanup = runtime.models.cleanup_cache
    runtime.models.cleanup_cache = lambda **kwargs: (cleanups.append(kwargs), cleanup(**kwargs))[1]

    async def current_character():
        return UID

    runtime.current_character_uid_provider = current_character
    key = DOMAIN.key()
    try:
        await runtime.configure('https://sync.test')
        await runtime.enable(UID, 'Synthetic')
        presence = await runtime.session_presence_provider()
        bindings = runtime.state.bindings()
        generation = bindings[0]['generation']
        cleanups.clear()
        capsys.readouterr()
        await runtime._automatic_models(bindings, presence)
        output = capsys.readouterr().out
        assert f'[chat-sync] model_step_unavailable {type(error).__name__}' in output
        assert 'synthetic private path' not in output

        with closing(runtime.scheduler._connect()) as conn:
            task = conn.execute("SELECT * FROM scheduler_tasks WHERE domain=? AND channel='model'", (key,)).fetchone()
        assert (task['failures'], task['blocked_generation']) == (1, generation)
        assert task['last_error'] == 'chat_sync_internal_error'
        assert runtime.scheduler.last_error(key) == 'chat_sync_internal_error'
        # The pass still reaches its own cleanup after the failure.
        assert len(cleanups) >= 2
        # A hint only clears the poll interval: the failure itself keeps the role out.
        runtime.scheduler.request_check(key, 'model')
        assert runtime.scheduler.ready(key, 'model', generation, presence) is False
        # The existing retry control reopens it.
        adapter.failure = None
        runtime.scheduler.retry_model(key)
        await runtime._automatic_models(bindings, presence)
        assert runtime.scheduler.last_error(key) is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_expected_automatic_model_failure_stays_out_of_the_console(tmp_path, capsys):
    runtime, _, _ = setup_runtime(tmp_path, ModelService())

    class Adapter:
        async def read(self, _uid):
            raise ValueError('cloud_model_source_unavailable')

    runtime.models.adapter = Adapter()

    async def current_character():
        return UID

    runtime.current_character_uid_provider = current_character
    try:
        await runtime.configure('https://sync.test')
        await runtime.enable(UID, 'Synthetic')
        presence = await runtime.session_presence_provider()
        capsys.readouterr()
        await runtime._automatic_models(runtime.state.bindings(), presence)
        assert 'model_step_unavailable' not in capsys.readouterr().out
        assert runtime.scheduler.last_error(DOMAIN.key()) == 'chat_sync_internal_error'
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_automatic_model_pass_does_not_swallow_cancellation(tmp_path):
    runtime, _, _ = setup_runtime(tmp_path, ModelService())

    class Adapter:
        async def read(self, _uid):
            raise asyncio.CancelledError()

    runtime.models.adapter = Adapter()

    async def current_character():
        return UID

    runtime.current_character_uid_provider = current_character
    try:
        await runtime.configure('https://sync.test')
        await runtime.enable(UID, 'Synthetic')
        presence = await runtime.session_presence_provider()
        with pytest.raises(asyncio.CancelledError):
            await runtime._automatic_models(runtime.state.bindings(), presence)
        assert runtime.scheduler.last_error(DOMAIN.key()) is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('seen_revision', [1, 3])
async def test_model_binding_waits_for_renderer_and_rejects_a_newer_unbind_race(tmp_path, seen_revision):
    runtime, service, _ = setup_runtime(tmp_path, ModelService())
    class Adapter:
        path = "/user_live2d/original/model.model3.json"
        applied = 0
        async def read(self, _uid):
            return {"name": "Synthetic", "kind": "live2d", "path": self.path, "selection": canonical(["live2d", self.path]).decode()}
        async def apply(self, _uid, expected, path, commit):
            assert expected == (await self.read(_uid))["selection"]
            await commit(setattr, self, "path", path)
            self.applied += 1
            return True
    adapter = Adapter()
    runtime.models.adapter = adapter
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        await runtime.models.step(UID, manual=True)
        status = await runtime.models.status(UID)
        assert adapter.applied == 0 and status["candidate"]["path"] != adapter.path
        if seen_revision > 1:
            state = runtime.models.store.get(DOMAIN.key())
            state['seen_revision'] = seen_revision
            _, _, commit = await runtime._bound_transport(UID)
            await commit(runtime.models.store.put, DOMAIN.key(), state)
        service.model_revision = 2
        if seen_revision > service.model_revision:
            with pytest.raises(ValueError, match='^invalid_model_response$'):
                await runtime.models.finish(UID, status['candidate']['token'], True)
            assert (await runtime.models.status(UID))['candidate'] == status['candidate']
            service.model_revision = seen_revision
        assert await runtime.models.finish(UID, status["candidate"]["token"], True) is False
        assert adapter.applied == 0
        assert not (await runtime.models.status(UID)).get('candidate')
        assert not (await runtime.models.status(UID))['failed']
        assert await runtime.models.finish(UID, status['candidate']['token'], True) is False
        assert adapter.applied == 0
        service.model_revision = 1
        with pytest.raises(ValueError, match='^invalid_model_response$'):
            await runtime.models.step(UID, manual=True)
        assert not (await runtime.models.status(UID)).get('candidate')
        assert runtime.models.store.get(DOMAIN.key())['seen_revision'] == max(2, seen_revision)
        assert adapter.applied == 0
        service.model_revision = max(2, seen_revision)
        await runtime.models.step(UID, manual=True)
        latest = await runtime.models.status(UID)
        assert latest["candidate"]["token"] != status["candidate"]["token"]
        assert await runtime.models.finish(UID, latest["candidate"]["token"], True) is True
        assert adapter.applied == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('changed_record', [False, True])
async def test_model_confirmation_matches_the_cloud_record_before_applying(tmp_path, changed_record):
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    runtime, service, _ = setup_runtime(tmp_path, ModelService())
    adapter = SimpleNamespace(
        read=AsyncMock(return_value={'name': 'Synthetic', 'kind': 'live2d', 'path': '/original', 'selection': 'original'}),
        apply=AsyncMock(return_value=True),
    )
    runtime.models.adapter = adapter
    try:
        await runtime.configure('https://sync.test')
        await runtime.enable(UID, 'Synthetic')
        await runtime.models.step(UID, manual=True)
        before = runtime.models.store.get(DOMAIN.key())
        candidate = (await runtime.models.status(UID))['candidate']
        if changed_record:
            fixture = json.loads((Path(__file__).parents[1] / 'fixtures/cloud_model_v1.json').read_text(encoding='utf-8'))
            service.model = next(item['record'] for item in fixture['valid'] if item['name'] == 'complete_model')
            with pytest.raises(ValueError, match='^invalid_model_response$'):
                await runtime.models.finish(UID, candidate['token'], True)
            adapter.apply.assert_not_awaited()
            assert runtime.models.store.get(DOMAIN.key()) == before
        service.model = dict(reversed(list(before['candidate']['record'].items())))
        assert await runtime.models.finish(UID, candidate['token'], True) is True
        adapter.apply.assert_awaited_once()
        saved = runtime.models.store.get(DOMAIN.key())
        assert saved['remote'] == before['candidate']['record']
        assert saved['revision'] == service.model_revision
        assert 'candidate' not in saved and 'failed' not in saved
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_default_model_candidate_loads_from_the_actual_static_route(tmp_path):
    from urllib.parse import urljoin
    from app.main_server.web_app import app

    runtime, _, _ = setup_runtime(tmp_path, ModelService())

    class Adapter:
        path = '/user_live2d/current/model.model3.json'

        async def read(self, _uid):
            return {'name': 'Synthetic', 'kind': 'live2d', 'path': self.path,
                    'selection': canonical(['live2d', self.path]).decode()}

        async def apply(self, _uid, expected, path, commit):
            assert expected == (await self.read(_uid))['selection']
            await commit(setattr, self, 'path', path)
            return True

    adapter = Adapter()
    runtime.models.adapter = adapter
    try:
        await runtime.configure('https://sync.test')
        await runtime.enable(UID, 'Synthetic')
        await runtime.models.step(UID, manual=True)
        candidate = (await runtime.models.status(UID))['candidate']
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1:48911/') as client:
            response = await client.get(candidate['path'])
            assert response.status_code == 200
            moc = await client.get(urljoin(str(response.url), response.json()['FileReferences']['Moc']))
            assert moc.status_code == 200 and moc.content.startswith(b'MOC3')
        assert await runtime.models.finish(UID, candidate['token'], True) is True
        assert adapter.path == candidate['path']
        await runtime.models.step(UID, manual=True)
        assert not (await runtime.models.status(UID)).get('candidate')
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_model_download_failure_exposes_a_durable_manual_retry(tmp_path, monkeypatch):
    from pathlib import Path
    service = ModelService()
    fixture = json.loads((Path(__file__).parents[1] / "fixtures/cloud_model_v1.json").read_text(encoding='utf-8'))
    service.model = next(item["record"] for item in fixture["valid"] if item["name"] == "complete_model")
    runtime, _, _ = setup_runtime(tmp_path, service)
    class Adapter:
        async def read(self, _uid):
            return {"name": "Synthetic", "kind": "live2d", "path": "/original", "selection": "original"}
    async def unavailable(*_args):
        raise OSError("cloud_model_download_unavailable")
    runtime.models.adapter = Adapter()
    monkeypatch.setattr(runtime.models, "download", unavailable)
    try:
        await runtime.configure("https://sync.test")
        await runtime.enable(UID, "Synthetic")
        with pytest.raises(OSError, match="cloud_model_download_unavailable"):
            await runtime.models.step(UID, manual=True)
        assert (await runtime.models.status(UID))["failed"] is True
        await runtime.models.resolve(UID, "retry")
        assert (await runtime.models.status(UID))["failed"] is False
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['network', 'hash', 'oversize', 'short', 'guard', 'cancel', 'commit-guard', 'http'])
async def test_model_download_failures_remove_only_their_own_partial_file(tmp_path, monkeypatch, failure):
    import asyncio
    from types import SimpleNamespace
    from services.chat_sync.model_sync import DesktopModelSync

    raw = b'accepted model package'
    package = {'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(),
               'resource': {'url': 'https://cdn.example/model.zip'}}
    directory = tmp_path / 'model-packages'
    directory.mkdir()
    other = directory / 'other-flight.part'
    other.write_bytes(b'owned by a different download')
    target = directory / (package['sha256'] + '.zip')
    target.write_bytes(b'previous cached bytes')

    class Response:
        status_code = 503 if failure == 'http' else 200
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_args):
            pass
        async def aiter_raw(self):
            yield raw[:1]
            if failure == 'network':
                raise httpx.ReadError('synthetic disconnect')
            yield {'hash': b'x' * (len(raw) - 1), 'oversize': raw,
                   'short': b''}.get(failure, raw[1:])

    class Client:
        def __init__(self, **_kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_args):
            pass
        def stream(self, *_args):
            return Response()

    guard_calls = 0
    async def guard():
        nonlocal guard_calls
        guard_calls += 1
        if failure == 'cancel' and guard_calls == 2:
            raise asyncio.CancelledError()
        if failure == 'guard':
            raise ValueError('chat_sync_binding_changed')
        if failure == 'commit-guard' and guard_calls == 3:
            raise ValueError('chat_sync_binding_changed')

    monkeypatch.setattr(httpx, 'AsyncClient', Client)
    sync = SimpleNamespace(store=SimpleNamespace(path=tmp_path / 'profiles.sqlite3'))
    error = asyncio.CancelledError if failure == 'cancel' else OSError if failure == 'http' else ValueError
    for _ in range(2):
        guard_calls = 0
        with pytest.raises(error):
            await DesktopModelSync.download(sync, DOMAIN, None, package, guard)
        assert list(directory.glob('*.part')) == [other]
        assert other.read_bytes() == b'owned by a different download'
        assert target.read_bytes() == b'previous cached bytes'


@pytest.mark.asyncio
async def test_model_download_publishes_verified_bytes_and_reuses_cache(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from services.chat_sync.model_sync import DesktopModelSync

    raw = b'accepted model package'
    package = {'size': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(),
               'resource': {'url': 'https://cdn.example/model.zip'}}
    requests = []
    async def respond(request):
        requests.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(raw))
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **_kwargs: client)
    async def guard():
        pass
    sync = SimpleNamespace(store=SimpleNamespace(path=tmp_path / 'profiles.sqlite3'))
    path = await DesktopModelSync.download(sync, DOMAIN, None, package, guard)
    assert path.read_bytes() == raw
    assert list(path.parent.glob('*.part')) == []
    assert await DesktopModelSync.download(sync, DOMAIN, None, package, guard) == path
    assert len(requests) == 1 and requests[0].headers.get('Authorization') is None


class PublishingModelService(ModelService):
    """Keep real request envelopes, CAS and immutable-operation receipts."""

    def __init__(self):
        super().__init__()
        self.operations = {}
        self.puts = []
        self.resources = []
        self.hook = None
        self.ready = True
        self.lose_ack = False

    async def request(self, request):
        path = request.url.path
        if path.endswith('/model-binding') or '/resources' in path:
            assert request.headers['X-Neko-Chat-Binding'] == BINDING
            if self.hook:
                await self.hook(request)
        if path == '/v1/chat-sync/models/capabilities':
            return httpx.Response(200, json={'schemaVersion': 1, 'modelBinding': 1, 'resources': True})
        if path.endswith('/model-binding') and request.method == 'PUT':
            body = json.loads(request.content)
            self.puts.append(body)
            receipt = self.operations.get(body['operationId'])
            if receipt is None:
                if body['baseRevision'] != self.model_revision:
                    return httpx.Response(409, json={'detail': 'conflict'})
                self.model_revision += 1
                self.model = body['record']
                receipt = {'ownerId': OWNER, 'characterSyncId': UID, 'operationId': body['operationId'],
                           'revision': self.model_revision, 'recordHash': hashlib.sha256(encode(self.model)).hexdigest()}
                self.operations[body['operationId']] = receipt
            if self.lose_ack:
                self.lose_ack = False
                raise httpx.ReadError('synthetic lost receipt')
            return httpx.Response(200, json=receipt)
        if path.endswith('/resources'):
            body = json.loads(request.content)
            self.resources.append(body)
            return httpx.Response(200, json={'resourceId': body['resourceId'], 'ready': self.ready,
                'upload': {'url': 'https://oss.example/model.zip', 'method': 'PUT', 'headers': {}}})
        if path.endswith('/complete'):
            return httpx.Response(200, json={'resourceId': path.split('/')[-2], 'ready': True})
        return await super().request(request)


async def pending_model_runtime(tmp_path, *, uploaded=False, large=False):
    from pathlib import Path
    from services.chat_sync.model_package import package_model

    class Adapter:
        path = '/B.model3.json'
        kind = 'live2d'

        async def read(self, _uid):
            return {'name': 'Synthetic', 'kind': self.kind, 'path': self.path,
                    'selection': canonical([self.kind, self.path]).decode()}

        def source(self, path):
            return tmp_path / path[1:] / Path(path).name

    adapter = Adapter()
    for name in ('A', 'B', 'C', 'D'):
        source = adapter.source('/' + name + '.model3.json')
        source.parent.mkdir()
        source.write_text('{"Version":3,"FileReferences":{"Moc":"model.moc3","Textures":[]}}')
        raw = b'MOC3' + name.encode()
        if large and name == 'B':
            import random
            raw += random.Random(0).randbytes(150_000)
        (source.parent / 'model.moc3').write_bytes(raw)
    runtime, service, _ = setup_runtime(tmp_path, PublishingModelService())
    runtime.models.adapter = adapter
    await runtime.configure('https://sync.test')
    await runtime.enable(UID, 'Synthetic')
    record, file = package_model(adapter.source(adapter.path), tmp_path / 'pending-packages')
    pending = {'operationId': 'e' * 32, 'baseRevision': 1, 'record': record, 'file': file,
               'selection': '["live2d","/B.model3.json"]', 'uploaded': uploaded}
    _, _, commit = await runtime._bound_transport(UID)
    await commit(runtime.models.store.put, DOMAIN.key(), {'revision': 1, 'selection': '["live2d","/A.model3.json"]',
                 'remote': service.model, 'pending': pending})
    return runtime, service, adapter, pending


@pytest.mark.asyncio
async def test_unaccepted_model_binding_reports_pending_until_the_cloud_receipt_arrives(tmp_path):
    runtime, service, _, pending = await pending_model_runtime(tmp_path, uploaded=True)
    not_ready = [True]

    async def observed(request):
        if not_ready[0] and request.url.path.endswith('/model-binding') and request.method == 'PUT':
            return httpx.Response(409, json={'detail': 'media_resource_not_ready'})
        return await service.request(request)

    await runtime.http.aclose()
    runtime.http = httpx.AsyncClient(transport=httpx.MockTransport(observed))
    try:
        presence = await runtime.session_presence_provider()
        bindings = runtime.state.bindings()
        await runtime._automatic_models(bindings, presence)
        assert runtime.models.store.get(DOMAIN.key())['pending']['uploaded'] is False
        assert await runtime.models.status(UID) == {'pending': True, 'conflict': False, 'failed': False}
        assert runtime.scheduler.channel_status(DOMAIN.key())['model'] == {
            'status': 'waiting', 'lastSuccessAt': None, 'lastError': None,
        }
        not_ready[0] = False
        from services.chat_sync.scheduler import PULL_INTERVAL_MS
        runtime.test_clock[0] += PULL_INTERVAL_MS
        await runtime._automatic_models(bindings, presence)
        assert not (await runtime.models.status(UID)).get('pending')
        assert runtime.scheduler.channel_status(DOMAIN.key())['model']['status'] == 'success'
        assert service.puts[-1]['operationId'] == pending['operationId']
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('endpoint', ['capabilities', 'binding'])
@pytest.mark.parametrize('work', ['upload', 'candidate', 'revision', 'failed', 'error', 'selection', 'none'])
async def test_legacy_model_404_fallback_preserves_unconfirmed_work(tmp_path, endpoint, work):
    paths = []

    runtime, service, adapter, _ = await pending_model_runtime(tmp_path, uploaded=True)
    state = runtime.models.store.get(DOMAIN.key())
    if work != 'selection':
        state['selection'] = (await adapter.read(UID))['selection']
    if work != 'upload':
        state.pop('pending')
    if work in {'candidate', 'revision', 'failed'}:
        state['seen_revision'] = state['revision'] + 1
    if work == 'candidate':
        state['candidate'] = {'token': 'f' * 32, 'revision': state['seen_revision'], 'record': state['remote'],
                              'expected': state['selection'], 'path': '/user_live2d/cloud-sync/candidate/model.model3.json'}
    if work == 'failed':
        state['failed'] = state['seen_revision']
    if work == 'error':
        state['error'] = True
    runtime.models.store.put(DOMAIN.key(), state)

    async def observed(request):
        suffix = '/models/capabilities' if endpoint == 'capabilities' else '/model-binding'
        if request.url.path.endswith(suffix):
            paths.append(str(request.url))
            return httpx.Response(404, json={'detail': 'Not Found'})
        return await service.request(request)

    await runtime.http.aclose()
    runtime.http = httpx.AsyncClient(transport=httpx.MockTransport(observed))
    try:
        await runtime._automatic_models(runtime.state.bindings(), await runtime.session_presence_provider())
        assert runtime.models.store.get(DOMAIN.key()) == state
        status = runtime.scheduler.channel_status(DOMAIN.key())['model']
        assert status['lastError'] is None
        assert status['status'] == ('success' if work == 'none' else 'waiting')
        assert (status['lastSuccessAt'] is not None) is (work == 'none')
        assert len(paths) == 1
        if endpoint == 'binding' and work == 'none':
            assert 'metadataOnly=true' in paths[0]
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_model_completion_waits_for_local_selection_changed_after_receipt(tmp_path):
    runtime, service, adapter, _ = await pending_model_runtime(tmp_path, uploaded=True)

    async def change_selection(request):
        if request.url.path.endswith('/model-binding') and request.method == 'PUT' and not service.puts:
            adapter.path = '/C.model3.json'

    service.hook = change_selection
    try:
        presence = await runtime.session_presence_provider()
        bindings = runtime.state.bindings()
        await runtime._automatic_models(bindings, presence)
        assert len(service.puts) == 1
        assert runtime.models.store.get(DOMAIN.key())['selection'] != (await adapter.read(UID))['selection']
        assert runtime.scheduler.channel_status(DOMAIN.key())['model'] == {
            'status': 'waiting', 'lastSuccessAt': None, 'lastError': None,
        }
        await runtime._automatic_models(bindings, presence)
        assert len(service.puts) == 2
        assert runtime.models.store.get(DOMAIN.key())['selection'] == (await adapter.read(UID))['selection']
        assert runtime.scheduler.channel_status(DOMAIN.key())['model']['status'] == 'success'
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['database', 'io', 'invalid_state', 'invalid_shape'])
async def test_legacy_model_read_failure_records_error_and_still_cleans_cache(tmp_path, monkeypatch, failure):
    import sqlite3
    from unittest.mock import AsyncMock, Mock
    from services.chat_sync.runtime import ChatSyncServiceError

    runtime, _, _, pending = await pending_model_runtime(tmp_path, uploaded=True)
    read_state = runtime.models.store.get
    error = {'database': sqlite3.OperationalError, 'io': OSError, 'invalid_state': ValueError}.get(failure)
    cleanup = Mock(wraps=runtime.models.cleanup_cache)
    monkeypatch.setattr(runtime.models, 'step', AsyncMock(side_effect=ChatSyncServiceError(404)))
    unreadable = Mock(side_effect=error('private storage details')) if error else Mock(return_value=['private invalid state'])
    monkeypatch.setattr(runtime.models.store, 'get', unreadable)
    monkeypatch.setattr(runtime.models, 'cleanup_cache', cleanup)
    try:
        await runtime._automatic_models(runtime.state.bindings(), await runtime.session_presence_provider())
        state = runtime.scheduler.channel_status(DOMAIN.key())['model']
        assert state == {'status': 'error', 'lastSuccessAt': None,
                         'lastError': 'chat_sync_unavailable' if failure == 'io' else 'chat_sync_internal_error'}
        assert read_state(DOMAIN.key())['pending']['operationId'] == pending['operationId']
        cleanup.assert_called_once_with()
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('outcome', ['apply', 'retry', 'retry_inactive'])
async def test_automatic_model_completion_waits_for_renderer_admission_and_retry(tmp_path, outcome):
    from tests.unit.test_chat_sync_runtime import OTHER_UID
    from services.chat_sync.scheduler import PULL_INTERVAL_MS

    runtime, _, _ = setup_runtime(tmp_path, ModelService())
    selected = [UID]

    async def current_character():
        return selected[0]

    class Adapter:
        path = '/user_live2d/original/model.model3.json'

        async def read(self, _uid):
            return {'name': 'Synthetic', 'kind': 'live2d', 'path': self.path,
                    'selection': canonical(['live2d', self.path]).decode()}

        async def apply(self, _uid, expected, path, commit):
            assert expected == (await self.read(_uid))['selection']
            await commit(setattr, self, 'path', path)
            return True

    runtime.current_character_uid_provider = current_character
    runtime.models.adapter = Adapter()
    try:
        await runtime.configure('https://sync.test')
        await runtime.enable(UID, 'Synthetic')
        presence = await runtime.session_presence_provider()
        bindings = runtime.state.bindings()
        await runtime._automatic_models(bindings, presence)
        candidate = (await runtime.models.status(UID))['candidate']
        assert runtime.scheduler.channel_status(DOMAIN.key())['model'] == {
            'status': 'waiting', 'lastSuccessAt': None, 'lastError': None,
        }
        if outcome != 'apply':
            assert await runtime.models.finish(UID, candidate['token'], False) is False
            runtime.test_clock[0] += PULL_INTERVAL_MS
            await runtime._automatic_models(bindings, presence)
            assert runtime.scheduler.channel_status(DOMAIN.key())['model']['status'] == 'waiting'
            # Earlier versions could persist a transport receipt before admission.
            runtime.scheduler.success(DOMAIN.key(), 'model')
            if outcome == 'retry_inactive':
                selected[0] = OTHER_UID
            await runtime.models.resolve(UID, 'retry')
            assert (await runtime.models.status(UID)) == {'conflict': False, 'failed': False}
            assert runtime.scheduler.channel_status(DOMAIN.key())['model'] == {
                'status': 'waiting', 'lastSuccessAt': None, 'lastError': None,
            }
            if outcome == 'retry_inactive':
                await runtime._automatic_models(bindings, presence)
                assert runtime.scheduler.channel_status(DOMAIN.key())['model']['lastSuccessAt'] is None
                selected[0] = UID
            await runtime._automatic_models(bindings, presence)
            candidate = (await runtime.models.status(UID))['candidate']
            assert runtime.scheduler.channel_status(DOMAIN.key())['model']['status'] == 'waiting'
        assert await runtime.models.finish(UID, candidate['token'], True) is True
        runtime.test_clock[0] += PULL_INTERVAL_MS
        await runtime._automatic_models(bindings, presence)
        assert runtime.scheduler.channel_status(DOMAIN.key())['model'] == {
            'status': 'success', 'lastSuccessAt': runtime.test_clock[0], 'lastError': None,
        }
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_cloud_choice_retries_the_same_revision_after_a_renderer_failure(tmp_path):
    runtime, service, adapter, _ = await pending_model_runtime(tmp_path, uploaded=True)
    try:
        await runtime.models.step(UID, manual=True)
        service.model = {'schemaVersion': 1, 'model': None}
        service.model_revision += 1
        await runtime.models.step(UID, manual=True)
        first = (await runtime.models.status(UID))['candidate']
        assert not await runtime.models.finish(UID, first['token'], False)
        adapter.path = '/C.model3.json'
        await runtime.models.step(UID, manual=True)
        assert (await runtime.models.status(UID))['conflict']
        await runtime.models.resolve(UID, 'cloud')
        await runtime.models.step(UID, manual=True)
        candidate = (await runtime.models.status(UID))['candidate']
        assert candidate['token'] != first['token']
        state = runtime.models.store.get(DOMAIN.key())
        assert state['candidate']['revision'] == service.model_revision
        assert 'failed' not in state and 'conflict' not in state
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_newer_local_model_confirmation_supersedes_old_renderer_failure(tmp_path):
    from services.chat_sync.scheduler import PULL_INTERVAL_MS

    runtime, service, adapter, _ = await pending_model_runtime(tmp_path, uploaded=True)
    try:
        await runtime.models.step(UID)
        service.model = {'schemaVersion': 1, 'model': None}
        service.model_revision += 1
        presence = await runtime.session_presence_provider()
        bindings = runtime.state.bindings()
        await runtime._automatic_models(bindings, presence)
        candidate = (await runtime.models.status(UID))['candidate']
        assert not await runtime.models.finish(UID, candidate['token'], False)
        failed_revision = service.model_revision
        adapter.path = '/C.model3.json'
        runtime.test_clock[0] += PULL_INTERVAL_MS
        await runtime._automatic_models(bindings, presence)
        assert (await runtime.models.status(UID)) == {'conflict': True, 'failed': True}
        assert runtime.scheduler.channel_status(DOMAIN.key())['model']['status'] == 'waiting'
        await runtime.models.resolve(UID, 'local')
        await runtime._automatic_models(bindings, presence)
        assert service.model_revision > failed_revision
        for _ in range(2):
            assert runtime.models.store.get(DOMAIN.key())['revision'] == service.model_revision
            assert runtime.scheduler.channel_status(DOMAIN.key())['model']['status'] == 'success'
            assert await runtime.models.status(UID) == {'conflict': False, 'failed': False}
            runtime.test_clock[0] += PULL_INTERVAL_MS
            await runtime._automatic_models(bindings, presence)
        assert len(service.puts) == 2
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_metadata_revision_survives_a_failed_full_record_read(tmp_path):
    runtime, service, _, _ = await pending_model_runtime(tmp_path, uploaded=True)
    try:
        await runtime.models.step(UID)
        service.model_revision = 3
        offline = True
        async def observed(request):
            if request.url.path.endswith('/model-binding') and not request.url.params.get('metadataOnly') and offline:
                raise httpx.ConnectError('synthetic transport loss', request=request)
            return await service.request(request)
        await runtime.http.aclose()
        runtime.http = httpx.AsyncClient(transport=httpx.MockTransport(observed))
        with pytest.raises(ValueError, match='^chat_sync_network_unavailable$'):
            await runtime.models.step(UID)
        assert runtime.models.store.get(DOMAIN.key())['seen_revision'] == 3
        offline = False
        service.model_revision = 2
        with pytest.raises(ValueError, match='^invalid_model_response$'):
            await runtime.models.step(UID)
        assert runtime.models.store.get(DOMAIN.key())['revision'] == 2
        assert len(service.puts) == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_existing_model_conflict_retains_each_new_cloud_revision(tmp_path):
    runtime, service, adapter, _ = await pending_model_runtime(tmp_path, uploaded=True)
    try:
        await runtime.models.step(UID)
        adapter.kind, adapter.path = 'vrm', ''
        service.model_revision = 3
        service.model = {'schemaVersion': 1, 'model': None}
        await runtime.models.step(UID)
        assert runtime.models.store.get(DOMAIN.key())['conflict']['revision'] == 3
        service.model_revision = 4
        await runtime.models.step(UID)
        await runtime.models.resolve(UID, 'cloud')
        service.model_revision = 3
        with pytest.raises(ValueError, match='^invalid_model_response$'):
            await runtime.models.step(UID)
        assert runtime.models.store.get(DOMAIN.key())['seen_revision'] == 4
        service.model_revision = 4
        await runtime.models.step(UID)
        assert (await runtime.models.status(UID)).get('candidate')
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['vrm', 'live3d', 'pngtuber'])
async def test_keeping_a_non_live2d_model_keeps_its_cloud_checkpoint_consistent(tmp_path, kind):
    runtime, service, adapter, _ = await pending_model_runtime(tmp_path, uploaded=True)
    try:
        await runtime.models.step(UID)
        adapter.kind, adapter.path = kind, ''
        service.model_revision = 3
        service.model = {'schemaVersion': 1, 'model': None}
        await runtime.models.step(UID)
        await runtime.models.resolve(UID, 'local')
        for _ in range(3):
            await runtime.models.step(UID)
        state = runtime.models.store.get(DOMAIN.key())
        assert state['revision'] == 3 and state['remote'] == service.model
        assert state['selection'] == canonical([kind, '']).decode()
        assert await runtime.models.status(UID) == {'conflict': False, 'failed': False}
        assert adapter.kind == kind and adapter.path == ''
        assert len(service.puts) == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['advance', 'rollback', 'content', 'unchanged'])
async def test_model_installation_rechecks_and_retains_the_cloud_checkpoint(tmp_path, monkeypatch, change):
    from pathlib import Path
    from types import SimpleNamespace

    runtime, service, adapter, pending = await pending_model_runtime(tmp_path, uploaded=True)
    adapter.config = SimpleNamespace(live2d_dir=tmp_path / 'installed')
    async def download(_domain, _request, _package, guard):
        await guard()
        if change == 'advance':
            service.model_revision = 4
        elif change == 'rollback':
            service.model_revision = 2
        elif change == 'content':
            service.model = {'schemaVersion': 1, 'model': None}
        return Path(pending['file']['path'])
    try:
        await runtime.models.step(UID)
        service.model_revision = 3
        monkeypatch.setattr(runtime.models, 'download', download)
        if change in ('rollback', 'content'):
            with pytest.raises(ValueError, match='^invalid_model_response$'):
                await runtime.models.step(UID)
        else:
            await runtime.models.step(UID)
        state = runtime.models.store.get(DOMAIN.key())
        assert state['seen_revision'] == (4 if change == 'advance' else 3)
        assert bool(state.get('candidate')) is (change == 'unchanged')
        assert state['revision'] == 2 and len(service.puts) == 1
        if change == 'advance':
            service.model_revision = 3
            with pytest.raises(ValueError, match='^invalid_model_response$'):
                await runtime.models.step(UID)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_oss_transport_failure_uses_bounded_retry_without_the_idle_model_poll(tmp_path, monkeypatch):
    from contextlib import closing
    from services.chat_sync.writer import store_connection
    runtime, service, _, _ = await pending_model_runtime(tmp_path)
    service.ready = False

    async def disconnected(request):
        raise httpx.ConnectError('synthetic transport loss', request=request)

    client_type = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client_type(transport=httpx.MockTransport(disconnected), **kwargs))
    try:
        presence = await runtime.session_presence_provider()
        for attempt in range(1, 11):
            await runtime._automatic_models(runtime.state.bindings(), presence)
            with closing(store_connection(runtime.scheduler.path)) as connection:
                retry, due = connection.execute("SELECT retry_at,due_at FROM scheduler_tasks WHERE domain=? AND channel='model'", (DOMAIN.key(),)).fetchone()
            assert due == 0
            assert retry - runtime.test_clock[0] == min(30_000, 5000 * 2 ** (attempt - 1))
            assert runtime.models.store.get(DOMAIN.key())['pending']
            runtime.test_clock[0] = retry
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('legacy', [False, True])
async def test_completed_model_checks_only_metadata_and_accepts_older_full_responses(tmp_path, legacy):
    runtime, service, _, _ = await pending_model_runtime(tmp_path, uploaded=True)
    try:
        await runtime.models.step(UID)
        paths = []
        async def observed(request):
            result = await service.request(request)
            if request.url.path.endswith('/model-binding'):
                paths.append(str(request.url))
                if request.url.params.get('metadataOnly') == 'true' and not legacy:
                    value = result.json(); value.pop('record')
                    return httpx.Response(200, json=value)
            return result
        await runtime.http.aclose()
        runtime.http = httpx.AsyncClient(transport=httpx.MockTransport(observed))
        await runtime.models.step(UID)
        assert len(paths) == 1 and paths[0].endswith('?metadataOnly=true')
        assert runtime.models.store.get(DOMAIN.key())['revision'] == 2
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('response', ['metadata', 'legacy', 'conflict'])
@pytest.mark.parametrize('renderer_failed', [False, True])
async def test_successful_model_check_clears_persisted_transport_error_only(tmp_path, monkeypatch, response, renderer_failed):
    from unittest.mock import Mock

    runtime, service, _, _ = await pending_model_runtime(tmp_path, uploaded=True)
    try:
        await runtime.models.step(UID)
        state = runtime.models.store.get(DOMAIN.key())
        if response == 'conflict':
            state['conflict'] = {'revision': service.model_revision, 'record': service.model}
        if renderer_failed:
            state['failed'] = service.model_revision
        _, _, commit = await runtime._bound_transport(UID)
        await commit(runtime.models.store.put, DOMAIN.key(), state)
        offline = True
        paths = []

        async def observed(request):
            if request.url.path.endswith('/model-binding') and request.method == 'GET':
                paths.append(str(request.url))
                if offline:
                    raise httpx.ConnectError('synthetic transport loss', request=request)
            result = await service.request(request)
            if response == 'metadata' and request.url.params.get('metadataOnly') == 'true':
                value = result.json(); value.pop('record')
                return httpx.Response(200, json=value)
            return result

        await runtime.http.aclose()
        runtime.http = httpx.AsyncClient(transport=httpx.MockTransport(observed))
        with pytest.raises(ValueError, match='^chat_sync_network_unavailable$'):
            await runtime.models.step(UID)
        assert runtime.models.store.get(DOMAIN.key())['error'] is True
        assert (await runtime.models.status(UID))['failed'] is True

        offline = False
        paths.clear()
        await runtime.models.step(UID)
        recovered = runtime.models.store.get(DOMAIN.key())
        assert recovered == state
        assert await runtime.models.status(UID) == {'conflict': response == 'conflict', 'failed': renderer_failed}
        assert len(paths) == 1
        assert ('metadataOnly=true' in paths[0]) is (response != 'conflict')
        assert len(service.puts) == 1

        saved = Mock(wraps=runtime.models.store.put)
        monkeypatch.setattr(runtime.models.store, 'put', saved)
        await runtime.models.step(UID)
        saved.assert_not_called()
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['owner', 'role', 'hash', 'rollback'])
async def test_completed_model_metadata_keeps_owner_role_hash_and_revision_fences(tmp_path, change):
    runtime, service, _, _ = await pending_model_runtime(tmp_path, uploaded=True)
    try:
        await runtime.models.step(UID)
        async def observed(request):
            result = await service.request(request)
            if request.url.params.get('metadataOnly') == 'true':
                value = result.json(); value.pop('record')
                value.update({'ownerId': '00000000-0000-4000-8000-000000000002'} if change == 'owner'
                             else {'characterSyncId': 'b' * 32} if change == 'role'
                             else {'recordHash': '0' * 64} if change == 'hash' else {'revision': 1})
                return httpx.Response(200, json=value)
            return result
        await runtime.http.aclose()
        runtime.http = httpx.AsyncClient(transport=httpx.MockTransport(observed))
        with pytest.raises(ValueError, match='^invalid_model_response$'):
            await runtime.models.step(UID)
        assert runtime.models.store.get(DOMAIN.key())['revision'] == 2
        assert len(service.puts) == 1
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [None, 429, 503])
async def test_model_download_distinguishes_transport_loss_from_server_rejection(tmp_path, monkeypatch, status):
    from types import SimpleNamespace
    from services.chat_sync.model_sync import DesktopModelSync

    async def response(request):
        if status is None:
            raise httpx.ReadError('synthetic transport loss', request=request)
        return httpx.Response(status)

    async def guard():
        pass

    client_type = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client_type(transport=httpx.MockTransport(response), **kwargs))
    model = SimpleNamespace(store=SimpleNamespace(path=tmp_path / 'profiles.sqlite3'))
    package = {'sha256': 'f' * 64, 'size': 4, 'resource': {'url': 'https://oss.example/model.zip'}}
    error = ValueError if status is None else OSError
    message = 'chat_sync_network_unavailable' if status is None else 'cloud_model_download_unavailable'
    with pytest.raises(error, match='^' + message + '$'):
        await DesktopModelSync.download(model, DOMAIN, None, package, guard)
    assert not list((tmp_path / 'model-packages').glob('*.part'))


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['success', 'lost-ack', 'local-save'])
async def test_uploaded_archive_is_removed_only_after_cloud_and_local_receipts(tmp_path, monkeypatch, boundary):
    import shutil
    from pathlib import Path
    runtime, service, adapter, pending = await pending_model_runtime(tmp_path, uploaded=True)
    directory = runtime.models.store.path.parent / 'model-packages'
    directory.mkdir()
    archive = directory / (pending['file']['resourceId'] + '.zip')
    shutil.copyfile(pending['file']['path'], archive)
    state = runtime.models.store.get(DOMAIN.key())
    state['pending']['file']['path'] = str(archive)
    runtime.models.store.put(DOMAIN.key(), state)
    save = runtime.models.store.put
    fail = [boundary == 'local-save']

    def guarded_save(domain, state):
        if fail[0] and state['revision'] == 2 and not state.get('pending'):
            fail[0] = False
            raise OSError('synthetic local receipt failure')
        save(domain, state)

    monkeypatch.setattr(runtime.models.store, 'put', guarded_save)
    service.lose_ack = boundary == 'lost-ack'
    try:
        if boundary != 'success':
            with pytest.raises((ValueError, OSError)):
                await runtime.models.step(UID)
            assert archive.is_file()
            if boundary == 'local-save':
                from services.chat_sync.writer import WriterQuarantined
                with pytest.raises(WriterQuarantined):
                    await runtime.models.step(UID)
                assert archive.is_file() and adapter.source(adapter.path).is_file()
                return
        await runtime.models.step(UID)
        assert not archive.exists()
        assert runtime.models.store.get(DOMAIN.key())['revision'] == 2
        assert not runtime.models.store.get(DOMAIN.key()).get('pending')
        assert adapter.source(adapter.path).is_file()
        assert Path(pending['file']['path']).is_file()
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_completed_upload_cleanup_protects_another_pending_task_and_retries_later(tmp_path):
    import shutil
    runtime, _, _, pending = await pending_model_runtime(tmp_path, uploaded=True)
    directory = runtime.models.store.path.parent / 'model-packages'
    directory.mkdir()
    archive = directory / (pending['file']['resourceId'] + '.zip')
    shutil.copyfile(pending['file']['path'], archive)
    runtime.models.store.put('other-task', {'pending': {'file': {'path': str(archive)}}})
    try:
        await runtime.models.step(UID)
        assert archive.is_file()
        runtime.models.store.put('other-task', {})
        await runtime.models.step(UID)
        assert not archive.exists()
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_upload_cache_cleanup_failure_does_not_quarantine_the_sync_writer(tmp_path, monkeypatch):
    import shutil
    from pathlib import Path
    runtime, _, _, pending = await pending_model_runtime(tmp_path, uploaded=True)
    directory = runtime.models.store.path.parent / 'model-packages'
    directory.mkdir()
    archive = directory / (pending['file']['resourceId'] + '.zip')
    shutil.copyfile(pending['file']['path'], archive)
    unlink = Path.unlink
    fail = [True]

    def remove(path, *args, **kwargs):
        if path == archive and fail[0]:
            fail[0] = False
            raise OSError('synthetic cache deletion failure')
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', remove)
    try:
        await runtime.models.step(UID)
        assert archive.is_file()
        runtime.writer.check()
        assert not runtime.models.store.get(DOMAIN.key()).get('pending')
        await runtime.models.step(UID)
        assert not archive.exists()
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_completed_upload_cleanup_never_unlinks_an_external_archive_symlink(tmp_path):
    from pathlib import Path
    runtime, _, _, pending = await pending_model_runtime(tmp_path, uploaded=True)
    directory = runtime.models.store.path.parent / 'model-packages'
    directory.mkdir()
    archive = directory / (pending['file']['resourceId'] + '.zip')
    archive.symlink_to(pending['file']['path'])
    try:
        await runtime.models.step(UID)
        assert archive.is_symlink() and Path(pending['file']['path']).is_file()
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('uploaded', [False, True])
async def test_changed_model_retires_pending_before_upload_or_publish(tmp_path, uploaded):
    from pathlib import Path
    runtime, service, adapter, pending = await pending_model_runtime(tmp_path, uploaded=uploaded)
    adapter.path = '/C.model3.json'
    original = Path(pending['file']['path']).read_bytes()
    try:
        await runtime.models.step(UID)
        assert service.puts == [] and service.resources == []
        assert not (await runtime.models.status(UID))['failed']
        await runtime.models.step(UID)
        assert service.model['model']['modelFile'] == 'C.model3.json'
        assert all(item['operationId'] != pending['operationId'] for item in service.puts)
        assert Path(pending['file']['path']).read_bytes() == original
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,path', [('live2d', '/A.model3.json'), ('vrm', '/other.vrm'), ('img', '/other.png')])
async def test_pending_model_is_not_published_after_reverting_or_selecting_an_unsupported_avatar(tmp_path, kind, path):
    runtime, service, adapter, _ = await pending_model_runtime(tmp_path)
    adapter.kind, adapter.path = kind, path
    try:
        await runtime.models.step(UID)
        await runtime.models.step(UID)
        assert service.puts == [] and service.resources == []
        assert service.model_revision == 1
        assert not (await runtime.models.status(UID))['failed']
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('uploaded', [False, True])
async def test_unchanged_pending_model_resumes_the_same_operation(tmp_path, uploaded):
    runtime, service, _, pending = await pending_model_runtime(tmp_path, uploaded=uploaded)
    try:
        await runtime.models.step(UID)
        assert service.model == pending['record']
        assert [body['operationId'] for body in service.puts] == [pending['operationId']]
        assert len(service.resources) == (0 if uploaded else 1)
        assert 'pending' not in runtime.models.store.get(DOMAIN.key())
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_changed_model_checks_a_lost_ack_before_publishing_the_current_selection(tmp_path):
    runtime, service, adapter, pending = await pending_model_runtime(tmp_path)
    service.lose_ack = True
    try:
        with pytest.raises(ValueError, match='chat_sync_network_unavailable'):
            await runtime.models.step(UID)
        assert service.model == pending['record'] and service.model_revision == 2
        adapter.path = '/C.model3.json'
        await runtime.models.step(UID)
        assert len(service.puts) == 1
        state = runtime.models.store.get(DOMAIN.key())
        assert state['revision'] == 2 and 'pending' not in state and not state.get('conflict')
        await runtime.models.step(UID)
        assert service.model['model']['modelFile'] == 'C.model3.json'
        assert service.puts[-1]['baseRevision'] == 2
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_unchanged_model_retries_a_lost_ack_with_the_identical_envelope(tmp_path):
    runtime, service, _, pending = await pending_model_runtime(tmp_path)
    service.lose_ack = True
    try:
        with pytest.raises(ValueError, match='chat_sync_network_unavailable'):
            await runtime.models.step(UID)
        await runtime.models.step(UID)
        assert service.puts == [{field: pending[field] for field in ('operationId', 'baseRevision', 'record')}] * 2
        assert service.model_revision == 2 and len(service.resources) == 1
        assert not (await runtime.models.status(UID))['failed']
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_changed_pending_model_keeps_unknown_operation_when_cloud_cannot_be_checked(tmp_path):
    runtime, service, adapter, pending = await pending_model_runtime(tmp_path)
    adapter.path = '/C.model3.json'
    reads = 0
    async def unavailable(request):
        nonlocal reads
        if request.method == 'GET' and request.url.path.endswith('/model-binding'):
            reads += 1
            if reads == 2:
                raise httpx.ReadError('synthetic state query unavailable')
    service.hook = unavailable
    try:
        with pytest.raises(ValueError, match='chat_sync_network_unavailable'):
            await runtime.models.step(UID)
        assert runtime.models.store.get(DOMAIN.key())['pending'] == pending
        assert service.puts == [] and service.resources == []
        service.hook = None
        await runtime.models.step(UID)
        await runtime.models.step(UID)
        assert service.model['model']['modelFile'] == 'C.model3.json'
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('later_same_record', [False, True])
async def test_changed_pending_model_preserves_unrelated_cloud_changes_as_conflicts(tmp_path, later_same_record):
    from services.chat_sync.model_package import package_model
    runtime, service, adapter, pending = await pending_model_runtime(tmp_path)
    service.model, _ = package_model(adapter.source('/D.model3.json'), tmp_path / 'other-device')
    service.model_revision = 2
    if later_same_record:
        service.model, service.model_revision = pending['record'], 3
    adapter.path = '/C.model3.json'
    try:
        await runtime.models.step(UID)
        assert (await runtime.models.status(UID))['conflict'] is True
        await runtime.models.step(UID)
        assert service.puts == [] and service.resources == []
        assert service.model_revision == (3 if later_same_record else 2)
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_late_old_commit_after_cloud_check_does_not_allow_a_blind_overwrite(tmp_path):
    runtime, service, adapter, pending = await pending_model_runtime(tmp_path)
    adapter.path = '/C.model3.json'
    try:
        await runtime.models.step(UID)
        async def late_commit(request):
            if request.method == 'PUT':
                service.model, service.model_revision = pending['record'], 2
        service.hook = late_commit
        await runtime.models.step(UID)
        assert service.model == pending['record'] and service.model_revision == 2
        assert (await runtime.models.status(UID))['conflict'] is True
        assert service.puts[0]['record']['model']['modelFile'] == 'C.model3.json'
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['resource-ready', 'head', 'upload-commit', 'put-issued'])
async def test_selection_changes_during_pending_requests_use_the_current_model_next(tmp_path, monkeypatch, boundary):
    runtime, service, adapter, _ = await pending_model_runtime(tmp_path)
    changed = False
    async def switch(request):
        nonlocal changed
        if not changed and ((boundary == 'resource-ready' and request.url.path.endswith('/resources'))
                or (boundary == 'head' and request.method == 'GET' and request.url.path.endswith('/model-binding'))
                or (boundary == 'put-issued' and request.method == 'PUT')):
            adapter.path = '/C.model3.json'
            changed = True
    service.hook = switch
    original_put = runtime.models.store.put
    def switch_after_upload(key, state):
        nonlocal changed
        original_put(key, state)
        if boundary == 'upload-commit' and not changed and state.get('pending', {}).get('uploaded'):
            adapter.path = '/C.model3.json'
            changed = True
    monkeypatch.setattr(runtime.models.store, 'put', switch_after_upload)
    try:
        await runtime.models.step(UID)
        assert len(service.puts) == (1 if boundary == 'put-issued' else 0)
        await runtime.models.step(UID)
        assert service.model['model']['modelFile'] == 'C.model3.json'
        assert adapter.path == '/C.model3.json'
        assert not (await runtime.models.status(UID))['failed']
    finally:
        await runtime.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['none', 'corrupt-before', 'corrupt-during'])
async def test_model_upload_streams_bounded_file_chunks_and_verifies_both_passes(tmp_path, monkeypatch, change):
    from pathlib import Path
    from services.chat_sync.model_sync import DesktopModelSync

    raw = b'PK\x03\x04' + b'synthetic transfer bytes' * 10_000
    path = tmp_path / 'model.zip'
    path.write_bytes(raw)
    file = {'resourceId': 'a' * 32, 'purpose': 'model', 'size': len(raw),
            'sha256': hashlib.sha256(raw).hexdigest(), 'contentType': 'application/zip', 'path': str(path)}
    if change == 'corrupt-before':
        path.write_bytes(b'x' * len(raw))
    uploaded, completed = [], []

    async def request(method, route, body):
        if route.endswith('/complete'):
            completed.append(route)
            return {'resourceId': file['resourceId'], 'ready': True}
        return {'resourceId': file['resourceId'], 'ready': False,
                'upload': {'url': 'https://oss.example/model.zip', 'method': 'PUT', 'headers': {}}}

    class UploadTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            async for chunk in request.stream:
                uploaded.append(chunk)
                if change == 'corrupt-during' and len(uploaded) == 1:
                    with path.open('r+b') as stream:
                        stream.seek(131072)
                        stream.write(b'changed')
            return httpx.Response(204)

    client_type = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client_type(transport=UploadTransport(), **kwargs))
    monkeypatch.setattr(Path, 'read_bytes', lambda self: pytest.fail('model upload must not read the entire archive'))
    if change == 'none':
        await DesktopModelSync.upload_file(None, request, '/models', file)
        assert b''.join(uploaded) == raw and completed
        assert max(map(len, uploaded)) <= 65536
    else:
        with pytest.raises(ValueError, match='invalid_cloud_model_resource'):
            await DesktopModelSync.upload_file(None, request, '/models', file)
        assert completed == []
        if change == 'corrupt-before':
            assert uploaded == []


@pytest.mark.asyncio
async def test_switching_roles_stops_automatic_model_upload_without_failing_or_losing_pending_bytes(tmp_path, monkeypatch):
    from pathlib import Path
    from tests.unit.test_chat_sync_runtime import OTHER_UID
    runtime, service, _, pending = await pending_model_runtime(tmp_path, large=True)
    service.ready = False
    selected, sent = [UID], []

    async def current_character():
        return selected[0]

    runtime.current_character_uid_provider = current_character

    class UploadTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            async for chunk in request.stream:
                sent.append(chunk)
                selected[0] = OTHER_UID
            return httpx.Response(204)

    client_type = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client_type(transport=UploadTransport(), **kwargs))
    original = Path(pending['file']['path']).read_bytes()
    try:
        await runtime._automatic_models(runtime.state.bindings(), await runtime.session_presence_provider())
        assert len(sent) == 1 and service.puts == []
        assert Path(pending['file']['path']).read_bytes() == original
        state = await runtime.models.status(UID)
        assert runtime.models.store.get(DOMAIN.key())['pending'] and not state['failed']
        assert runtime.scheduler.last_error(DOMAIN.key()) is None
    finally:
        await runtime.close()


@pytest.mark.asyncio
async def test_model_changed_during_upload_stops_chunks_without_blocking_the_scheduler(tmp_path, monkeypatch):
    from pathlib import Path
    runtime, service, adapter, pending = await pending_model_runtime(tmp_path, large=True)
    service.ready = False
    chunks_sent = []

    class UploadTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            assert str(request.url) == 'https://oss.example/model.zip'
            assert request.headers.get('Authorization') is None
            async for chunk in request.stream:
                chunks_sent.append(chunk)
                adapter.path = '/C.model3.json'
            return httpx.Response(204)

    client_type = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client_type(transport=UploadTransport(), **kwargs))
    original = Path(pending['file']['path']).read_bytes()
    try:
        binding = runtime.state.binding(UID)
        presence = await runtime.session_presence_provider()
        await runtime._automatic_models([binding], presence)
        assert service.puts == []
        assert len(chunks_sent) == 1 and len(chunks_sent[0]) == 65536
        assert not (await runtime.models.status(UID))['failed']
        assert runtime.scheduler.ready(DOMAIN.key(), 'model', binding['generation'], presence)
        await runtime.models.step(UID)
        assert service.model['model']['modelFile'] == 'C.model3.json'
        assert Path(pending['file']['path']).read_bytes() == original
    finally:
        await runtime.close()
