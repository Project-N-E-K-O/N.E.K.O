const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../../static/js/model_manager/page-controller.js'), 'utf8');
function section(start, end) {
    const from = source.indexOf(start);
    const to = source.indexOf(end, from);
    assert.ok(from >= 0 && to > from);
    return source.slice(from, to);
}

test('cancel leaves the URL and pending reload intact, confirmation notifies A before loading B', async () => {
    const events = [];
    const window = { _modelManagerCharacterName: 'A', _modelManagerHasSaved: true, hasUnsavedChanges: true };
    const ctx = {
        window, URL, savingInProgress: false, characterLoading: false, characterRevision: 0, linkedTarget: null, linkedUid: null,
        t: key => key, showConfirm: async () => false,
        location: { href: 'https://example.test/model_manager?lanlan_name=A' },
        history: { replaceState: (_, title, url) => events.push(url.search) },
        document: { getElementById: () => null },
        sendMessageToMainPage: (event, data) => events.push([event, data.lanlan_name]),
        rememberModelManagerCharacterNameFallback: () => {},
        captureSettingsSnapshot: () => ({}),
        loadCurrentCharacterModel: async () => { events.push(window._modelManagerCharacterName); return true; },
    };
    vm.runInNewContext(section('window.previewWardrobeCharacter =', 'async function loadCurrentCharacterModel'), ctx);
    assert.equal(await window.previewWardrobeCharacter('B'), false);
    assert.deepEqual(events, []);
    assert.equal(window._modelManagerCharacterName, 'A');
    ctx.showConfirm = async () => true;
    await window.previewWardrobeCharacter('B');
    assert.deepEqual(events, [['reload_model', 'A'], '?lanlan_name=B', 'B']);
});

test('retained VRM does not displace active MMD', () => {
    const lookup = (_, key) => key;
    const ctx = { window: new EventTarget(), vrmModelSelect: { options: [] },
        ModelPathHelper: { findMmdOption: lookup, findVrmOption: lookup } };
    vm.runInNewContext(section('window.wardrobeSavedOptions =', 'window.wardrobeSaving ='), ctx);
    const avatar = { vrm: 'old.vrm', mmd: { model_path: 'active.pmx' }, live3d_sub_type: 'mmd' };
    const options = ctx.window.wardrobeSavedOptions({ _reserved: { avatar } }, 'live3d');
    assert.deepEqual(Array.from(options), ['active.pmx', 'old.vrm']);
});

test('cross-card binding writes identity only, preserving destination PNG placement', async () => {
    const code = section('const linking = linkedTarget === characterName;', 'let lightingResult = null;');
    for (const identity of [{ mmd: 'a.pmx' }, { vrm: 'b.vrm' }, { live2d: 'c' }, { pngtuber: { idle_image:'new.png' } }]) {
        const writes = [];
        const ctx = {
            document: {getElementById: () => null}, positionPath: '',
            savingModelType: identity.pngtuber ? 'pngtuber' : identity.live2d ? 'live2d' : 'live3d',
            captureSettingsSnapshot: () => ({}),
            linkedTarget: 'B', linkedUid: 'uid-b', characterName: 'B', effectiveLive3dSubType: '',
            modelData: { ...identity, mmd_animation: 'A', mmd_idle_animation: ['A'],
                idle_animation: ['A'], vrm_animation: 'A', live2d_idle_animation: 'A' },
            modelSelect: { selectedIndex: 0, options: [{getAttribute: () => '{"idle_image":"new.png","scale":3}'}] },
            RequestHelper: { fetchJson: async (url, options) => {
                if (!options) return { '猫娘': { B: { pngtuber: {scale: 2, offset_x: 17} } } };
                writes.push([url, JSON.parse(options.body)]);
                return { success: true };
            } },
            createModelSaveResult: (status, message, details) => {
                assert.equal(details.characterName, 'B');
                return status;
            },
        };
        assert.equal(await vm.runInNewContext('(async () => {' + code + '})()', ctx), 'ok');
        assert.deepEqual(writes, [['/api/characters/catgirl/l2d/B', { expected_character_uid:'uid-b',
            ...(identity.pngtuber ? {pngtuber: {idle_image:'new.png', scale:3}, preserve_pngtuber_placement:true} : identity) }]]);
    }
});

