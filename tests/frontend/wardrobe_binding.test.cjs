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
        window, URL, savingInProgress: false, linkedTarget: null,
        t: key => key, showConfirm: async () => false,
        location: { href: 'https://example.test/model_manager?lanlan_name=A' },
        history: { replaceState: (_, title, url) => events.push(url.search) },
        document: { getElementById: () => null },
        sendMessageToMainPage: (event, data) => events.push([event, data.lanlan_name]),
        rememberModelManagerCharacterNameFallback: () => {},
        captureSettingsSnapshot: () => ({}),
        loadCurrentCharacterModel: async () => events.push(window._modelManagerCharacterName),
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
    const ctx = { window: {}, vrmModelSelect: { options: [] },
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
            linkedTarget: 'B', characterName: 'B', effectiveLive3dSubType: '',
            modelData: { ...identity, mmd_animation: 'A', mmd_idle_animation: ['A'],
                idle_animation: ['A'], vrm_animation: 'A', live2d_idle_animation: 'A' },
            modelSelect: { selectedIndex: 0, options: [{getAttribute: () => '{"idle_image":"new.png","scale":3}'}] },
            RequestHelper: { fetchJson: async (url, options) => {
                if (!options) return { '猫娘': { B: { pngtuber: {scale: 2, offset_x: 17} } } };
                writes.push([url, JSON.parse(options.body)]);
                return { success: true };
            } },
            createModelSaveResult: status => status,
        };
        assert.equal(await vm.runInNewContext('(async () => {' + code + '})()', ctx), 'ok');
        assert.deepEqual(writes, [['/api/characters/catgirl/l2d/B', identity.pngtuber
            ? {pngtuber: {idle_image:'new.png', scale:2, offset_x:17}} : identity]]);
    }
});
