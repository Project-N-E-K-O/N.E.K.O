"""Render repository avatars through the full manager and real isolated save APIs.

Full app/provider startup and Steam discovery are absent. Model renderers,
page scripts, package import, resource reads, character persistence and reload
remain real; all writes stay in the temporary ConfigManager root/project.
"""

import copy
import hashlib
import json
import os
import re
import shutil
import socket
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.model_workshop_static import ModelWorkshopRequestGate, ReadOnlyWorkshopStaticFiles
from main_routers import characters_router, config_router, live2d_router, mmd_router, model_market_router as api, shared_state, vrm_router
from main_routers.pages_router import _static_assets_ctx, _vrm_defaults_ctx
from services.model_workshop import catalog
from tests.unit.test_model_workshop_formats import make_native_bundle
from tests.unit.test_model_workshop_migration import owner as owner
from tests.support.shell_template import expand_init_domains
from tests.model_workshop_main_runtime import main_character_runtime
from utils.config_manager import get_reserved

ROOT = Path(__file__).resolve().parents[2]
NAME = '工坊 测试'

MODEL_READY = '''data => {
    if (data.kind === 'live2d') {
        const manager=window.live2dManager;
        const bounds=manager?.currentModel?.getBounds();
        return manager?._lastLoadedModelPath === data.url && manager?._modelLoadState === 'ready'
            && bounds?.width > 0 && bounds?.height > 0;
    }
    const manager=data.kind === 'vrm'?window.vrmManager:window.mmdManager;
    const path=manager?.currentModel?.url;
    const canvas=manager?.renderer?.domElement;
    const visible=data.kind === 'vrm'?manager?.currentModel?.vrm?.scene?.visible
        :manager?.currentModel?.mesh?.visible;
    const rect=canvas?.getBoundingClientRect();
    const ready=data.kind === 'vrm'?manager?._loadState === 'ready'
        :manager?._modelLoadState === 'ready';
    // Both managers set currentModel before initialization finishes. Require
    // their actual ready state as well as a visible frame, including fade-in.
    return path && new URL(path,location.href).href === new URL(data.url,location.href).href
        && visible && ready && !manager._isLoadingModel
        && rect?.width > 0 && rect?.height > 0 && Number(getComputedStyle(canvas).opacity) >= 0.99
        && manager.renderer?.info?.render?.calls > 0;
}'''


@pytest.fixture
def full_manager_app(owner, monkeypatch, tmp_path, request):
    cfg = owner.config
    original = cfg.load_characters()
    character = copy.deepcopy(next(iter(original['猫娘'].values())))
    character['_reserved']['avatar'] = {
        'model_type': 'live2d', 'live2d': {'model_path': '/static/mao_pro/mao_pro.model3.json'},
        'asset_source': 'builtin', 'asset_source_id': '',
    }
    character['_reserved']['character_origin'] = {'source': 'steam_workshop'}
    original['猫娘'] = {NAME: character}
    original['当前猫娘'] = NAME
    cfg.save_characters(original)
    project = tmp_path / 'project'
    if not (ROOT / 'static/mao_pro/mao_pro.model3.json').is_file():
        pytest.skip('Unpacked repository avatar resources are required for GPU acceptance')
    shutil.copytree(ROOT / 'static/mao_pro', project / 'static/mao_pro')
    (project / 'static/vrm/configs').mkdir(parents=True)
    monkeypatch.setattr(cfg, '_get_project_root', lambda: project)
    monkeypatch.setattr(shared_state, '_state', shared_state._state.copy())
    # Import Main before rebinding config lookups, retaining the normal
    # process-isolated singleton for its unrelated startup-only consumers.
    from app import main_server
    runtime_state = {}
    applied = []
    async def apply(name, **kwargs):
        await main_server.init_one_catgirl(name, **kwargs)
        state = runtime_state['main']
        assert get_reserved(state.module.lanlan_basic_config[name], 'avatar') == get_reserved(cfg.load_characters()['猫娘'][name], 'avatar')
        assert state.facade.lanlan_basic_config is state.module.lanlan_basic_config
        original = state.initial[name]
        role = state.module.role_state[name]
        assert role.session_manager is original.manager
        assert role.session_manager.session is original.session
        assert role.session_manager.websocket is original.websocket
        assert role.sync_task is original.connector and not role.sync_task.done()
        applied.append(name)
    templates = Jinja2Templates(directory=str(ROOT))
    monkeypatch.setattr(api, 'get_config_manager', lambda: cfg)
    monkeypatch.setattr(catalog, 'get_config_manager', lambda: cfg)
    for module in (live2d_router, mmd_router, vrm_router):
        monkeypatch.setattr(module, 'get_subscribed_workshop_items', AsyncMock(return_value={'success': True, 'items': []}))
    from utils import frontend_utils, config_manager
    monkeypatch.setattr(config_manager, "get_config_manager", lambda *_, **__: cfg)
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: None)
    @asynccontextmanager
    async def lifespan(app):
        # The actual save callback now refreshes Main. Lifecycle states are
        # local test state; no provider session or sync network is started.
        async with main_character_runtime(cfg, {NAME: 'active'},
                                          input_mode=getattr(request, 'param', 'text')) as state:
            runtime_state['main'] = state
            shared_state.init_shared_state(role_state=state.module.role_state,
                                           steamworks=None, templates=templates,
                                           config_manager=cfg, init_one_catgirl=apply)
            yield
    app = FastAPI(lifespan=lifespan)
    from main_routers.pages_router import live2d_emotion_manager
    app.add_api_route('/live2d_emotion_manager', live2d_emotion_manager)
    for router in (api.router, config_router.router, characters_router.router,
                   live2d_router.router, vrm_router.router, mmd_router.router):
        app.include_router(router)
    app.add_middleware(ModelWorkshopRequestGate, config_getter=lambda: cfg)
    app.add_middleware(api.ModelImportBodyGuard, config_getter=lambda: cfg)
    for kind in ('live2d', 'vrm', 'mmd'):
        getattr(cfg, 'ensure_' + kind + '_directory')()
        app.mount('/user_' + kind, ReadOnlyWorkshopStaticFiles(
            directory=getattr(cfg, kind + '_dir'), config_manager=cfg, maintain_main=True))
    workshop = tmp_path / "4099310"
    workshop.mkdir()
    app.mount("/workshop", StaticFiles(directory=workshop))
    app.mount('/static/vrm/configs', StaticFiles(directory=project / 'static/vrm/configs'))
    app.mount('/static', StaticFiles(directory=ROOT / 'static'))
    @app.get('/model_manager')
    def manager(request: Request):
        return templates.TemplateResponse(request, 'templates/model_manager.html', {
            'request': request, **_vrm_defaults_ctx(), **_static_assets_ctx(),
            'model_workshop_enabled': True,
        })
    @app.get('/workshop-host')
    def workshop_host(request: Request):
        # Real model renderers plus the actual home-page message receiver/reload
        # parts. Chat startup is absent; no receiver or model reload is stubbed.
        html = templates.get_template('templates/model_manager.html').render({
            'request': request, **_vrm_defaults_ctx(), **_static_assets_ctx()})
        excluded = {'named-window-registration.js', 'page-controller.js',
                    'page-bridge.js', 'card-face.js', 'window-lifecycle.js',
                    'background-model-drag.js'}
        html = re.sub(r'<script[^>]+src="/static/js/model_manager/([^"?]+)(?:\?[^">]*)?"[^>]*></script>',
                      lambda match: '' if match.group(1) in excluded else match.group(0), html)
        # Match index.html DOM markers so VRM/MMD cold-boot like the real home page
        # instead of treating /workshop-host as model_manager.html.
        html = html.replace('id="vrm-model-select"', 'id="workshop-host-vrm-placeholder"', 1)
        html = html.replace(
            '<div id="vrm-container" class="hidden"></div>',
            '<div id="vrm-container" style="display: none;"><canvas id="vrm-canvas"></canvas></div>',
            1,
        )
        html = html.replace('<div id="mmd-container" class="hidden">', '<div id="mmd-container" style="display: none;">', 1)
        bootstrap = ('<script src="/static/dist/app-shell/neko-pet-shell.iife.js"></script>'
                     '<script src="/static/dist/app-shell/init.js" data-init-domain="cross-window-bus,app-state"></script>'
                     '<script src="/static/js/index.js"></script>'
                     '<script>window.showStatusToast=()=>{};window.YuiGuideCommon=window.YuiGuideCommon||{};window.startPageConfigLoad();</script>')
        html = html.replace('<head>', '<head>' + bootstrap, 1)
        index = expand_init_domains((ROOT / 'templates/index.html').read_text(encoding='utf-8'))
        assert '/static/dist/app-shell/neko-pet-shell.iife.js' in index
        assert 'data-init-domain="interpage"' in index
        scripts = (
            '<script src="/static/common-ui-hud.js"></script>'
            '<script src="/static/dist/app-shell/init.js" data-init-domain="interpage"></script>'
        )
        from fastapi.responses import HTMLResponse
        return HTMLResponse(html.replace('</body>', scripts + '</body>'))

    @app.get('/bridge-sender')
    def bridge_sender():
        from fastapi.responses import HTMLResponse
        return HTMLResponse('<!doctype html><title>Isolated message sender</title>')

    import uvicorn
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    sock.listen()
    server = uvicorn.Server(uvicorn.Config(app, log_level='error'))
    thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert server.started
    try:
        yield f'http://127.0.0.1:{sock.getsockname()[1]}', cfg, applied
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()
        assert not thread.is_alive()


def real_package(tmp_path, kind):
    if kind == 'pmd':
        # External binary resources stay out of Git. The acceptance runner supplies
        # the independently sourced PMD directory after verifying its blob hashes.
        supplied = os.environ.get('NEKO_WORKSHOP_PMD_SAMPLE', '')
        if not supplied:
            pytest.skip('A verified external PMD sample is required')
        source = Path(supplied)
        names = ('miku_v2.pmd', 'eyeM2.bmp', 'readme.txt', 'readme_miku_v2.txt')
        return make_native_bundle(tmp_path, kind='mmd', entry='miku_v2.pmd',
                                  files={name: (source / name).read_bytes() for name in names})
    source = ROOT / {'live2d': 'static/mao_pro', 'vrm': 'static/vrm/sister1.0.vrm', 'mmd': 'static/mmd/Miku'}[kind]
    if not source.exists():
        pytest.skip('Unpacked repository model resources are required for GPU acceptance')
    entry = {'live2d': 'mao_pro.model3.json', 'vrm': 'sister1.0.vrm', 'mmd': 'Miku.pmx'}[kind]
    files = ({path.relative_to(source).as_posix(): path.read_bytes() for path in source.rglob('*') if path.is_file()}
             if source.is_dir() else {source.name: source.read_bytes()})
    return make_native_bundle(tmp_path, kind=kind, entry=entry, files=files)