test('startup gates card selection and same-card links preserve placement', async () => {
    const window = { _modelManagerCharacterName: 'A' };
    const ctx = { window, savingInProgress: false, characterLoading: true, linkedTarget: null, linkedUid: null, markModelChangedForCardFacePrompt() {} };
    vm.runInNewContext(section('window.previewWardrobeCharacter =', 'async function loadCurrentCharacterModel'), ctx);
    assert.equal(await window.previewWardrobeCharacter('B'), false);
    ctx.characterLoading = false;
    assert.equal(await window.previewWardrobeCharacter('A', true, 'uid-a'), true);
    assert.equal(ctx.linkedUid, 'uid-a');
    assert.equal(ctx.linkedTarget, 'A');
    assert.equal(window._modelManagerCharacterName, 'A');
});

test('change dispatch can await the actual model load instead of native cancellation status', async () => {
    const bridge = fs.readFileSync(path.join(__dirname, '../../static/js/model_manager/page-bridge.js'), 'utf8');
    const ctx = { window: {}, Event };
    vm.runInNewContext(bridge.slice(bridge.indexOf('function dispatchModelManagerChange('),
        bridge.indexOf('async function suppressModelManagerChange(')), ctx);
    let finish;
    const target = new EventTarget();
    target.addEventListener('change', event => {
        event.modelLoad = new Promise(resolve => { finish = resolve; });
    });
    const result = ctx.dispatchModelManagerChange(target, {waitForLoad: true, suppress: true});
    assert.ok(result instanceof Promise);
    finish(false);
    assert.equal(await result, false);
});

test('reset lighting updates both renderers, controls and dirty state', () => {
    const {createModelManagerLightingMmdControls} = require('../../static/js/model_manager/lighting-mmd-controls.js');
    const fields = {};
    for (const key of ['vrm-reset-lighting','mmd-reset-lighting','ambient-light-slider','ambient-light-value',
        'vrm-outline-width-slider','vrm-outline-width-value','mmd-tonemapping-select','mmd-exposure-slider',
        'mmd-exposure-value','mmd-ambient-intensity-slider','mmd-outline-toggle']) {
        fields[key] = Object.assign(new EventTarget(), {style:{}});
    }
    const vrm = {ambientLight:{}, mainLight:{}, fillLight:{}, rimLight:{}};
    const win = {VRM_DEFAULT_LIGHTING:{ambient:0.45}, mmdManager:{applySettings(s){ this.settings = s; }}};
    const controls = createModelManagerLightingMmdControls({window:win, document:{getElementById:id=>fields[id]},
        getVrmManager:()=>vrm, getCurrentModelType:()=>'live3d', getCurrentLive3dSubType:()=>'vrm',
        localStorage:{getItem:()=>null,setItem(){}}, setTimeout:()=>assert.fail('unexpected retry')});
    controls.bindVrmLightingControls();
    controls.setupMmdControlBindings();
    fields['vrm-reset-lighting'].dispatchEvent(new Event('click'));
    assert.equal(vrm.ambientLight.intensity,0.45);
    assert.equal(fields['vrm-outline-width-value'].textContent,'1.00');
    assert.equal(win.hasUnsavedChanges,true);
    win.hasUnsavedChanges = false;
    fields['mmd-reset-lighting'].dispatchEvent(new Event('click'));
    assert.deepEqual(win.mmdManager.settings.rendering,{toneMapping:7,exposure:1,outline:true});
    assert.equal(fields['mmd-exposure-value'].textContent,'1.00');
    assert.equal(win.hasUnsavedChanges,true);
});

test('ready morphs survive a late initial timeout for the same MMD selection', async () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/mmd_emotion_manager.js'), 'utf8');
    let timeout;
    const ctx = { currentSelectionId: 1, readyMorphRevision: 0, availableMorphs: [],
        getMorphsFromParentWindow: () => new Promise(resolve => { timeout = resolve; }) };
    const start = src.indexOf('async function loadModelMorphs(');
    vm.runInNewContext(src.slice(start, src.indexOf('\n    }', start) + 6), ctx);
    const initial = ctx.loadModelMorphs('model', 1);
    ctx.readyMorphRevision++;
    ctx.availableMorphs = ['custom'];
    timeout(null);
    assert.equal(await initial, true);
    assert.deepEqual(ctx.availableMorphs, ['custom']);
});