def legacy_import_and_preview(page, url, package, kind):
    """Keep N3 compatibility/GPU coverage through its still-supported local API.

    The removed manual panel is not recreated for tests. The actual native
    selectors and their voice restrictions still drive this explicit preview.
    """
    token = page.request.get(url + '/api/config/page_config').json()['autostart_csrf_token']
    accepted = page.request.post(url + '/api/model-market/imports',
        headers={'Origin': url, 'X-CSRF-Token': token},
        multipart={'file': {'name': package.name, 'mimeType': 'application/zip', 'buffer': package.read_bytes()}})
    assert accepted.status == 202, accepted.text()
    task = accepted.json()['task_id']; deadline = time.monotonic() + 60
    while True:
        status = page.request.get(url + '/api/model-market/tasks/' + task).json()
        if status['phase'] in {'completed', 'failed', 'cancelled'}: break
        assert time.monotonic() < deadline
        time.sleep(.02)
    assert status['phase'] == 'completed', status
    installed = status['result']
    # Reopen the actual manager so its catalog includes the compatibility import.
    # Flipping away/back would start its ordinary remembered-model load, racing
    # the explicit preview below. Keep the real loader's concurrency guard intact.
    page.reload()
    page.wait_for_function("document.querySelector('#model-workshop-panel')?.dataset.mounted === 'true'", timeout=90000)
    modes = [] if kind == 'live2d' else ['live3d']
    for mode in modes:
        page.locator('#model-type-select').select_option(mode, force=True)
        if page.request.get(url + '/api/characters/catgirl/' + NAME + '/voice_mode_status').json()['is_voice_mode']:
            return installed
        page.wait_for_function("mode => document.getElementById(mode === 'live2d' ? 'live2d-model-select-wrapper' : 'vrm-model-select-wrapper').style.display !== 'none'", arg=mode)
    selector = '#model-select' if kind == 'live2d' else '#vrm-model-select'
    page.wait_for_function('''data => Array.from(document.querySelector(data.selector).options).some(option =>
        option.dataset.workshopInstallId === data.installed.install_id
        || new URL(option.dataset.path || option.dataset.modelPath || option.value, location.href).href
            === new URL(data.installed.url, location.href).href)''', arg={'selector':selector, 'installed':installed})
    value = page.evaluate('''data => Array.from(document.querySelector(data.selector).options).find(option =>
        option.dataset.workshopInstallId === data.installed.install_id
        || new URL(option.dataset.path || option.dataset.modelPath || option.value, location.href).href
            === new URL(data.installed.url, location.href).href).value''', {'selector':selector, 'installed':installed})
    page.locator(selector).select_option(value, force=True)
    return installed


@pytest.mark.parametrize('kind', ['live2d', 'vrm', 'mmd', 'pmd'])
def test_full_manager_renders_imported_model_and_reopens_saved_binding(full_manager_app, tmp_path, kind):
    from playwright.sync_api import sync_playwright
    url, cfg, applied = full_manager_app
    package = real_package(tmp_path, kind)
    with sync_playwright() as pw:
        # Full Chromium uses the platform renderer, as desktop Chromium does.
        # Forced SwiftShader on macOS stalls this large-model/two-window workload.
        browser = pw.chromium.launch(channel='chromium')
        page = browser.new_page(locale='zh-CN', viewport={'width': 1280, 'height': 900})
        logs = []
        def log(message):
            logs.append(message)
            (tmp_path / 'browser-log.txt').write_text('\n'.join(logs), encoding='utf-8')
        page.on('console', lambda message: log(message.type + ': ' + message.text))
        page.on('pageerror', lambda error: log('pageerror: ' + str(error)))
        page.on('response', lambda response: log('HTTP ' + str(response.status) + ' ' + response.url) if response.status >= 400 else None)
        try:
            page.goto(url + '/model_manager?lanlan_name=' + NAME)
            page.wait_for_function("document.querySelector('#model-workshop-panel')?.dataset.mounted === 'true'", timeout=90000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            installed = legacy_import_and_preview(page, url, package, kind)
            assert applied == []
            ready = MODEL_READY
            page.wait_for_function(ready, arg={'kind':kind,'url':installed['url']}, timeout=60000)
            page.wait_for_function("!isModelManagerSettingsWaiting() && !document.getElementById('save-position-btn').disabled")
            assert applied == []
            assert cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']['asset_source'] == 'builtin'
            if skip.is_visible():
                skip.click()  # Use the existing tutorial action, without changing tutorial code.
            page.screenshot(path=str(tmp_path / ('imported-' + kind + '.png')))
            # Use the original save button; never save from the workshop adapter.
            page.locator('#save-position-btn').click()
            page.wait_for_function("window._modelManagerHasSaved === true && !window.hasUnsavedChanges", timeout=30000)
            assert applied == [NAME]
            avatar=cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']
            assert avatar['asset_source'] == 'local_imported'
            assert not avatar.get('asset_source_id')
            assert cfg.load_characters()['猫娘'][NAME]['_reserved']['character_origin']['source'] == 'steam_workshop'
            assert len(cfg.load_characters()['猫娘']) == 1
            # Reopen without choosing card art; the model binding is already saved.
            page.reload()
            page.wait_for_function("document.querySelector('#model-workshop-panel')?.dataset.mounted === 'true'", timeout=90000)
            page.wait_for_function(ready, arg={'kind':kind,'url':installed['url']}, timeout=60000)
            assert applied == [NAME]  # Reopening only reads the persisted binding.
            selected = '#model-select' if kind == 'live2d' else '#vrm-model-select'
            assert page.locator(selected + ' option:checked').text_content() == installed['display_name']
            if skip.is_visible():
                skip.click()
            page.screenshot(path=str(tmp_path / ('reopened-' + kind + '.png')))
            # Rendering/application must not rewrite binary assets or lip-sync curves.
            state = json.loads((cfg.app_docs_dir / 'model_workshop/installed.json').read_text(encoding='utf-8'))
            record = state['installed'][installed['package_sha256']]
            for asset in record['files']:
                assert hashlib.sha256((cfg.app_docs_dir / asset['local_path']).read_bytes()).hexdigest() == asset['sha256']
            assert not [message for message in logs if message.startswith('pageerror:')]

        finally:
            (tmp_path / 'browser-log.txt').write_text('\n'.join(logs), encoding='utf-8')
            # A failed diagnostic capture must still release the browser.
            try:
                page.screenshot(path=str(tmp_path / 'last-page.png'), timeout=10000)
            finally:
                browser.close()


def test_manager_save_keeps_previewed_workshop_entry(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    entry = '模型 B%20/mao_pro.model3.json'
    shutil.copytree(ROOT / 'static/mao_pro', (item / entry).parent)
    (item / 'Shared').mkdir()
    shared_motion = '../Shared/wave.motion3.json'
    shutil.copyfile((item / entry).parent / 'motions/mtn_02.motion3.json', item / 'Shared/wave.motion3.json')
    config = json.loads((item / entry).read_text())
    shared_expression = '../Shared/workshop-smile.exp3.json'
    shutil.copyfile((item / entry).parent / 'expressions/exp_01.exp3.json', item / 'Shared/workshop-smile.exp3.json')
    config['FileReferences']['Expressions'].append({'Name': 'smile', 'File': shared_expression})
    config['FileReferences']['Motions']['shared'] = [{'File': shared_motion}]
    (item / entry).write_text(json.dumps(config))
    (item / 'A.model3.json').write_text('{}')  # Discovery stops at this root model.
    (item / 'role.chara.json').write_text(json.dumps({'live2d': entry}))
    unavailable = root / '201/Unavailable.model3.json'
    unavailable.parent.mkdir()
    unavailable.write_text('{}')
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    avatar = roles['猫娘'][NAME]['_reserved']['avatar']
    avatar.update(asset_source='steam_workshop', asset_source_id=item.name)
    avatar['live2d']['model_path'] = entry
    cfg.save_characters(roles)
    selected = {'kind': 'live2d', 'url': '/workshop/200/' + quote(entry)}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg=selected, timeout=60000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            page.locator('#motion-select').select_option(shared_motion, force=True)
            with page.expect_response(lambda r: r.request.method == 'PUT' and '/api/characters/catgirl/l2d/' in r.url) as write:
                page.locator('#save-position-btn').click()
            assert write.value.ok and write.value.json()['success'], write.value.text()
            page.wait_for_function('window._modelManagerHasSaved === true')
            saved = cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']
            assert saved['live2d']['model_path'] == entry
            assert saved['asset_source_id'] == item.name
            assert saved['live2d']['idle_animation'] == shared_motion
            # Persistent expressions are written to the selected Steam file itself.
            def mapping_write(response):
                return response.request.method == 'POST' and '/api/live2d/emotion_mapping/' in response.url

            with page.expect_response(mapping_write) as added:
                page.locator('#persistent-expression-select').select_option(shared_expression, force=True)
            assert added.value.ok and added.value.json()['success'], added.value.text()
            assert shared_expression in json.loads((item / entry).read_text())['EmotionMapping']['expressions']['常驻']
            assert (item / 'A.model3.json').read_text() == '{}'
            # A later change to the card default must not replace the role's saved B on reopen.
            (item / 'role.chara.json').write_text(json.dumps({'live2d': 'A.model3.json'}))
            page.reload()
            page.wait_for_function(MODEL_READY, arg=selected, timeout=60000)
            assert shared_expression in page.evaluate("window.live2dManager.emotionMapping.expressions['常驻']")
            preview = page.evaluate_handle('window.live2dManager.currentModel')
            assert shared_expression in page.evaluate('window.live2dManager.persistentExpressionNames')
            # The persistent expression list starts in a closed disclosure after reload.
            if page.locator('#persistent-disclosure:not([open])').count():
                page.locator('#persistent-disclosure > summary').click()
            row = page.locator('#persistent-list .persistent-item').filter(has_text='workshop-smile')
            with page.expect_response(mapping_write) as removed:
                row.locator('button').click()
            assert removed.value.ok and removed.value.json()['success'], removed.value.text()
            assert shared_expression not in json.loads((item / entry).read_text())['EmotionMapping']['expressions']['常驻']
            assert (item / 'A.model3.json').read_text() == '{}'
            # The list has been saved. Verify that the same live preview also releases the last expression.
            page.wait_for_function("window.live2dManager.emotionMapping.expressions['常驻']?.length === 0")
            assert page.evaluate('window.live2dManager.collectPersistentExpressionFiles()') == []
            page.wait_for_function('''() => window.live2dManager.persistentExpressionNames.length === 0
                && Object.keys(window.live2dManager.persistentExpressionParamsByName).length === 0''')
            assert page.evaluate('model => window.live2dManager.currentModel === model', preview)
            # The character profile updates only the idle motion against the saved entry.
            endpoint = url + '/api/characters/catgirl/l2d/' + quote(NAME)
            partial = page.request.put(endpoint, data={'live2d_idle_animation': shared_motion, 'apply_runtime': False})
            assert partial.ok and partial.json()['idle_animation_updated'], partial.text()
            missing = page.request.put(endpoint, data={'live2d_idle_animation': '../Shared/missing.motion3.json'})
            assert missing.status == 400
            assert cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']['live2d']['idle_animation'] == shared_motion
            assert page.evaluate('Live2DManager.workshopModelFilesUrl("/workshop/200/50% off/表情.model3.json")') == (
                '/api/live2d/model_files_by_id/200?entry=50%25+off%2F%E8%A1%A8%E6%83%85.model3.json')
            missing_model = page.request.put(endpoint, data={
                'model_type': 'live2d', 'item_id': '200', 'live2d': '/workshop/200/Removed.model3.json',
                'apply_runtime': False,
            })
            assert not missing_model.json()['success']
            assert cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']['live2d']['model_path'] == entry
            # Steam removed another model after the selector was populated. The old preview cannot be saved for it.
            unavailable.unlink()
            value = page.locator('#model-select option[data-item-id="201"]').first.get_attribute('value')
            with page.expect_console_message(lambda msg: msg.type == 'error' and 'Error:' in msg.text):
                page.locator('#model-select').select_option(value, force=True)
            assert page.locator('#save-position-btn').is_disabled()
            assert page.locator('#persistent-expression-select').is_disabled()
        finally:
            browser.close()


def test_manager_positions_belong_to_the_rendered_workshop_entry(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils, preferences

    url, cfg, _ = full_manager_app
    item = tmp_path / '4099310/200'
    entry = 'B/mao_pro.model3.json'
    shutil.copytree(ROOT / 'static/mao_pro', (item / entry).parent)
    (item / 'A.model3.json').write_text('{}')
    (item / 'role.chara.json').write_text(json.dumps({'live2d': entry}))
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(item.parent))
    monkeypatch.setattr(cfg, 'workshop_dir', item.parent)
    # Separate preferences for the catalog row and the model actually selected by the card.
    catalog_path = '/workshop/200/A.model3.json'
    preview_path = '/workshop/200/' + entry
    prefs = tmp_path / 'user_preferences.json'
    monkeypatch.setattr(preferences, 'PREFERENCES_FILE', str(prefs))
    monkeypatch.setattr(preferences, '_get_preferences_read_path', lambda: str(prefs))
    monkeypatch.setattr(preferences, '_get_preferences_write_path', lambda: str(prefs))
    prefs.write_text(json.dumps([
        {'model_path': path, 'position': {'x': x, 'y': 350}, 'scale': {'x': scale, 'y': scale}}
        for path, x, scale in [(catalog_path, 400, 0.2), (preview_path, 600, 0.3)]
    ]))
    selected = {'kind': 'live2d', 'url': preview_path}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/static/mao_pro/mao_pro.model3.json'})
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            value = page.locator('#model-select option[data-item-id="200"]').first.get_attribute('value')
            page.locator('#model-select').select_option(value, force=True)
            page.wait_for_function(MODEL_READY, arg=selected)
            transform = '() => {const m = live2dManager.getCurrentModel(); return [m.x, m.y, m.scale.x]}'
            assert page.evaluate(transform) == pytest.approx([600, 350, 0.3])
            page.evaluate('''() => {const m = live2dManager.getCurrentModel(); m.position.set(650, 375); m.scale.set(0.4)}''')
            assert page.evaluate('window.reloadCurrentLive2DModelInModelManager()')
            assert page.evaluate(transform) == pytest.approx([650, 375, 0.4])
            with page.expect_response(lambda r: r.request.method == 'PUT' and '/catgirl/l2d/' in r.url) as saved:
                page.locator('#save-position-btn').click()
            assert saved.value.ok and saved.value.json()['success']
            rows = {row['model_path']: row for row in json.loads(prefs.read_text())}
            assert rows[catalog_path]['position'] == {'x': 400, 'y': 350}
            assert rows[catalog_path]['scale'] == {'x': 0.2, 'y': 0.2}
            assert rows[preview_path]['position'] == {'x': 650, 'y': 375}
            assert rows[preview_path]['scale'] == {'x': 0.4, 'y': 0.4}
            page.reload()
            page.wait_for_function(MODEL_READY, arg=selected)
            assert page.evaluate(transform) == pytest.approx([650, 375, 0.4])
        finally:
            browser.close()


def test_standalone_editor_preserves_shared_expression_when_saving_motion(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, _, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    entry = item / 'Selected%20/Selected%20.model3.json'
    entry.parent.mkdir(parents=True)
    (item / 'Other.model3.json').write_text('{}')
    (item / 'Shared').mkdir()
    motion = '../idle.motion3.json'
    smile = '../Shared/smile.exp3.json'
    saved_motion = '%2e%2e/Shared//../../idle.motion3.json'
    saved_smile = '.%2E/Shared/smile%2520wide.exp3.json'
    for ref in [motion, smile]:
        (entry.parent / ref).write_text('{}')
    (item / 'Shared/smile%20wide.exp3.json').write_text('{}')
    (item / 'Shared/smile wide.exp3.json').write_text('{}')
    (entry.parent / 'motions').mkdir()
    for name in ['wave hi', 'wave%20hi']:
        (entry.parent / 'motions' / (name + '.motion3.json')).write_text('{}')
    (entry.parent / 'expressions').mkdir()
    new_expressions = ['开心', 'smile wide', 'smile%20wide']
    for name in new_expressions:
        (entry.parent / 'expressions' / (name + '.exp3.json')).write_text('{}')
    local_motion = 'motions/wave%20hi.motion3.json'
    motion_record = {'File': saved_motion, 'FadeInTime': 0.8}
    local_record = {'File': './motions//wave hi.motion3.json', 'FadeInTime': 0.2}
    alternate_record = {'File': '../Shared/spare//../../../idle.motion3.json', 'FadeInTime': 0.5}
    motion_records = [motion_record, local_record, alternate_record]
    smile_record = {'File': saved_smile, 'Name': 'sad_original', 'FadeInTime': 0.4}
    smile_records = [smile_record, {'File': '../Shared/smile%2520wide.exp3.json', 'Name': 'sad_quick', 'FadeInTime': 0.1}]
    mapped_motions = [saved_motion, local_motion, alternate_record['File']]
    # Reserve the exact second choice before matching the first choice by resource.
    mapped_smiles = ['../Shared/./smile%2520wide.exp3.json', saved_smile]
    rewritten_motion = 'unused/%2e%2e/../idle.motion3.json'
    repeated = [{'File': rewritten_motion, 'FadeInTime': 0.8}, {'File': motion, 'FadeInTime': 0.2}]
    authored_motions = [motion_record, dict(local_record, File=r'.\motions\\wave hi.motion3.json'), alternate_record]
    entry.write_text(json.dumps({
        'FileReferences': {'Motions': {'sad': authored_motions, 'wave': repeated}, 'Expressions': smile_records},
        'EmotionMapping': {
            'sad': {'motion': motion, 'expression': smile_records[1]['File']},
            'motions': {'sad': mapped_motions, 'wave': [rewritten_motion, motion]},
            'expressions': {'sad': mapped_smiles, '常驻': [smile, '../Shared/smile%20wide.exp3.json']},
        },
    }))
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(live2d_router, 'get_subscribed_workshop_items', AsyncMock(return_value={
        'success': True, 'items': [{'installedFolder': str(item), 'publishedFileId': '200'}],
    }))
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page()
            # This test edits the mapping, so don't let first-run tips cover the save button.
            page.add_init_script("localStorage.setItem('neko_tutorial_emotion_manager', 'true')")
            page.goto(url + '/live2d_emotion_manager')
            page.locator('#model-singleselect .singleselect-header').click()
            page.locator('.singleselect-item[data-info*="Selected%2520.model3.json"]').first.click()
            group = page.locator('.emotion-motion-select[data-emotion="happy"]')
            group.locator('.multiselect-header').click(timeout=6000)
            sad_motions = page.locator('.emotion-motion-select[data-emotion="sad"] input:checked')
            assert sorted(sad_motions.evaluate_all("(inputs) => inputs.map(i => i.getAttribute('aria-label'))")) == ['idle', 'wave hi']
            selected = page.locator('.emotion-expression-select[data-emotion="sad"] input:checked')
            assert selected.count() == 1 and selected.get_attribute('aria-label') == 'smile%2520wide'
            # The redesigned pawmark sits over the checkbox, so force the native control.
            group.locator(f'input[value="{motion}"]').check(timeout=6000, force=True)
            group.get_by_role('checkbox', name='wave%20hi', exact=True).check(force=True)
            group.locator('.multiselect-header').click()
            happy_expressions = page.locator('.emotion-expression-select[data-emotion="happy"]')
            happy_expressions.locator('.multiselect-header').click()
            for name in new_expressions:
                happy_expressions.locator(f'input[value="expressions/{quote(name)}.exp3.json"]').check(timeout=6000, force=True)
            happy_expressions.locator('.multiselect-header').click()
            with page.expect_response(lambda r: r.request.method == 'POST' and '/emotion_mapping/' in r.url) as saved:
                page.locator('#save-btn').click()
            assert saved.value.ok and saved.value.json()['success'], saved.value.text()
            model = json.loads(entry.read_text())
            mapping = model['EmotionMapping']
            generated = {r['File']: r['Name'] for r in model['FileReferences']['Expressions'] if r['Name'].startswith('happy_')}
            assert generated == {f'expressions/{quote(name)}.exp3.json': f'happy_{name}' for name in new_expressions}
            assert sorted(mapping['motions']['happy']) == [motion, 'motions/wave%2520hi.motion3.json']
            assert mapping['motions']['sad'] == mapped_motions
            assert mapping['expressions']['sad'] == mapped_smiles
            assert mapping['expressions']['常驻'] == [smile, '../Shared/smile%20wide.exp3.json']
            assert model['FileReferences']['Motions']['sad'] == motion_records
            assert [r for r in model['FileReferences']['Expressions'] if r['Name'].startswith('sad_')] == list(reversed(smile_records))
            assert (item / 'Other.model3.json').read_text() == '{}'
            # Both native paths become identical on disk. Further saves must retain both fades in order.
            for _ in range(2):
                with page.expect_response(lambda r: r.request.method == 'POST' and '/emotion_mapping/' in r.url) as again:
                    page.locator('#save-btn').click()
                assert again.value.ok
                wave = json.loads(entry.read_text())['FileReferences']['Motions']['wave']
                assert wave == [dict(record, File=motion) for record in repeated]
            sad = page.locator('.emotion-motion-select[data-emotion="sad"]')
            sad.locator('.multiselect-header').click()
            sad.get_by_role('checkbox', name='idle', exact=True).uncheck(force=True)
            with page.expect_response(lambda r: r.request.method == 'POST' and '/emotion_mapping/' in r.url) as cleared:
                page.locator('#save-btn').click()
            assert cleared.value.ok and cleared.value.json()['success']
            assert json.loads(entry.read_text())['FileReferences']['Motions']['sad'] == [local_record]
            # Add a third spelling and a duplicate occurrence, then submit the same mapping again.
            expanded = [motion, rewritten_motion, '.././idle.motion3.json', '.././idle.motion3.json']
            mapping['motions']['wave'] = expanded
            for attempt in range(2):
                assert page.request.post(saved.value.url, data=mapping).ok
                wave = json.loads(entry.read_text())['FileReferences']['Motions']['wave']
                if attempt == 0:
                    first_save = wave
                    assert [r.get('FadeInTime') for r in wave[:2]] == [0.2, 0.8]
                else:
                    assert wave == first_save
        finally:
            browser.close()


def test_home_restores_workshop_model_with_its_own_expressions(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    entry = '已保存 A/mao_pro.model3.json'
    shutil.copytree(ROOT / 'static/mao_pro', (item / entry).parent)
    # Give A a distinct emotion mapping so the regression catches it being filtered against B.
    model = json.loads((item / entry).read_text())
    expression_names = {'joy': '开心', 'surprise': 'smile wide', 'sad': 'smile%20wide'}
    for name in expression_names.values():
        directory = (item / entry).parent / 'expressions'
        shutil.copyfile(directory / 'exp_01.exp3.json', directory / (name + '.exp3.json'))
    # PIXI resolves literal parents before Chromium receives the remaining URL.
    texture = model['FileReferences']['Textures'][0]
    texture_dir, filename = texture.rsplit('/', 1)
    model['FileReferences']['Textures'] = [f'{texture_dir}/%2E%2E/../{filename}']
    (item / 'Shared/expressions').mkdir(parents=True)
    shared_expression = '../Shared/expressions/happy.exp3.json'
    shutil.copyfile((item / entry).parent / 'expressions/exp_01.exp3.json', (item / entry).parent / shared_expression)
    # The emotion manager fetches its URL directly, without PIXI's preliminary dot resolution.
    declared_expression = 'unused/%2e%2e/../Shared/expressions//../happy.exp3.json'
    model['EmotionMapping']['expressions']['happy'] = [declared_expression]
    shared_motion = '../Shared/wave.motion3.json'
    shutil.copyfile((item / entry).parent / 'motions/mtn_02.motion3.json', item / 'Shared/wave.motion3.json')
    model['FileReferences']['Motions']['shared'] = [{'File': shared_motion}]
    (item / entry).write_text(json.dumps(model))
    (item / 'B').mkdir()
    (item / 'B/B.model3.json').write_text('{}')
    (item / 'B/default.exp3.json').write_text('{}')
    (item / 'Cards').mkdir()
    (item / 'Cards/default.chara.json').write_text(json.dumps({'live2d': 'B/B.model3.json'}))
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    avatar = roles['猫娘'][NAME]['_reserved']['avatar']
    avatar.update(asset_source='steam_workshop', asset_source_id=item.name)
    avatar['live2d']['model_path'] = entry
    avatar['live2d']['idle_animation'] = shared_motion
    cfg.save_characters(roles)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(viewport={'width': 800, 'height': 600})
            texture_url = url + '/workshop/200/' + quote((Path(entry).parent / texture).as_posix())
            with page.expect_response(lambda r: r.url == texture_url and r.ok):
                page.goto(url + '/workshop-host?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + quote(entry)}, timeout=60000)
            refs = page.evaluate('window.live2dManager.fileReferences')
            assert 'expressions/exp_01.exp3.json' in [exp['File'] for exp in refs['Expressions']]
            assert 'motions/mtn_02.motion3.json' in [motion['File'] for motion in refs['Motions']['PreviewAll']]
            assert shared_expression in [exp['File'] for exp in refs['Expressions']]
            assert page.evaluate('window.live2dManager.emotionMapping.expressions.happy') == [declared_expression]
            assert page.evaluate('async ref => (await fetch(window.live2dManager.resolveAssetPath(ref))).ok', declared_expression)
            page.evaluate('window.restoreLive2DIdleAnimationOnMainPage()')
            assert page.evaluate('window.live2dManager._userIdleAnimations') == [shared_motion]
            assert page.evaluate('''ref => {
                const manager = window.live2dManager.getCurrentModel().internalModel.motionManager;
                const index = manager.definitions.PreviewAll.findIndex(motion => motion.File === ref);
                return Boolean(manager.motionGroups.PreviewAll?.[index]);
            }''', shared_motion)
            # Saving keeps the editor spelling and points both native loaders at the same shared files.
            declared_motion = 'unused/%2e%2e/../Shared/wave.motion3.json'
            mapping_url = url + '/api/live2d/emotion_mapping/200'
            mapping = page.request.get(mapping_url, params={'entry': entry}).json()['config']
            mapping.setdefault('motions', {})['wave'] = [declared_motion]
            for emotion, name in expression_names.items():
                mapping['expressions'][emotion] = [f'expressions/{quote(name)}.exp3.json']
            for invalid in ['%FE', '%FF']:
                bad = {'expressions': {'joy': [f'expressions/{invalid}.exp3.json']}}
                assert page.request.post(mapping_url, params={'entry': entry}, data=bad).status == 400
            mapping['expressions']['delight'] = [mapping['expressions']['joy'][0].replace('expressions/', './expressions/')]
            mapping['expressions']['legacy'] = ['EXP_01.EXP3.JSON']
            mapping['expressions']['missing'] = ['other/exp_01.exp3.json']
            saved = page.request.post(mapping_url, params={'entry': entry}, data=mapping)
            assert saved.ok and saved.json()['success']
            assert json.loads((item / entry).read_text())['EmotionMapping']['motions']['wave'] == [declared_motion]
            page.reload()
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + quote(entry)}, timeout=60000)
            assert page.evaluate("window.live2dManager.emotionMapping.expressions.missing") == []
            assert page.evaluate("window.live2dManager.emotionMapping.expressions.legacy") == ['EXP_01.EXP3.JSON']
            for emotion, name in expression_names.items():
                ref = f'expressions/{quote(name)}.exp3.json'
                assert page.evaluate('key => window.live2dManager.emotionMapping.expressions[key]', emotion) == [ref]
                expected = url + '/workshop/200/' + quote(Path(entry).parent.as_posix()) + '/' + ref
                # The stock startup motion holds the expression channel until playback finishes.
                page.wait_for_function("!window.live2dManager.hasActiveActionMotion()", timeout=15000)
                with page.expect_response(lambda r: r.url == expected and r.ok, timeout=5000):
                    assert page.evaluate('emotion => window.live2dManager.playExpression(emotion)', emotion)
            assert page.evaluate("window.live2dManager.playExpression('delight')")
            assert page.evaluate("""() => {
                const manager = window.live2dManager.getCurrentModel().internalModel.motionManager.expressionManager;
                return manager.getExpressionIndex('delight_开心') >= 0 &&
                    manager.currentExpression === manager.expressions[manager.getExpressionIndex('delight_开心')];
            }""")
            assert page.evaluate("""async () => Boolean(await window.live2dManager.getCurrentModel()
                .internalModel.motionManager.loadMotion('wave', 0))""")
            assert page.evaluate("""async () => {
                const manager = window.live2dManager.getCurrentModel().internalModel.motionManager.expressionManager;
                return Boolean(await manager.loadExpression(manager.getExpressionIndex('happy_happy')));
            }""")
            mapping['expressions']['常驻'] = ['EXP_01.EXP3.JSON']
            assert page.request.post(mapping_url, params={'entry': entry}, data=mapping).ok
            page.evaluate('window.live2dManager.syncEmotionMappingWithServer()')
            page.evaluate('window.live2dManager.setupPersistentExpressions()')
            resident = json.loads(((item / entry).parent / 'expressions/exp_01.exp3.json').read_text())['Parameters']
            assert resident in page.evaluate('Object.values(window.live2dManager.persistentExpressionParamsByName)')
        finally:
            browser.close()


@pytest.mark.parametrize('scenario', ['home-touch', 'manager-touch', 'native'])
def test_workshop_expression_bindings_on_first_load(full_manager_app, tmp_path, monkeypatch, scenario):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    model_dir = item / 'Nested'
    shutil.copytree(ROOT / 'static/mao_pro', model_dir)
    entry = 'Nested/mao_pro.model3.json'
    config = json.loads((item / entry).read_text())
    config.pop('EmotionMapping', None)
    direct_ref = 'unused/%2e%2e/../Shared/mixed.exp3.json'
    expression = {'Type': 'Live2D Expression', 'Parameters': [{'Id': 'ParamCheek', 'Value': 0.73, 'Blend': 'Add'}]}
    for file in ['../Shared/mixed.exp3.json', 'expressions/loose.exp3.json', 'expressions/开心.exp3.json']:
        path = model_dir / file
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(expression))
    # Both URLs succeed, so a wrong native selection would silently display different parameters.
    native_file = model_dir / 'unused/Shared/mixed.exp3.json'
    native_file.parent.mkdir(parents=True)
    shutil.copyfile(model_dir / 'expressions/exp_02.exp3.json', native_file)
    config['FileReferences']['Expressions'] += [
        {'Name': 'happy_custom', 'File': direct_ref},
        {'Name': 'loose', 'File': 'expressions/exp_02.exp3.json'},
        {'Name': 'joy', 'File': 'expressions/开心.exp3.json'},
        {'Name': 'joy_开心', 'File': 'expressions/开心.exp3.json'},
    ]
    (item / entry).write_text(json.dumps(config))
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    reserved = roles['猫娘'][NAME]['_reserved']
    reserved['avatar'].update(asset_source='steam_workshop', asset_source_id='200')
    reserved['avatar']['live2d']['model_path'] = entry
    reserved['touch_set'] = {'Nested': {'default': {'motions': [], 'expressions': ['开心']}}}
    cfg.save_characters(roles)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page()
            route = '/model_manager' if scenario == 'manager-touch' else '/workshop-host'
            page.goto(url + route + '?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + entry}, timeout=60000)
            page.wait_for_function("!window.live2dManager.hasActiveActionMotion()", timeout=15000)
            if scenario.endswith('-touch'):
                skip = page.locator('#neko-page-tutorial-skip-btn')
                if skip.is_visible():
                    skip.click()
                page.evaluate('touchPage_open()')
                select = page.locator('.touch-config-overlay [data-hit-area-id="default"][data-type="expression"]')
                legacy = select.locator('input[value="开心"]')
                assert legacy.count() == 1 and legacy.is_checked()
                assert select.locator('input[value="loose"]').count() == 1
                select.locator('.multiselect-header').click()
                legacy.uncheck()
                select.locator('input[value="joy_开心"]').check()
                assert page.evaluate('saveTouchSetToServer()')
                assert cfg.load_characters()['猫娘'][NAME]['_reserved']['touch_set']['Nested']['default']['expressions'] == ['joy_开心']
                assert page.evaluate("window.live2dManager._playTouchSetAnimation('default')")
                assert page.evaluate("""() => {
                    const sdk = window.live2dManager.currentModel.internalModel.motionManager.expressionManager;
                    return sdk.currentExpression === sdk.expressions[sdk.getExpressionIndex('joy_开心')];
                }""")
            else:
                for file in [direct_ref, 'expressions/loose.exp3.json']:
                    assert page.evaluate("file => window.live2dManager.playExpression('happy', file)", file)
                    assert page.evaluate("window.live2dManager._manualExpressionParams") == expression['Parameters']
                assert page.evaluate("window.live2dManager.emotionMapping.expressions.joy") == ['expressions/开心.exp3.json']
                assert page.evaluate("window.live2dManager.playExpression('joy')")
                assert page.evaluate("""() => {
                    const sdk = window.live2dManager.currentModel.internalModel.motionManager.expressionManager;
                    return sdk.currentExpression === sdk.expressions[sdk.getExpressionIndex('joy_开心')];
                }""")
        finally:
            browser.close()


def test_manager_uploads_motion_to_previewed_workshop_entry(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    entry = 'Nested/mao_pro.model3.json'
    shutil.copytree(ROOT / 'static/mao_pro', (item / entry).parent)
    (item / 'A.model3.json').write_text('{}')
    (item / 'role.chara.json').write_text(json.dumps({'live2d': entry}))
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    reserved = roles['猫娘'][NAME]['_reserved']
    reserved['avatar'].update(asset_source='builtin', asset_source_id='')
    reserved['avatar']['live2d']['model_path'] = '/static/mao_pro/mao_pro.model3.json'
    cfg.save_characters(roles)
    upload = tmp_path / 'previewed.motion3.json'
    upload.write_text('{"Version":3,"Meta":{"Duration":0.1},"Curves":[]}')

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page()
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/static/mao_pro/mao_pro.model3.json'}, timeout=60000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            value = page.locator('#model-select option[data-item-id="200"]').first.get_attribute('value')
            page.locator('#model-select').select_option(value, force=True)
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + entry}, timeout=60000)
            assert page.evaluate('window.live2dManager._lastLoadedModelPath') == '/workshop/200/' + entry
            assert page.evaluate('''() => {
                const path = window.live2dManager._lastLoadedModelPath;
                return Live2DManager.workshopUploadFileUrl(path)
                    === '/api/live2d/upload_file/200?entry=' + encodeURIComponent('Nested/mao_pro.model3.json');
            }''')
            with page.expect_response(lambda r: r.request.method == 'POST' and '/api/live2d/upload_file/' in r.url) as posted:
                page.set_input_files('#motion-file-upload', str(upload))
            response = posted.value
            assert response.ok and response.json()['success'], response.text()
            assert 'entry=Nested' in response.request.url or 'entry=Nested%2Fmao_pro.model3.json' in response.request.url
            assert (item / 'Nested' / 'motions' / 'previewed.motion3.json').is_file()
            assert not (item / 'motions').exists()
            page.wait_for_function(
                'document.querySelector(\'#motion-select option[value="motions/previewed.motion3.json"]\')',
                timeout=15000,
            )
        finally:
            browser.close()


def test_manager_touch_lists_shared_expression_once(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    model_dir = item / 'Nested'
    shutil.copytree(ROOT / 'static/mao_pro', model_dir)
    entry = 'Nested/mao_pro.model3.json'
    config = json.loads((item / entry).read_text())
    config.pop('EmotionMapping', None)
    expression = {'Type': 'Live2D Expression', 'Parameters': [{'Id': 'ParamCheek', 'Value': 0.81, 'Blend': 'Add'}]}
    shared_encoded = '../Shared/happy%20face.exp3.json'
    shared_file = item / 'Shared' / 'happy face.exp3.json'
    shared_file.parent.mkdir(parents=True)
    shared_file.write_text(json.dumps(expression))
    for name in ('smile wide', 'smile%20wide'):
        shutil.copyfile(model_dir / 'expressions/exp_01.exp3.json', model_dir / 'expressions' / (name + '.exp3.json'))
    config['FileReferences']['Expressions'] = [
        {'Name': 'shared_happy', 'File': shared_encoded},
    ]
    (item / entry).write_text(json.dumps(config))
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    reserved = roles['猫娘'][NAME]['_reserved']
    reserved['avatar'].update(asset_source='steam_workshop', asset_source_id='200')
    reserved['avatar']['live2d']['model_path'] = entry
    reserved['touch_set'] = {'Nested': {'default': {'motions': [], 'expressions': []}}}
    cfg.save_characters(roles)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page()
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + entry}, timeout=60000)
            page.wait_for_function("!window.live2dManager.hasActiveActionMotion()", timeout=15000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            encoded_local = 'expressions/smile%2520wide.exp3.json'
            with page.expect_response(lambda r: r.request.method == 'POST' and '/api/live2d/emotion_mapping/' in r.url) as added:
                page.locator('#persistent-expression-select').select_option(encoded_local, force=True)
            assert added.value.ok and added.value.json()['success'], added.value.text()
            assert encoded_local in json.loads((item / entry).read_text())['EmotionMapping']['expressions']['常驻']
            page.locator('#expression-select').select_option(shared_encoded, force=True)
            page.locator('#play-expression-btn').click()
            page.wait_for_function("""() => {
                const sdk = window.live2dManager.currentModel.internalModel.motionManager.expressionManager;
                const index = sdk.definitions.findIndex(item => (item.File || item.file) === '../Shared/happy%20face.exp3.json');
                return index >= 0 && sdk.currentExpression === sdk.expressions[index];
            }""", timeout=10000)
            page.locator('#expression-select').select_option('expressions/smile%20wide.exp3.json', force=True)
            page.locator('#play-expression-btn').click()
            page.wait_for_function("""() => {
                const sdk = window.live2dManager.currentModel.internalModel.motionManager.expressionManager;
                const index = sdk.definitions.findIndex(item => (item.File || item.file) === 'expressions/smile%2520wide.exp3.json');
                return index >= 0 && sdk.currentExpression === sdk.expressions[index];
            }""", timeout=10000)
            page.locator('#expression-select').select_option('expressions/smile wide.exp3.json', force=True)
            page.locator('#play-expression-btn').click()
            page.wait_for_function("""() => {
                const sdk = window.live2dManager.currentModel.internalModel.motionManager.expressionManager;
                const index = sdk.definitions.findIndex(item => (item.File || item.file) === 'expressions/smile%20wide.exp3.json');
                return index >= 0 && sdk.currentExpression === sdk.expressions[index];
            }""", timeout=10000)
            page.evaluate('touchPage_open()')
            select = page.locator('.touch-config-overlay [data-hit-area-id="default"][data-type="expression"]')
            assert select.locator('input[value="happy%20face"]').count() == 0
            assert select.locator('input[value="happy face"]').count() == 1
            assert select.locator('input[value="shared_happy"]').count() == 1
            select.locator('.multiselect-header').click()
            select.locator('input[value="happy face"]').check()
            assert page.evaluate('saveTouchSetToServer()')
            assert cfg.load_characters()['猫娘'][NAME]['_reserved']['touch_set']['Nested']['default']['expressions'] == ['happy face']
            assert page.evaluate("window.live2dManager._playTouchSetAnimation('default')")
            assert page.evaluate("""() => {
                const sdk = window.live2dManager.currentModel.internalModel.motionManager.expressionManager;
                return sdk.currentExpression && !sdk.currentExpression._destroyed;
            }""")

            page.goto(url + '/workshop-host?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + entry}, timeout=60000)
            page.wait_for_function("!window.live2dManager.hasActiveActionMotion()", timeout=15000)
            assert page.evaluate("window.live2dManager._playTouchSetAnimation('default')")
            assert page.evaluate("""() => {
                const names = (window.live2dManager.fileReferences?.Expressions || []).map(item => item.Name);
                return names.includes('happy face') && !names.includes('happy%20face');
            }""")
            assert page.evaluate("""() => {
                const sdk = window.live2dManager.currentModel.internalModel.motionManager.expressionManager;
                return sdk.currentExpression && !sdk.currentExpression._destroyed;
            }""")
        finally:
            browser.close()


def test_manager_persistent_expression_shows_decoded_name_and_dedupes_raw_spelling(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    model_dir = item / 'Nested'
    shutil.copytree(ROOT / 'static/mao_pro', model_dir)
    entry = 'Nested/mao_pro.model3.json'
    config = json.loads((item / entry).read_text())
    config.pop('EmotionMapping', None)
    expression = {'Type': 'Live2D Expression', 'Parameters': [{'Id': 'ParamCheek', 'Value': 0.66, 'Blend': 'Add'}]}
    raw_name = 'expressions/开心.exp3.json'
    (model_dir / raw_name).write_text(json.dumps(expression))
    for name in ('smile wide', 'smile%20wide'):
        (model_dir / 'expressions' / (name + '.exp3.json')).write_text(json.dumps(expression))
    (item / entry).write_text(json.dumps(config))
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    reserved = roles['猫娘'][NAME]['_reserved']
    reserved['avatar'].update(asset_source='steam_workshop', asset_source_id='200')
    reserved['avatar']['live2d']['model_path'] = entry
    cfg.save_characters(roles)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + entry}, timeout=60000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            labels = page.evaluate("""() => [...document.querySelectorAll('#persistent-expression-select option')]
                .map(option => option.textContent).filter(Boolean)""")
            assert labels.count('smile wide') == 1
            assert labels.count('smile%20wide') == 1
            encoded_name = 'expressions/' + quote('开心.exp3.json')
            with page.expect_response(lambda r: r.request.method == 'POST' and '/api/live2d/emotion_mapping/' in r.url) as added:
                page.locator('#persistent-expression-select').select_option(encoded_name, force=True)
            assert added.value.ok and added.value.json()['success'], added.value.text()
            page.wait_for_function(
                "() => [...document.querySelectorAll('#persistent-list .persistent-item span')].some(node => node.textContent === '开心')"
            )
            labels = page.evaluate("[...document.querySelectorAll('#persistent-list .persistent-item span')].map(node => node.textContent)")
            assert '开心' in labels
            assert '%E5%BC%80%E5%BF%83' not in ''.join(labels)
            saved = json.loads((item / entry).read_text())['EmotionMapping']['expressions']['常驻']
            assert encoded_name in saved

            mapping = json.loads((item / entry).read_text())
            mapping['EmotionMapping']['expressions']['常驻'] = [raw_name]
            (item / entry).write_text(json.dumps(mapping))
            page.reload()
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + entry}, timeout=60000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            page.wait_for_function(
                "() => [...document.querySelectorAll('#persistent-list .persistent-item span')].some(node => node.textContent === '开心')"
            )
            page.locator('#persistent-expression-select').select_option(encoded_name, force=True)
            page.wait_for_function(
                "document.querySelector('#status-text')?.textContent === window.t('live2d.persistentExpressionExists')"
            )
            assert json.loads((item / entry).read_text())['EmotionMapping']['expressions']['常驻'] == [raw_name]
        finally:
            browser.close()


def test_manager_mode_switch_keeps_saved_workshop_entry(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    saved_entry = 'A.model3.json'
    declared_entry = 'B/B.model3.json'
    shutil.copytree(ROOT / 'static/mao_pro', item)
    shutil.copytree(ROOT / 'static/mao_pro', item / 'B')
    (item / saved_entry).write_text((item / 'mao_pro.model3.json').read_text())
    (item / declared_entry).write_text((item / 'B/mao_pro.model3.json').read_text())
    (item / 'role.chara.json').write_text(json.dumps({'live2d': declared_entry}))
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    avatar = roles['猫娘'][NAME]['_reserved']['avatar']
    avatar.update(asset_source='steam_workshop', asset_source_id=item.name)
    avatar['live2d']['model_path'] = saved_entry
    cfg.save_characters(roles)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + saved_entry}, timeout=60000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            previous_model = page.evaluate_handle('window.live2dManager.currentModel')
            page.locator('[data-model-type-tab="pngtuber"]').click()
            page.wait_for_function("() => document.getElementById('sidebar').classList.contains('mode-pngtuber')", timeout=15000)
            page.locator('[data-model-type-tab="live2d"]').click()
            page.wait_for_function(
                'previous => window.live2dManager.currentModel && window.live2dManager.currentModel !== previous',
                arg=previous_model,
                timeout=60000,
            )
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + saved_entry}, timeout=60000)
            assert page.evaluate('window.live2dManager._lastLoadedModelPath') == '/workshop/200/' + saved_entry
            with page.expect_response(lambda r: r.request.method == 'PUT' and '/api/characters/catgirl/l2d/' in r.url) as write:
                page.locator('#save-position-btn').click()
            assert write.value.ok and write.value.json()['success'], write.value.text()
            saved = cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']
            assert saved['live2d']['model_path'] == saved_entry
        finally:
            browser.close()