test('ordinary saves of new models do not require a model-only link', async () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/model_manager/wardrobe.js'), 'utf8');
    const ctx = { window: {}, target: 'B', switching: false, family: () => 'live3d',
        selector: () => ({disabled: false}), location: {search:'?lanlan_name=B'}, URLSearchParams,
        currentChoice: () => ({group:{}}), roster:{B:{}} };
    vm.runInNewContext(src.slice(src.indexOf('window.wardrobeCanSave ='),src.indexOf('function openCards(')),ctx);
    assert.equal(await ctx.window.wardrobeCanSave('live3d'), true);
    ctx.switching = true;
    assert.equal(await ctx.window.wardrobeCanSave('live3d'), null);
});

test('cancelled MMD selection cannot clear a newer preview or disable its save button', async () => {
    const start = source.indexOf('const switchGeneration = modelDisplaySwitchGeneration;', source.indexOf('async function handleSelectedVrmModel('));
    const code = source.slice(start, source.indexOf('                } else {', start));
    for (const type of ['live2d', 'pngtuber', 'live3d']) {
        let finish;
        const ctx = {modelDisplaySwitchGeneration: 1, mmdModelLoadGeneration: 1,
            mmdModelSelect: {}, e: {}, isSuppressedModelManagerChangeEvent: () => true,
            dispatchModelManagerChange: () => new Promise(resolve => {finish = resolve;}),
            currentModelType: 'live3d', currentLive3dSubType: 'mmd', isCurrentSelection: () => true,
            savePositionBtn: {disabled: false}};
        const result = vm.runInNewContext('(async () => {' + code + '})()', ctx);
        ctx.currentModelType = type;
        ctx.modelDisplaySwitchGeneration++;
        ctx.currentModelInfo = {name: 'new'};
        finish(false);
        assert.equal(await result, false);
        assert.equal(ctx.currentModelInfo.name, 'new');
        assert.equal(ctx.savePositionBtn.disabled, false);
    }
});

test('a superseded VRM job does not block the active selection', () => {
    const ctx = {window:{}, savingInProgress:false, characterLoading:false, currentModelType:'live3d',
        vrmSelectionLoad:{}, vrmSelectionLoads:new Set([{}, {}])};
    vm.runInNewContext(section('window.wardrobeSaving =', 'window.previewWardrobeCharacter ='), ctx);
    assert.equal(ctx.window.wardrobeSaving(), true);
    ctx.vrmSelectionLoad = null;
    assert.equal(ctx.window.wardrobeSaving(), false);
});

test('a timeout reading a cloud summary cannot commit an empty result', async () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/cloudsave_manager.js'), 'utf8');
    const ctx = {fetch:async () => ({ok:true, json:async () => { throw new Error('timeout'); }})};
    vm.runInNewContext(src.slice(src.indexOf('async function requestJson('), src.indexOf('async function fetchCharacterDetail(')), ctx);
    await assert.rejects(ctx.requestJson('/summary'), /timeout/);
});

test('embedded morphs require the selected model path, not just a matching basename', () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/mmd_emotion_manager.js'), 'utf8');
    const ctx = {inlineFrame:{}, getHost:()=>({mmdManager:{currentModel:{url:'/b/model.pmx'}}}),
        currentModelInfo:{path:'/a/model.pmx'}, URL, window:{location:{href:'https://example.test/'}}};
    vm.runInNewContext(src.slice(src.indexOf('function hostMatchesSelection('), src.indexOf('function getMorphsFromParentWindow(')), ctx);
    assert.equal(ctx.hostMatchesSelection(), false);
    ctx.currentModelInfo.url = 'https://example.test/b/model.pmx';
    assert.equal(ctx.hostMatchesSelection(), true);
});

test('wardrobe storage follows UID across renames and rejects a stale write', () => {
    const src = fs.readFileSync(path.join(__dirname, '../../static/js/model_manager/wardrobe.js'), 'utf8');
    const values = new Map([['neko.wardrobe.live2d.v1:A', JSON.stringify([{card:'A',name:'A',keys:['skin']}])]]);
    const ctx = {roster:{A:{character_uid:'u1'}}, family:()=> 'live2d',
        localStorage:{getItem:key=>values.get(key) ?? null,setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k)}};
    vm.runInNewContext(src.slice(src.indexOf('const cardUid ='),src.indexOf('function thumbnail(')),ctx);
    const old = ctx.readGroups('A');
    ctx.roster = {B:{character_uid:'u1'},A:{character_uid:'u2'}};
    assert.equal(ctx.readGroups('B').entries[0].card,'B');
    assert.equal(ctx.readGroups('A').entries.length,0);
    values.set(old.key,'[]');
    assert.throws(()=>ctx.writeGroups(old,old.entries), /another window/);
    assert.equal(values.get(old.key),'[]');
});