def test_manager_mode_switch_restores_nested_entry_missing_from_catalog(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    saved_entry = 'Nested/A.model3.json'
    shutil.copytree(ROOT / 'static/mao_pro', item / 'Nested')
    (item / saved_entry).write_text((item / 'Nested/mao_pro.model3.json').read_text())
    # Root listing stops here, so Nested stays out of the catalog. The root file
    # also shares the built-in mao_pro name, which must not steal the restore.
    (item / 'mao_pro.model3.json').write_text((item / 'Nested/mao_pro.model3.json').read_text())
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    avatar = roles['猫娘'][NAME]['_reserved']['avatar']
    avatar.update(asset_source='steam_workshop', asset_source_id=item.name)
    avatar['live2d']['model_path'] = saved_entry
    cfg.save_characters(roles)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + saved_entry}, timeout=60000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            catalog = page.request.get(url + '/api/live2d/models').json()
            assert not any(str(model.get('path') or '').endswith('/Nested/A.model3.json') for model in catalog)
            assert any(str(model.get('path') or '').endswith('/workshop/200/mao_pro.model3.json') for model in catalog)
            assert any(str(model.get('path') or '').endswith('/static/mao_pro/mao_pro.model3.json') for model in catalog)
            previous_model = page.evaluate_handle('window.live2dManager.currentModel')
            page.locator('[data-model-type-tab="pngtuber"]').click()
            page.wait_for_function("() => document.getElementById('sidebar').classList.contains('mode-pngtuber')", timeout=15000)
            page.locator('[data-model-type-tab="live2d"]').click()
            page.wait_for_function(
                'previous => window.live2dManager.currentModel && window.live2dManager.currentModel !== previous',
                arg=previous_model,
                timeout=60000,
            )
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + saved_entry}, timeout=60000)
            loaded = page.evaluate('window.live2dManager._lastLoadedModelPath')
            assert loaded == '/workshop/200/' + saved_entry
            assert loaded != '/static/mao_pro/mao_pro.model3.json'
            with page.expect_response(lambda r: r.request.method == 'PUT' and '/api/characters/catgirl/l2d/' in r.url) as write:
                page.locator('#save-position-btn').click()
            assert write.value.ok and write.value.json()['success'], write.value.text()
            saved = cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']
            assert saved['live2d']['model_path'] == saved_entry
            assert saved['asset_source_id'] == item.name
        finally:
            browser.close()


def test_manager_mode_switch_keeps_literal_percent_entry(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    saved_entry = 'Nested/smile%20wide.model3.json'
    shutil.copytree(ROOT / 'static/mao_pro', item / 'Nested')
    (item / saved_entry).write_text((item / 'Nested/mao_pro.model3.json').read_text())
    (item / 'mao_pro.model3.json').write_text((item / 'Nested/mao_pro.model3.json').read_text())
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    avatar = roles['猫娘'][NAME]['_reserved']['avatar']
    avatar.update(asset_source='steam_workshop', asset_source_id=item.name)
    avatar['live2d']['model_path'] = saved_entry
    cfg.save_characters(roles)
    encoded = '/workshop/200/' + quote(saved_entry)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': encoded}, timeout=60000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            catalog = page.request.get(url + '/api/live2d/models').json()
            assert not any('smile%2520wide.model3.json' in str(model.get('path') or '') for model in catalog)
            previous_model = page.evaluate_handle('window.live2dManager.currentModel')
            requests = []
            page.on('request', lambda req: requests.append(req.url) if 'model_files_by_id' in req.url else None)
            page.locator('[data-model-type-tab="pngtuber"]').click()
            page.wait_for_function("() => document.getElementById('sidebar').classList.contains('mode-pngtuber')", timeout=15000)
            page.locator('[data-model-type-tab="live2d"]').click()
            page.wait_for_function(
                'previous => window.live2dManager.currentModel && window.live2dManager.currentModel !== previous',
                arg=previous_model,
                timeout=60000,
            )
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': encoded}, timeout=60000)
            assert page.evaluate('window.live2dManager._lastLoadedModelPath') == encoded
            assert any('entry=Nested%2Fsmile%2520wide.model3.json' in request for request in requests)
            assert not any('entry=Nested%2Fsmile+wide.model3.json' in request for request in requests)
            with page.expect_response(lambda r: r.request.method == 'PUT' and '/api/characters/catgirl/l2d/' in r.url) as write:
                page.locator('#save-position-btn').click()
            assert write.value.ok and write.value.json()['success'], write.value.text()
            saved = cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']
            assert saved['live2d']['model_path'] == saved_entry
            assert saved['asset_source_id'] == item.name
        finally:
            browser.close()


def test_manager_mode_switch_keeps_catalog_percent_entry(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    saved_entry = 'Nested/smile%20wide.model3.json'
    declared_entry = 'B/B.model3.json'
    shutil.copytree(ROOT / 'static/mao_pro', item / 'Nested')
    shutil.copytree(ROOT / 'static/mao_pro', item / 'B')
    (item / 'Nested/mao_pro.model3.json').replace(item / saved_entry)
    (item / 'B/mao_pro.model3.json').replace(item / declared_entry)
    (item / 'role.chara.json').write_text(json.dumps({'live2d': declared_entry}))
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    avatar = roles['猫娘'][NAME]['_reserved']['avatar']
    avatar.update(asset_source='steam_workshop', asset_source_id=item.name)
    avatar['live2d']['model_path'] = saved_entry
    cfg.save_characters(roles)
    encoded = '/workshop/200/' + quote(saved_entry)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': encoded}, timeout=60000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            catalog = page.request.get(url + '/api/live2d/models').json()
            assert any(str(model.get('path') or '') == encoded for model in catalog)
            previous_model = page.evaluate_handle('window.live2dManager.currentModel')
            page.locator('[data-model-type-tab="pngtuber"]').click()
            page.wait_for_function("() => document.getElementById('sidebar').classList.contains('mode-pngtuber')", timeout=15000)
            page.locator('[data-model-type-tab="live2d"]').click()
            page.wait_for_function(
                'previous => window.live2dManager.currentModel && window.live2dManager.currentModel !== previous',
                arg=previous_model,
                timeout=60000,
            )
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': encoded}, timeout=60000)
            assert page.evaluate('window.live2dManager._lastLoadedModelPath') == encoded
            with page.expect_response(lambda r: r.request.method == 'PUT' and '/api/characters/catgirl/l2d/' in r.url) as write:
                page.locator('#save-position-btn').click()
            assert write.value.ok and write.value.json()['success'], write.value.text()
            saved = cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']
            assert saved['live2d']['model_path'] == saved_entry
            assert saved['asset_source_id'] == item.name
        finally:
            browser.close()


def test_manager_mode_switch_keeps_omitted_entry_when_other_item_shares_folder(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    other = root / '300'
    saved_entry = 'Nested/A.model3.json'
    shutil.copytree(ROOT / 'static/mao_pro', item / 'Nested')
    shutil.copytree(ROOT / 'static/mao_pro', other / 'Nested')
    (item / 'Nested/mao_pro.model3.json').replace(item / saved_entry)
    (item / 'mao_pro.model3.json').write_text((item / saved_entry).read_text())
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    avatar = roles['猫娘'][NAME]['_reserved']['avatar']
    avatar.update(asset_source='steam_workshop', asset_source_id=item.name)
    avatar['live2d']['model_path'] = saved_entry
    cfg.save_characters(roles)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + saved_entry}, timeout=60000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            catalog = page.request.get(url + '/api/live2d/models').json()
            assert not any(str(model.get('path') or '').endswith('/workshop/200/Nested/A.model3.json') for model in catalog)
            assert any(str(model.get('path') or '').endswith('/workshop/300/Nested/mao_pro.model3.json') for model in catalog)
            previous_model = page.evaluate_handle('window.live2dManager.currentModel')
            page.locator('[data-model-type-tab="pngtuber"]').click()
            page.wait_for_function("() => document.getElementById('sidebar').classList.contains('mode-pngtuber')", timeout=15000)
            page.locator('[data-model-type-tab="live2d"]').click()
            page.wait_for_function(
                'previous => window.live2dManager.currentModel && window.live2dManager.currentModel !== previous',
                arg=previous_model,
                timeout=60000,
            )
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + saved_entry}, timeout=60000)
            assert page.evaluate('window.live2dManager._lastLoadedModelPath') == '/workshop/200/' + saved_entry
            with page.expect_response(lambda r: r.request.method == 'PUT' and '/api/characters/catgirl/l2d/' in r.url) as write:
                page.locator('#save-position-btn').click()
            assert write.value.ok and write.value.json()['success'], write.value.text()
            saved = cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']
            assert saved['live2d']['model_path'] == saved_entry
            assert saved['asset_source_id'] == item.name
        finally:
            browser.close()


def test_manager_pngtuber_restores_relative_local_live2d(full_manager_app, tmp_path):
    from playwright.sync_api import sync_playwright

    url, cfg, _ = full_manager_app
    custom = cfg.live2d_dir / 'Custom'
    other = cfg.live2d_dir / 'AaaOther'
    shutil.copytree(ROOT / 'static/mao_pro', custom)
    shutil.copytree(ROOT / 'static/mao_pro', other)
    (custom / 'mao_pro.model3.json').replace(custom / 'Custom.model3.json')
    (other / 'mao_pro.model3.json').replace(other / 'AaaOther.model3.json')
    roles = cfg.load_characters()
    avatar = roles['猫娘'][NAME]['_reserved']['avatar']
    avatar.update(
        model_type='pngtuber',
        asset_source='local_imported',
        asset_source_id='',
        pngtuber={'idle_image': '/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat1.webp'},
    )
    avatar['live2d']['model_path'] = 'Custom/Custom.model3.json'
    cfg.save_characters(roles)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(
                "() => document.getElementById('sidebar')?.classList.contains('mode-pngtuber')",
                timeout=60000,
            )
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            page.locator('[data-model-type-tab="live2d"]').click()
            page.wait_for_function(
                MODEL_READY,
                arg={'kind': 'live2d', 'url': '/user_live2d/Custom/Custom.model3.json'},
                timeout=60000,
            )
            assert page.evaluate('window.live2dManager._lastLoadedModelPath') == '/user_live2d/Custom/Custom.model3.json'
            selected = page.evaluate('''() => {
                const select = document.getElementById('model-select');
                return select?.options[select.selectedIndex]?.dataset?.modelPath || '';
            }''')
            assert selected == '/user_live2d/Custom/Custom.model3.json'
            with page.expect_response(lambda r: r.request.method == 'PUT' and '/api/characters/catgirl/l2d/' in r.url) as write:
                page.locator('#save-position-btn').click()
            assert write.value.ok and write.value.json()['success'], write.value.text()
            saved = cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']
            assert saved['live2d']['model_path'] == 'Custom/Custom.model3.json'
        finally:
            browser.close()


def test_manager_catalog_percent_entry_is_not_duplicated(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    saved_entry = 'Nested/smile%20wide.model3.json'
    declared_entry = 'B/B.model3.json'
    shutil.copytree(ROOT / 'static/mao_pro', item / 'Nested')
    shutil.copytree(ROOT / 'static/mao_pro', item / 'B')
    (item / 'Nested/mao_pro.model3.json').replace(item / saved_entry)
    (item / 'B/mao_pro.model3.json').replace(item / declared_entry)
    (item / 'role.chara.json').write_text(json.dumps({'live2d': declared_entry}))
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    avatar = roles['猫娘'][NAME]['_reserved']['avatar']
    avatar.update(asset_source='steam_workshop', asset_source_id=item.name)
    avatar['live2d']['model_path'] = saved_entry
    cfg.save_characters(roles)
    encoded = '/workshop/200/' + quote(saved_entry)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': encoded}, timeout=60000)
            matching = page.evaluate('''(encoded) => [...document.getElementById('model-select').options]
                .filter(option => option.dataset.modelPath === encoded)
                .map(option => option.dataset.itemId || '')''', encoded)
            assert matching == ['200']
        finally:
            browser.close()


def test_manager_plays_selected_same_name_shared_expression(full_manager_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright
    from utils import frontend_utils

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    model_dir = item / 'Nested'
    shutil.copytree(ROOT / 'static/mao_pro', model_dir)
    entry = 'Nested/mao_pro.model3.json'
    config = json.loads((item / entry).read_text())
    config.pop('EmotionMapping', None)
    shared_file = item / 'Shared' / 'happy face.exp3.json'
    shared_file.parent.mkdir(parents=True)
    shared_file.write_text(json.dumps({
        'Type': 'Live2D Expression',
        'Parameters': [{'Id': 'ParamCheek', 'Value': 0.81, 'Blend': 'Add'}],
    }))
    (model_dir / 'expressions' / 'happy face.exp3.json').write_text(json.dumps({
        'Type': 'Live2D Expression',
        'Parameters': [{'Id': 'ParamCheek', 'Value': 0.11, 'Blend': 'Add'}],
    }))
    config['FileReferences']['Expressions'] = [
        {'Name': 'shared_happy', 'File': '../Shared/happy%20face.exp3.json'},
    ]
    (item / entry).write_text(json.dumps(config))
    monkeypatch.setattr(frontend_utils, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    roles = cfg.load_characters()
    reserved = roles['猫娘'][NAME]['_reserved']
    reserved['avatar'].update(asset_source='steam_workshop', asset_source_id='200')
    reserved['avatar']['live2d']['model_path'] = entry
    cfg.save_characters(roles)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page()
            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'live2d', 'url': '/workshop/200/' + entry}, timeout=60000)
            page.wait_for_function("!window.live2dManager.hasActiveActionMotion()", timeout=15000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            page.locator('#expression-select').select_option('../Shared/happy%20face.exp3.json', force=True)
            page.locator('#play-expression-btn').click()
            page.wait_for_function("""() => {
                const sdk = window.live2dManager.currentModel.internalModel.motionManager.expressionManager;
                const index = sdk.definitions.findIndex(item => (item.File || item.file) === '../Shared/happy%20face.exp3.json');
                return index >= 0 && sdk.currentExpression === sdk.expressions[index];
            }""", timeout=10000)
            page.locator('#expression-select').select_option('expressions/happy face.exp3.json', force=True)
            page.locator('#play-expression-btn').click()
            page.wait_for_function("""() => {
                const sdk = window.live2dManager.currentModel.internalModel.motionManager.expressionManager;
                const index = sdk.definitions.findIndex(item => (item.File || item.file) === 'expressions/happy%20face.exp3.json');
                return index >= 0 && sdk.currentExpression === sdk.expressions[index];
            }""", timeout=10000)
        finally:
            browser.close()


@pytest.mark.parametrize('full_manager_app', ['audio'], indirect=True)
@pytest.mark.parametrize('kind', ['live2d', 'vrm'])
def test_imported_preview_obeys_existing_audio_mode_lock(full_manager_app, tmp_path, kind):
    from playwright.sync_api import sync_playwright

    url, cfg, applied = full_manager_app
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        page = browser.new_page(locale='zh-CN', viewport={'width': 1280, 'height': 900})
        try:
            page.goto(url + '/model_manager?lanlan_name=' + NAME)
            page.wait_for_function("document.querySelector('#model-workshop-panel')?.dataset.mounted === 'true'", timeout=90000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            # Use the real voice-status route and real marked-active manager;
            # neither the page guard nor model-preview receiver is replaced.
            status = page.request.get(url + '/api/characters/catgirl/' + NAME + '/voice_mode_status').json()
            assert status['is_voice_mode'] is True
            legacy_import_and_preview(page, url, real_package(tmp_path, kind), kind)
            page.wait_for_function("document.querySelector('#status-text')?.textContent === window.t('live2d.cannotChangeModelInVoiceMode')")
            assert page.evaluate('window.live2dManager._lastLoadedModelPath') == '/static/mao_pro/mao_pro.model3.json'
            assert cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']['asset_source'] == 'builtin'
            assert applied == []
            page.screenshot(path=str(tmp_path / ('audio-locked-' + kind + '.png')), timeout=10000)
        finally:
            browser.close()


def test_steam_nested_vrm_apply_reopen_save_and_home_render(full_manager_app, tmp_path, monkeypatch):
    """A deeply nested Steam VRM with special characters loads in manager, saves, maps emotions, and renders at home."""
    from playwright.sync_api import sync_playwright
    from services.model_workshop import steam

    source = ROOT / 'static/vrm/sister1.0.vrm'
    if not source.is_file():
        pytest.skip('Unpacked repository VRM resource is required for GPU acceptance')

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    entry = '测试 model/Nested/100%20 Avatar..v2.vrm'
    item = root / '200'
    target = item / entry
    target.parent.mkdir(parents=True)
    shutil.copyfile(source, target)
    decoy = root / '300' / '100%20 Avatar..v2.vrm'
    decoy.parent.mkdir(parents=True)
    shutil.copyfile(source, decoy)

    monkeypatch.setattr(steam, 'get_workshop_library_roots', lambda: [])
    monkeypatch.setattr(steam, 'register_workshop_roots_from_items', lambda items: None)
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    monkeypatch.setattr(vrm_router, '_resolve_workshop_search_dir', lambda: str(root))
    monkeypatch.setattr(vrm_router, 'get_steam_workshop_path', lambda: str(root))
    monkeypatch.setattr(vrm_router, 'get_subscribed_workshop_items', AsyncMock(return_value={
        'success': True,
        'items': [
            {'installedFolder': str(root / '300'), 'publishedFileId': '300'},
            {'installedFolder': str(item), 'publishedFileId': '200'},
        ],
    }))

    proof, result = steam.resolve_install(cfg, '200', 12, item)
    assert proof.entry == entry
    encoded_url = result['url']
    raw_path = f'/workshop/200/{entry}'
    roles = cfg.load_characters()
    avatar = roles['猫娘'][NAME]['_reserved']['avatar']
    avatar.update(
        model_type='live3d',
        live3d_sub_type='vrm',
        asset_source='steam_workshop',
        asset_source_id='200',
        vrm={'model_path': raw_path},
    )
    cfg.save_characters(roles)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(locale='zh-CN', viewport={'width': 1280, 'height': 900})
            page_errors = []
            not_found = []
            page.on('pageerror', lambda err: page_errors.append(str(err)))
            page.on('response', lambda resp: not_found.append(resp.url) if resp.status == 404 and '/workshop/' in resp.url else None)

            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'vrm', 'url': encoded_url}, timeout=60000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            assert page.locator('#vrm-model-select option:checked').get_attribute('data-path') == raw_path

            # Switch away to PNGTuber and back to Live3D: must restore item 200, not item 300.
            page.locator('[data-model-type-tab="pngtuber"]').click()
            page.wait_for_function("() => document.getElementById('sidebar').classList.contains('mode-pngtuber')", timeout=15000)
            page.locator('[data-model-type-tab="live3d"]').click()
            page.wait_for_function(
                "expected => document.querySelector('#vrm-model-select option:checked')?.getAttribute('data-path') === expected",
                arg=raw_path,
                timeout=30000,
            )
            page.wait_for_function(MODEL_READY, arg={'kind': 'vrm', 'url': encoded_url}, timeout=60000)
            assert page.locator('#vrm-model-select option:checked').get_attribute('data-path') == raw_path

            with page.expect_response(lambda r: r.request.method == 'PUT' and '/api/characters/catgirl/l2d/' in r.url) as write:
                page.locator('#save-position-btn').click()
            assert write.value.ok and write.value.json()['success'], write.value.text()
            saved = cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']
            assert saved['vrm']['model_path'] == raw_path
            assert saved['asset_source'] == 'steam_workshop'
            assert saved['asset_source_id'] == '200'

            # Deeply nested Steam VRM must also be discoverable when saving its emotion mapping.
            mapping_url = url + '/api/model/vrm/emotion_mapping/' + quote(Path(entry).stem, safe='')
            saved_map = page.request.post(mapping_url, data={'happy': ['joy']})
            assert saved_map.ok and saved_map.json()['success'], saved_map.text()
            assert page.request.get(mapping_url).json()['config'] == {'happy': ['joy']}

            page.goto(url + '/workshop-host?lanlan_name=' + quote(NAME))
            page.wait_for_function(MODEL_READY, arg={'kind': 'vrm', 'url': encoded_url}, timeout=60000)
            assert not page_errors, page_errors
            assert not not_found, not_found
        finally:
            browser.close()


@pytest.mark.parametrize(
    ('entry', 'initial_saved_encoded', 'expected_saved_encoded'),
    [
        ('测试 model/Models/100%20 Avatar..v2.pmx', True, True),
        ('测试 model/Models/Avatar#1.pmx', True, False),
    ],
)
def test_steam_mmd_special_names_apply_reopen_save_and_home_render(
    full_manager_app, tmp_path, monkeypatch, entry, initial_saved_encoded, expected_saved_encoded
):
    """Steam MMD models with literal %xx or legacy encoded saves load, reselect, save, map emotions, and render at home."""
    from playwright.sync_api import sync_playwright
    from services.model_workshop import steam

    source_dir = ROOT / 'static/mmd/Miku'
    if not (source_dir / 'Miku.pmx').is_file():
        pytest.skip('Unpacked repository MMD resource is required for GPU acceptance')

    url, cfg, _ = full_manager_app
    root = tmp_path / '4099310'
    item = root / '200'
    target = item / entry
    shutil.copytree(source_dir, target.parent)
    (target.parent / 'Miku.pmx').replace(target)
    decoy_dir = root / '300' / 'Models'
    shutil.copytree(source_dir, decoy_dir)
    (decoy_dir / 'Miku.pmx').replace(decoy_dir / Path(entry).name)

    monkeypatch.setattr(steam, 'get_workshop_library_roots', lambda: [])
    monkeypatch.setattr(steam, 'register_workshop_roots_from_items', lambda items: None)
    monkeypatch.setattr(cfg, 'workshop_dir', root)
    monkeypatch.setattr(mmd_router, 'get_subscribed_workshop_items', AsyncMock(return_value={
        'success': True,
        'items': [
            {'installedFolder': str(root / '300'), 'publishedFileId': '300'},
            {'installedFolder': str(item), 'publishedFileId': '200'},
        ],
    }))

    proof, result = steam.resolve_install(cfg, '200', 12, item)
    assert proof.entry == entry
    encoded_url = result['url']
    raw_path = f'/workshop/200/{entry}'
    initial_saved = encoded_url if initial_saved_encoded else raw_path
    expected_saved = encoded_url if expected_saved_encoded else raw_path

    roles = cfg.load_characters()
    avatar = roles['猫娘'][NAME]['_reserved']['avatar']
    avatar.update(
        model_type='live3d',
        live3d_sub_type='mmd',
        asset_source='steam_workshop',
        asset_source_id='200',
        mmd={'model_path': initial_saved},
    )
    cfg.save_characters(roles)

    mmd_ready = '''expectedRequestUrl => {
        const manager = window.mmdManager;
        const path = manager?.currentModel?.url;
        const canvas = manager?.renderer?.domElement;
        const visible = manager?.currentModel?.mesh?.visible;
        const rect = canvas?.getBoundingClientRect();
        const requestUrl = path && window.MMDCore ? window.MMDCore.toRequestUrl(path) : '';
        return requestUrl === expectedRequestUrl
            && visible && manager?._modelLoadState === 'ready' && !manager._isLoadingModel
            && rect?.width > 0 && rect?.height > 0 && Number(getComputedStyle(canvas).opacity) >= 0.99
            && manager.renderer?.info?.render?.calls > 0;
    }'''

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chromium')
        try:
            page = browser.new_page(locale='zh-CN', viewport={'width': 1280, 'height': 900})
            page_errors = []
            not_found = []
            page.on('pageerror', lambda err: page_errors.append(str(err)))
            page.on('response', lambda resp: not_found.append(resp.url) if resp.status == 404 and '/workshop/' in resp.url else None)

            page.goto(url + '/model_manager?lanlan_name=' + quote(NAME))
            page.wait_for_function(mmd_ready, arg=encoded_url, timeout=60000)
            skip = page.locator('#neko-page-tutorial-skip-btn')
            if skip.is_visible():
                skip.click()
            assert page.locator('#vrm-model-select option:checked').get_attribute('data-path') == expected_saved

            # Switch away to PNGTuber and back to Live3D: must restore item 200, not item 300.
            previous_mesh = page.evaluate_handle('window.mmdManager.currentModel.mesh')
            page.locator('[data-model-type-tab="pngtuber"]').click()
            page.wait_for_function("() => document.getElementById('sidebar').classList.contains('mode-pngtuber')", timeout=15000)
            page.locator('[data-model-type-tab="live3d"]').click()
            page.wait_for_function(
                'prev => window.mmdManager?.currentModel?.mesh && window.mmdManager.currentModel.mesh !== prev',
                arg=previous_mesh,
                timeout=60000,
            )
            page.wait_for_function(mmd_ready, arg=encoded_url, timeout=60000)
            assert page.locator('#vrm-model-select option:checked').get_attribute('data-path') == expected_saved

            with page.expect_response(lambda r: r.request.method == 'PUT' and '/api/characters/catgirl/l2d/' in r.url) as write:
                page.locator('#save-position-btn').click()
            assert write.value.ok and write.value.json()['success'], write.value.text()
            saved = cfg.load_characters()['猫娘'][NAME]['_reserved']['avatar']
            assert saved['mmd']['model_path'] == expected_saved
            assert saved['asset_source'] == 'steam_workshop'
            assert saved['asset_source_id'] == '200'

            saved_map = page.request.post(url + '/api/model/mmd/emotion_mapping', data={
                'model': Path(entry).stem,
                'model_url': expected_saved,
                'mapping': {'happy': ['笑い']},
            })
            assert saved_map.ok and saved_map.json()['success'], saved_map.text()

            page.goto(url + '/workshop-host?lanlan_name=' + quote(NAME))
            page.wait_for_function(mmd_ready, arg=encoded_url, timeout=60000)
            assert not page_errors, page_errors
            assert not not_found, not_found
        finally:
            browser.close()
