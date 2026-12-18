// The desktop shell's settings as the read/write layer names them
// (frontend/app-shell/src/settings/app-settings-desktop-keys.ts), and the stand-in shell the browser tests
// inject (tests/frontend/settings_fake_shell.js).
//
// The table is what the "values come from the shell" source runs on: for every key, how
// it is read out of the shell's snapshot, what gets sent when it is written, and on which
// machines it exists. A wrong row here is a switch that silently writes the wrong setting.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const path = require('node:path');
const vm = require('node:vm');

const read = (relative) => fs.readFileSync(path.resolve(__dirname, relative), 'utf8');
const STORE = flatDomainScript('static/app/app-settings-store.js');
const TABLE = flatDomainScript('static/app/app-settings-desktop-keys.js');
const FAKE = read('./settings_fake_shell.js');

// Values come back from another realm (the vm): compare them as plain data.
const plain = (value) => JSON.parse(JSON.stringify(value));

function sandbox() {
    const listeners = new Map();
    const window = {
        appState: {},
        addEventListener: (type, fn) => { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
        dispatchEvent: (event) => { (listeners.get(event.type) || []).forEach((fn) => fn(event)); return true; },
        saveNEKOSettings: () => {},
    };
    const context = {
        window, URL, setTimeout, clearTimeout, AbortController,
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
        fetch: () => Promise.reject(new Error('no backend here')),
    };
    return { window, load: (source) => vm.runInNewContext(source, context) };
}

// The table on its own, with a bridge that only records what it was asked.
function tableOnly() {
    const box = sandbox();
    box.load(TABLE);
    box.load(FAKE);
    const calls = [];
    const bridge = {
        applyPatch: (key, value) => { calls.push(['applyPatch', key, value]); return Promise.resolve(true); },
        invoke: (action, payload) => { calls.push(['invoke', action, payload]); return Promise.resolve({ ok: true }); },
        importStartupMedia: (file, size) => { calls.push(['importStartupMedia', file, size]); return Promise.resolve({ ok: true }); },
    };
    const snapshot = (changes) => {
        const fake = box.window.__nekoFakeShell;
        fake.reset();
        if (changes) fake.patchSnapshot(changes);
        return plain(fake.state);
    };
    return { table: box.window.NekoSettingsDesktopKeys, bridge, calls, snapshot };
}

// The store, the table and the stand-in shell together, as a page would load them.
function page() {
    const box = sandbox();
    box.load(STORE);
    box.load(TABLE);
    box.load(FAKE);
    return { window: box.window, store: box.window.NekoSettingsStore, fake: box.window.__nekoFakeShell };
}

const PLATFORMS = ['win32', 'darwin', 'linux'];

// ── the table ──

const READ_ONLY = [
    'interfaceLanguageOptions', 'interfaceLanguageChanging', 'autostartSupported', 'startupSandboxFallback',
    'ports', 'defaultPorts', 'customUrls', 'hotkeys', 'defaultHotkeys', 'appVersion', 'platform',
    'desktopAccount', 'petAvailable', 'startupMediaInfo', 'startupPreviewActive', 'paletteOptions',
];

// key -> [value to write, the patch it must become]
const WRITES = {
    chatSurfaceMode: ['full', ['chatSurfaceMode', 'full']],
    chatAutoCollapseOnEnter: [1, ['chatAutoCollapseOnEnter', true]],
    chatFontPreset: ['system', ['chatFontPreset', 'system']],
    interfaceLanguage: ['ja', ['interfaceLanguage', 'ja']],
    appearanceMode: ['system', ['appearanceMode', 'system']],
    theme: ['dark', ['appearanceMode', 'dark']],
    voiceAutoScreen: [true, ['voiceAutoScreen', true]],
    startupDefaultForm: ['cat', ['startupDefaultForm', 'cat']],
    goodbyeIdleAppearance: ['ball', ['goodbyeIdleAppearance', 'ball']],
    catResourceGroup: ['yui_neko', ['catResourceGroup', 'yui_neko']],
    autostartEnabled: [true, ['autoLaunch', true]],
    globalAlwaysOnTop: [false, ['globalAlwaysOnTop', false]],
    windowMode: [true, ['streamerMode', true]],
    serverMode: [true, ['mobileMode', true]],
    preventSystemSleep: [true, ['preventSystemSleep', true]],
    peekPowerSaveMode: [true, ['petPeekPowerSaveMode', true]],
    edgePeekEnabled: [true, ['widgetModeEnabled', true]],
    edgePeekStealthEnabled: [true, ['widgetModeStealthEnabled', true]],
    edgePeekLockEnabled: [true, ['edgePeekLockEnabled', true]],
    disableProxy: [true, ['disableProxy', true]],
    compatibilityMode: [true, ['compatibilityMode', true]],
    windowsDisableWgcCapture: [true, ['windowsDisableWgcCapture', true]],
    linuxForceX11: [true, ['linuxForceX11', true]],
    linuxUseNativeNotify: [false, ['linuxUseNativeNotify', false]],
    startupMediaSource: ['custom', ['startupMedia', { source: 'custom' }]],
    startupMediaPreset: ['static', ['startupMedia', { preset: 'static' }]],
    startupMediaPlaybackMode: ['loop', ['startupMediaPlaybackMode', 'loop']],
    startupMediaWaitingEffects: [true, ['startupMediaWaitingEffects', true]],
    startupMediaAlwaysOnTop: [false, ['startupMediaAlwaysOnTop', false]],
};

// Written some other way than a single applyPatch(key, value).
const SET_STYLE = ['hotkeysEnabled', 'startupMediaScreenPercent', 'startupMediaAspectRatio', 'startupMediaCustomSize', 'palette'];

test('the table has exactly the agreed keys', () => {
    const { table } = tableOnly();
    const expected = Object.keys(WRITES).concat(SET_STYLE, READ_ONLY).sort();
    assert.deepEqual(Object.keys(table.keys).sort(), expected);
});

test('every key reads its own place in the snapshot', () => {
    const { table, snapshot } = tableOnly();
    const s = snapshot({
        chatSurfaceMode: 'full', chatAutoCollapseOnEnter: true, chatFontPreset: 'system', language: 'ja',
        changingInterfaceLanguage: true, appearanceMode: 'system', darkMode: true, voiceAutoScreen: true,
        startupDefaultForm: 'cat', goodbyeIdleAppearance: 'ball', catResourceGroup: 'yui_neko',
        autoLaunch: { enabled: true, supported: true }, globalAlwaysOnTop: false, streamerMode: true, isMobileMode: true,
        preventSystemSleep: { active: true }, petPowerSaveMode: { enabled: true, supported: false },
        petPeekPowerSaveMode: { enabled: true },
        widgetMode: { enabled: true, stealthEnabled: true, edgePeekLockEnabled: true },
        useSystemProxy: false, compatibilityMode: true, windowsDisableWgcCapture: true,
        startupSandboxFallback: { level: 2, reason: 'gpu' }, hotkeysEnabled: false, version: '1.2.3',
        desktopAccount: { loggedIn: true, displayName: 'N' }, petPrefs: { available: false },
        startup: {
            selection: { source: 'custom', preset: 'static' },
            media: { asset: 'a.gif', kind: 'image', width: 640, height: 480, animated: true, url: 'file:///x/a.gif' },
            layout: { screenPercent: 55, aspectRatio: 'custom', customWidth: 21, customHeight: 9 },
            playbackMode: 'loop', waitingEffects: true, alwaysOnTop: false, previewActive: true,
        },
    });
    const got = {};
    Object.keys(table.keys).forEach((key) => { got[key] = table.keys[key].read(s); });
    assert.deepEqual(plain(got), {
        chatSurfaceMode: 'full', chatAutoCollapseOnEnter: true, chatFontPreset: 'system',
        interfaceLanguage: 'ja',
        interfaceLanguageOptions: [
            { value: 'zh-CN', label: '简体中文' }, { value: 'zh-TW', label: '繁體中文' }, { value: 'en', label: 'English' },
            { value: 'ja', label: '日本語' }, { value: 'ko', label: '한국어' }, { value: 'ru', label: 'Русский' },
            { value: 'es', label: 'Español' }, { value: 'pt', label: 'Português' },
        ],
        interfaceLanguageChanging: true,
        appearanceMode: 'system', theme: 'dark', voiceAutoScreen: true,
        // The shell only knows day / night: the palette is the default one of that base (tests/frontend/theme_palettes.test.cjs).
        palette: 'xinghui',
        paletteOptions: [
            { id: 'qingchuang', base: 'light', labelKey: 'avatarMenu.settings.appearance.palette.qingchuang', label: '晴窗', released: true },
            { id: 'xinghui', base: 'dark', labelKey: 'avatarMenu.settings.appearance.palette.xinghui', label: '星辉', released: true },
        ],
        startupDefaultForm: 'cat', goodbyeIdleAppearance: 'ball', catResourceGroup: 'yui_neko',
        autostartEnabled: true, autostartSupported: true,
        globalAlwaysOnTop: false, windowMode: true, serverMode: true, preventSystemSleep: true, peekPowerSaveMode: true,
        edgePeekEnabled: true, edgePeekStealthEnabled: true, edgePeekLockEnabled: true,
        disableProxy: true, compatibilityMode: true, windowsDisableWgcCapture: true,
        linuxForceX11: false, linuxUseNativeNotify: true,
        startupSandboxFallback: { supported: true, level: 2, activeLevel: 0, activeReason: '', externalLevel: 0, reason: 'gpu' },
        ports: s.ports, defaultPorts: s.defaultPorts, customUrls: {},
        hotkeys: s.hotkeys, defaultHotkeys: s.defaultHotkeys, hotkeysEnabled: false,
        appVersion: '1.2.3', platform: 'win32',
        desktopAccount: { loggedIn: true, email: '', phone: '', displayName: 'N', avatarUrl: '', busy: false },
        petAvailable: false,
        startupMediaSource: 'custom', startupMediaPreset: 'static',
        // The file address stays behind: a web page cannot show a local file.
        startupMediaInfo: { kind: 'image', width: 640, height: 480, animated: true },
        startupMediaScreenPercent: 55, startupMediaAspectRatio: 'custom', startupMediaCustomSize: { width: 21, height: 9 },
        startupMediaPlaybackMode: 'loop', startupMediaWaitingEffects: true, startupMediaAlwaysOnTop: false,
        startupPreviewActive: true,
    });
});

test('no media chosen reads as null, not as missing', () => {
    const { table, snapshot } = tableOnly();
    const s = snapshot();
    s.startup.media = null;
    assert.equal(table.keys.startupMediaInfo.read(s), null);
    assert.equal(table.keys.startupMediaInfo.available(s), true);
});

test('whether the startup media moves follows the rule of the shell', () => {
    // isStartupMediaAnimated in the shell: a video, an image flagged as animated, or a GIF by its file name.
    // The built-in opening (kind "sequence") does not count: the rows about "after it ends" are not for it.
    const { table, snapshot } = tableOnly();
    const animated = (media) => {
        const s = snapshot();
        s.startup.media = media;
        return table.keys.startupMediaInfo.read(s).animated;
    };
    assert.equal(animated({ asset: 'a.mp4', kind: 'video', width: 8, height: 8, animated: false }), true);
    assert.equal(animated({ asset: 'a.webm', kind: 'video', width: 8, height: 8 }), true);
    assert.equal(animated({ asset: 'a.webp', kind: 'image', width: 8, height: 8, animated: true }), true);
    assert.equal(animated({ asset: 'a.GIF', kind: 'image', width: 8, height: 8, animated: false }), true);
    assert.equal(animated({ asset: 'a.gif', kind: 'image', width: 8, height: 8 }), true);
    assert.equal(animated({ asset: 'a.png', kind: 'image', width: 8, height: 8, animated: false }), false);
    assert.equal(animated({ asset: 'a.webp', kind: 'image', width: 8, height: 8 }), false);
    // A name that only ends in "gif" without being a known file type is not a GIF.
    assert.equal(animated({ asset: 'notagif', kind: 'image', width: 8, height: 8 }), false);
    assert.equal(animated({ kind: 'image', width: 8, height: 8 }), false);
    assert.equal(animated({ preset: 'official', kind: 'sequence', width: 1920, height: 1080 }), false);
});

test('every writable key becomes the right patch', () => {
    const { table } = tableOnly();
    Object.keys(WRITES).forEach((key) => {
        const [value, expected] = WRITES[key];
        assert.deepEqual(plain(table.keys[key].write(value)), expected, key);
        assert.equal(table.keys[key].set, undefined, key);
    });
    // The page's two-way theme never asks for "follow the system".
    assert.deepEqual(plain(table.keys.theme.write('light')), ['appearanceMode', 'light']);
    assert.deepEqual(plain(table.keys.theme.write('system')), ['appearanceMode', 'light']);
});

test('read-only keys cannot be written', () => {
    const { table } = tableOnly();
    READ_ONLY.forEach((key) => {
        assert.equal(table.keys[key].write, undefined, key);
        assert.equal(table.keys[key].set, undefined, key);
    });
});

test('the hotkey master switch goes through invoke', async () => {
    const { table, bridge, calls, snapshot } = tableOnly();
    await table.keys.hotkeysEnabled.set(bridge, 0, snapshot());
    assert.deepEqual(plain(calls), [['invoke', 'hotkeys.setEnabled', { enabled: false }]]);
});

test('one part of the startup layout is sent as the whole layout', async () => {
    const { table, bridge, calls, snapshot } = tableOnly();
    const s = snapshot({ startup: { layout: { screenPercent: 40, aspectRatio: '16:9', customWidth: 16, customHeight: 9 } } });
    await table.keys.startupMediaScreenPercent.set(bridge, '72.4', s);
    await table.keys.startupMediaAspectRatio.set(bridge, 'custom', s);
    await table.keys.startupMediaCustomSize.set(bridge, { width: 21, height: '10' }, s);
    assert.deepEqual(plain(calls), [
        ['applyPatch', 'startupMediaLayout', { screenPercent: 72, aspectRatio: '16:9', customWidth: 16, customHeight: 9 }],
        ['applyPatch', 'startupMediaLayout', { screenPercent: 40, aspectRatio: 'custom', customWidth: 16, customHeight: 9 }],
        ['applyPatch', 'startupMediaLayout', { screenPercent: 40, aspectRatio: '16:9', customWidth: 21, customHeight: 10 }],
    ]);
});

test('settings that only exist on some systems are available only there', () => {
    const { table, snapshot } = tableOnly();
    const gated = ['compatibilityMode', 'windowsDisableWgcCapture', 'linuxForceX11', 'linuxUseNativeNotify', 'startupSandboxFallback'];
    const expected = {
        win32: ['compatibilityMode', 'windowsDisableWgcCapture', 'startupSandboxFallback'],
        darwin: [],
        linux: ['compatibilityMode', 'linuxForceX11', 'linuxUseNativeNotify'],
    };
    PLATFORMS.forEach((platform) => {
        const s = snapshot({ platform });
        assert.deepEqual(gated.filter((key) => table.keys[key].available(s)), expected[platform], platform);
        assert.equal(table.actions.resetStartupSandboxFallback.available(s), platform === 'win32', platform);
        // Everything else does not care which system it is.
        const others = Object.keys(table.keys).filter((key) => gated.indexOf(key) < 0);
        assert.deepEqual(others.filter((key) => !table.keys[key].available(s)), [], platform);
    });
});

test('what the machine cannot do, or the shell has not looked up yet, is unavailable', () => {
    const { table, snapshot } = tableOnly();
    const s = snapshot({
        preventSystemSleep: { supported: false }, petPowerSaveMode: { supported: false },
        petPeekPowerSaveMode: { supported: false }, widgetMode: { loaded: false },
    });
    ['preventSystemSleep', 'peekPowerSaveMode', 'edgePeekEnabled', 'edgePeekStealthEnabled', 'edgePeekLockEnabled']
        .forEach((key) => assert.equal(table.keys[key].available(s), false, key));
    // 完整节能模式已归档并移除设置入口，不再暴露 powerSaveMode 键。
    assert.equal(table.keys.powerSaveMode, undefined);
});

test('a snapshot with nothing in it reads as "not there" and never throws', () => {
    const { table } = tableOnly();
    [undefined, null, {}, { startup: null, petPrefs: null, autoLaunch: 'broken', widgetMode: 3 }].forEach((empty) => {
        Object.keys(table.keys).forEach((key) => {
            assert.equal(table.keys[key].read(empty), undefined, key);
            assert.equal(table.keys[key].available(empty), false, key);
        });
        Object.keys(table.actions).forEach((name) => {
            assert.equal(typeof table.actions[name].available(empty), 'boolean', name);
        });
    });
});

test('what is read out is a copy: changing it does not change the snapshot', () => {
    const { table, snapshot } = tableOnly();
    const s = snapshot();
    table.keys.hotkeys.read(s).toggleMute = 'F12';
    table.keys.ports.read(s).MAIN_SERVER_PORT = 1;
    assert.equal(s.hotkeys.toggleMute, 'F5');
    assert.equal(s.ports.MAIN_SERVER_PORT, 48911);
});

test('actions that are one patch send that patch', async () => {
    const { table, bridge, calls, snapshot } = tableOnly();
    const s = snapshot();
    const expected = {
        resetToDefaultModel: ['resetToDefaultModel', true],
        openFeedback: ['openFeedback', true],
        accountLogin: ['desktopAccountLogin', true],
        accountLogout: ['desktopAccountLogout', true],
        resetStartupSandboxFallback: ['resetStartupSandboxFallback', true],
        refreshPetPreferences: ['refreshPetPreferences', true],
        'startupMedia.reset': ['startupMedia', null],
    };
    for (const name of Object.keys(expected)) {
        calls.length = 0;
        await table.actions[name].run(bridge, undefined, s);
        assert.deepEqual(plain(calls), [['applyPatch'].concat(expected[name])], name);
    }
    calls.length = 0;
    await table.actions.openPage.run(bridge, 'storage', s);
    assert.deepEqual(plain(calls), [['applyPatch', 'openPetPage', 'storage']]);
    // Without a page id nothing is sent.
    calls.length = 0;
    assert.equal(table.actions.openPage.run(bridge, undefined, s), false);
    assert.equal(table.actions.openPage.run(bridge, { id: 'storage' }, s), false);
    assert.deepEqual(calls, []);
});

test('the rest is handed to the shell as it is', async () => {
    const { table, bridge, calls, snapshot } = tableOnly();
    const s = snapshot();
    const forwarded = [
        'hotkeys.save', 'hotkeys.setSession', 'hotkeys.setRecording', 'ports.save', 'app.restart',
        'remoteAccess.get', 'remoteAccess.save', 'remoteAccess.copy', 'remoteAccess.rotate',
        'micTest.start', 'micTest.sample', 'micTest.stop', 'startupPreview.open',
    ];
    for (const name of forwarded) {
        calls.length = 0;
        const payload = { marker: name };
        await table.actions[name].run(bridge, payload, s);
        assert.deepEqual(plain(calls), [['invoke', name, payload]], name);
    }
    const patches = ['resetToDefaultModel', 'openFeedback', 'accountLogin', 'accountLogout', 'openPage',
        'resetStartupSandboxFallback', 'refreshPetPreferences', 'startupMedia.reset', 'startupMedia.import'];
    assert.deepEqual(Object.keys(table.actions).sort(), forwarded.concat(patches).sort());
});

test('importing a startup file passes the file itself and the measured size', async () => {
    const { table, bridge, calls, snapshot } = tableOnly();
    const file = { name: 'hello.png' };
    await table.actions['startupMedia.import'].run(bridge, { file, width: 800.4, height: '600' }, snapshot());
    assert.equal(calls.length, 1);
    assert.equal(calls[0][0], 'importStartupMedia');
    assert.equal(calls[0][1], file);
    assert.deepEqual(plain(calls[0][2]), { width: 800, height: 600 });
    // No file, or a shell too old to take one: nothing is sent.
    assert.equal(table.actions['startupMedia.import'].run(bridge, { width: 1, height: 1 }, snapshot()), false);
    assert.equal(table.actions['startupMedia.import'].run({ applyPatch: bridge.applyPatch }, { file, width: 1, height: 1 }, snapshot()), false);
});

test('actions that need her page, or the startup block, say so', () => {
    const { table, snapshot } = tableOnly();
    const away = snapshot({ petPrefs: { available: false } });
    ['openPage', 'micTest.start', 'micTest.sample', 'micTest.stop'].forEach((name) => {
        assert.equal(table.actions[name].available(away), false, name);
        assert.equal(table.actions[name].available(snapshot()), true, name);
    });
    const old = snapshot();
    delete old.startup;
    delete old.hotkeys;
    delete old.ports;
    ['startupMedia.reset', 'startupMedia.import', 'startupPreview.open', 'hotkeys.save', 'ports.save']
        .forEach((name) => assert.equal(table.actions[name].available(old), false, name));
    ['app.restart', 'remoteAccess.get', 'resetToDefaultModel', 'openFeedback']
        .forEach((name) => assert.equal(table.actions[name].available(old), true, name));
});

// ── the stand-in shell, through the real read/write layer ──

test('the stand-in swaps itself in, and leaves a real source alone', () => {
    const p = page();
    assert.equal(p.store.provider, 'fake-shell');
    p.fake.uninstall();
    assert.equal(p.store.provider, 'page');

    const box = sandbox();
    box.load(STORE);
    box.window.NekoSettingsStore.use({
        name: 'shell', keys: () => [], has: () => false, isAvailable: () => false, get: () => undefined,
        set: () => Promise.resolve(false), read: () => Promise.resolve({}),
    });
    box.load(TABLE);
    box.load(FAKE);
    assert.equal(box.window.NekoSettingsStore.provider, 'shell');
    assert.equal(box.window.__nekoFakeShell.install(), false);
});

test('a desktop switch is written through the bridge and read back from the pushed snapshot', async () => {
    const p = page();
    const seen = [];
    p.store.subscribe((detail) => seen.push([detail.key, detail.ok, detail.external === true]));
    assert.equal(p.store.get('windowMode'), false);
    assert.equal(p.store.settlesLater('windowMode'), true);
    assert.deepEqual(plain(await p.store.set('windowMode', true)), { ok: true });
    assert.deepEqual(plain(p.fake.calls), [{ type: 'applyPatch', key: 'streamerMode', value: true }]);
    assert.equal(p.store.get('windowMode'), true);
    // The shell's push redraws everything; then the write itself is reported.
    assert.deepEqual(seen, [[null, true, true], ['windowMode', true, false]]);
});

test('a value that lives in her page goes as a pet preference; a key the table knows wins over it', async () => {
    const p = page();
    assert.deepEqual(plain(await p.store.set('mergeMessagesEnabled', true)), { ok: true });
    assert.equal(p.store.get('mergeMessagesEnabled'), true);
    p.fake.patchSnapshot({ petPrefs: { autostartEnabled: false } }).pushChange();
    assert.deepEqual(plain(await p.store.set('autostartEnabled', true)), { ok: true });
    assert.deepEqual(plain(p.fake.calls), [
        { type: 'applyPatch', key: 'petPreference', value: { key: 'mergeMessagesEnabled', value: true } },
        { type: 'applyPatch', key: 'autoLaunch', value: true },
    ]);
    assert.equal(p.store.get('autostartEnabled'), true);
    assert.equal(p.fake.state.petPrefs.autostartEnabled, false);
    // A switch cannot be given a number, and the two flags are not settings.
    assert.deepEqual(plain(await p.store.set('mergeMessagesEnabled', 3)), { ok: false });
    assert.equal(p.store.has('available'), false);
    assert.equal(p.store.has('loaded'), false);
});

test('every key of the snapshot can be read in one go', async () => {
    const p = page();
    const values = await p.store.read();
    assert.equal(values.provider, 'fake-shell');
    assert.equal(values.windowMode, false);
    assert.equal(values.speakerVolume, 100);
    assert.deepEqual(Object.keys(values).filter((key) => key !== 'provider' && key !== 'available').sort(), plain(p.store.keys()).sort());
});

test('starting as a cat locks what she turns into when she leaves', async () => {
    const p = page();
    await p.store.set('goodbyeIdleAppearance', 'ball');
    assert.equal(p.store.get('goodbyeIdleAppearance'), 'ball');
    await p.store.set('startupDefaultForm', 'cat');
    assert.equal(p.store.get('goodbyeIdleAppearance'), 'cat');
    // The shell ignores the choice without calling it a failure: the row has to redraw from the snapshot.
    assert.deepEqual(plain(await p.store.set('goodbyeIdleAppearance', 'ball')), { ok: true });
    assert.equal(p.store.get('goodbyeIdleAppearance'), 'cat');
});

test('values the shell does not accept are refused, or folded to the nearest legal one', async () => {
    const p = page();
    assert.deepEqual(plain(await p.store.set('chatSurfaceMode', 'huge')), { ok: false });
    assert.equal(p.store.get('chatSurfaceMode'), 'compact');
    assert.deepEqual(plain(await p.store.set('interfaceLanguage', 'xx')), { ok: false });
    await p.store.set('chatFontPreset', 'whatever');
    assert.equal(p.store.get('chatFontPreset'), 'handwritten');
    await p.store.set('catResourceGroup', 'whatever');
    assert.equal(p.store.get('catResourceGroup'), 'dev_neko');
    assert.equal(await p.window.nekoDesktopSettings.applyPatch('settingsWindowBackground', { path: 'x' }), false);
    assert.deepEqual(plain(await p.window.nekoDesktopSettings.invoke('shell.exec', {})), { ok: false });
});

test('the theme has three settings in the shell and two on the page', async () => {
    const p = page();
    await p.store.set('theme', 'dark');
    assert.equal(p.store.get('appearanceMode'), 'dark');
    assert.equal(p.store.get('theme'), 'dark');
    p.fake.setSystemPrefersDark(false);
    await p.store.set('appearanceMode', 'system');
    assert.equal(p.store.get('appearanceMode'), 'system');
    assert.equal(p.store.get('theme'), 'light');
});

test('in server mode her page is out of reach: its settings and pages are unavailable', async () => {
    const p = page();
    assert.equal(p.store.get('petAvailable'), true);
    assert.equal(p.store.canRun('openPage'), true);
    await p.store.set('serverMode', true);
    assert.equal(p.store.get('serverMode'), true);
    assert.equal(p.store.isAvailable('petAvailable'), true);
    assert.equal(p.store.get('petAvailable'), false);
    assert.equal(p.store.isAvailable('mergeMessagesEnabled'), false);
    assert.equal(p.store.canRun('openPage'), false);
    assert.equal(p.store.canRun('micTest.start'), false);
    assert.deepEqual(plain(await p.store.set('mergeMessagesEnabled', true)), { ok: false });
    assert.deepEqual(plain(await p.store.run('openPage', 'storage')), { ok: false });
    // The program's own settings still work.
    assert.equal(p.store.isAvailable('globalAlwaysOnTop'), true);
});

test('another system shows another set of settings', async () => {
    const p = page();
    p.fake.patchSnapshot({ platform: 'linux' }).pushChange();
    assert.equal(p.store.isAvailable('linuxForceX11'), true);
    assert.equal(p.store.isAvailable('windowsDisableWgcCapture'), false);
    assert.equal(p.store.canRun('resetStartupSandboxFallback'), false);
    assert.equal(await p.window.nekoDesktopSettings.applyPatch('windowsDisableWgcCapture', true), false);
    assert.deepEqual(plain(await p.store.set('linuxForceX11', true)), { ok: true });
});

test('edge peek: hiding only works while it is on', async () => {
    const p = page();
    assert.deepEqual(plain(await p.store.set('edgePeekStealthEnabled', true)), { ok: false });
    await p.store.set('edgePeekEnabled', true);
    assert.deepEqual(plain(await p.store.set('edgePeekStealthEnabled', true)), { ok: true });
    assert.deepEqual(plain(await p.store.set('edgePeekLockEnabled', true)), { ok: true });
    assert.equal(p.fake.state.widgetMode.edgePeekLockEnabled, true);
});

test('saving hotkeys: only a clash with the guided-movement key is refused by the shell', async () => {
    const p = page();
    const hotkeys = p.store.get('hotkeys');
    hotkeys.toggleJukeboxWindow = 'Ctrl+J';
    assert.deepEqual(plain(await p.store.run('hotkeys.save', { hotkeys })), { ok: true });
    assert.equal(p.store.get('hotkeys').toggleJukeboxWindow, 'Ctrl+J');
    // Any single-character key with the same modifiers may land on the guided key on another layout.
    const clash = await p.store.run('hotkeys.save', { hotkeys: Object.assign({}, hotkeys, { toggleMute: 'G' }) });
    assert.equal(clash.ok, false);
    assert.match(clash.error, /G/);
    assert.equal(p.store.get('hotkeys').toggleMute, 'F5');
    const invalid = await p.store.run('hotkeys.save', { hotkeys: Object.assign({}, hotkeys, { vrmGuidedMovement: 'Tab' }) });
    assert.equal(invalid.ok, false);
    // Cleared is legal; and two ordinary actions on one key are not the shell's business.
    const loose = Object.assign({}, hotkeys, { vrmGuidedMovement: '', toggleMute: 'F2' });
    assert.deepEqual(plain(await p.store.run('hotkeys.save', { hotkeys: loose })), { ok: true });
    assert.equal(p.store.get('hotkeys').toggleMute, 'F2');
});

test('the hotkey master switch, the section session and recording reach the shell', async () => {
    const p = page();
    assert.deepEqual(plain(await p.store.set('hotkeysEnabled', false)), { ok: true });
    assert.equal(p.store.get('hotkeysEnabled'), false);
    await p.store.run('hotkeys.setSession', { active: true });
    await p.store.run('hotkeys.setRecording', { active: true });
    assert.deepEqual(plain(p.fake.session), { active: true, recording: true, section: '' });
    assert.deepEqual(plain(p.fake.calls.map((call) => call.action || call.key)), ['hotkeys.setEnabled', 'hotkeys.setSession', 'hotkeys.setRecording']);
});

test('ports are checked before they are saved', async () => {
    const p = page();
    const ports = p.store.get('ports');
    const bad = (changes, urls) => p.store.run('ports.save', { ports: Object.assign({}, ports, changes), urls: urls || {} });
    assert.equal((await bad({ MAIN_SERVER_PORT: 70000 })).ok, false);
    assert.equal((await bad({ MAIN_SERVER_PORT: 48912 })).error, 'Duplicate ports');
    assert.equal((await bad({}, { MAIN_SERVER_URL: 'ftp://example.test' })).ok, false);
    assert.equal(p.store.get('ports').MAIN_SERVER_PORT, 48911);
    assert.deepEqual(plain(await bad({ MAIN_SERVER_PORT: 50000 }, { MAIN_SERVER_URL: ' http://example.test:50000/ ', TOOL_SERVER_URL: '' })), { ok: true });
    assert.equal(p.store.get('ports').MAIN_SERVER_PORT, 50000);
    assert.deepEqual(plain(p.store.get('customUrls')), { MAIN_SERVER_URL: 'http://example.test:50000/' });
    assert.equal(p.store.get('defaultPorts').MAIN_SERVER_PORT, 48911);
});

test('cancelling the shell\'s own confirm box means it was not done', async () => {
    const p = page();
    p.fake.answers.confirm = false;
    assert.deepEqual(plain(await p.store.run('resetToDefaultModel')), { ok: false });
    assert.deepEqual(plain(await p.store.run('app.restart')), { ok: false });
    assert.deepEqual(plain(await p.store.run('remoteAccess.rotate')), { ok: false, error_code: 'cancelled' });
    // Changing the language answers "done" either way; the snapshot says what really happened.
    assert.deepEqual(plain(await p.store.set('interfaceLanguage', 'ja')), { ok: true });
    assert.equal(p.store.get('interfaceLanguage'), 'zh-CN');
    p.fake.answers.confirm = true;
    assert.deepEqual(plain(await p.store.run('resetToDefaultModel')), { ok: true });
    await p.store.set('interfaceLanguage', 'ja');
    assert.equal(p.store.get('interfaceLanguage'), 'ja');
});

test('remote access: read, save, copy, rotate, and the three ways it says no', async () => {
    const p = page();
    assert.deepEqual(plain(await p.store.run('remoteAccess.get')), { ok: true, hosts: 'neko.example.test', managedKey: false });
    assert.deepEqual(plain(await p.store.run('remoteAccess.save', { hosts: 'a.example.test' })), { ok: true, hosts: 'a.example.test', managedKey: false });
    assert.deepEqual(plain(await p.store.run('remoteAccess.save', { hosts: 5 })), { ok: false, error_code: 'invalid_hosts' });
    // The hosts are checked the way the backend checks them, and stored tidied up.
    for (const bad of ['not a host', '*', 'a.example.test, bad host', 'user:pw@a.example.test', 'a.example.test:99999', 'a.example.test/path', '*.10.0.0.1', 'x'.repeat(2049)]) {
        assert.deepEqual(plain(await p.store.run('remoteAccess.save', { hosts: bad })), { ok: false, error_code: 'invalid_hosts' }, bad);
    }
    assert.equal((await p.store.run('remoteAccess.get')).hosts, 'a.example.test');
    assert.equal((await p.store.run('remoteAccess.save', { hosts: ' https://b.example.test/x ,*.c.example.test, 10.0.0.2:8443 ,b.example.test,, [::1]:8080' })).hosts,
        'b.example.test, *.c.example.test, 10.0.0.2:8443, [::1]:8080');
    assert.equal((await p.store.run('remoteAccess.save', { hosts: '' })).hosts, '');
    assert.equal((await p.store.run('remoteAccess.save', { hosts: 'a.example.test' })).hosts, 'a.example.test');
    assert.deepEqual(plain(await p.store.run('remoteAccess.copy')), { ok: true });
    assert.equal((await p.store.run('remoteAccess.rotate')).ok, true);
    p.fake.remoteAccess.managedKey = true;
    assert.deepEqual(plain(await p.store.run('remoteAccess.rotate')), { ok: false, error_code: 'managed_key' });
    p.fake.remoteAccess.available = false;
    assert.deepEqual(plain(await p.store.run('remoteAccess.get')), { ok: false, error_code: 'unavailable' });
});

test('account: logging in and out changes the snapshot', async () => {
    const p = page();
    assert.equal(p.store.get('desktopAccount').loggedIn, false);
    assert.deepEqual(plain(await p.store.run('accountLogin')), { ok: true });
    assert.equal(p.store.get('desktopAccount').loggedIn, true);
    p.fake.answers.confirm = false;
    await p.store.run('accountLogout');
    assert.equal(p.store.get('desktopAccount').loggedIn, true);
    p.fake.answers.confirm = true;
    await p.store.run('accountLogout');
    assert.equal(p.store.get('desktopAccount').loggedIn, false);
});

test('the startup animation: source, layout, import and reset', async () => {
    const p = page();
    assert.equal(p.store.get('startupMediaSource'), 'preset');
    assert.equal(p.store.get('startupMediaInfo').kind, 'sequence');
    await p.store.set('startupMediaPreset', 'static');
    assert.equal(p.store.get('startupMediaInfo'), null);

    assert.deepEqual(plain(await p.store.set('startupMediaScreenPercent', 55)), { ok: true });
    assert.deepEqual(plain(await p.store.set('startupMediaAspectRatio', '4:3')), { ok: true });
    assert.deepEqual(plain(await p.store.set('startupMediaCustomSize', { width: 21, height: 9 })), { ok: true });
    assert.deepEqual(plain(p.fake.state.startup.layout), { screenPercent: 55, aspectRatio: '4:3', customWidth: 21, customHeight: 9 });
    assert.deepEqual(plain(await p.store.set('startupMediaScreenPercent', 5)), { ok: false });
    assert.deepEqual(plain(await p.store.set('startupMediaAspectRatio', '3:2')), { ok: false });
    assert.deepEqual(plain(await p.store.set('startupMediaPlaybackMode', 'bounce')), { ok: false });
    assert.equal(p.store.get('startupMediaScreenPercent'), 55);

    // A local path is not something a web page may hand over.
    assert.equal(await p.window.nekoDesktopSettings.applyPatch('startupMedia', { sourcePath: 'C:/x.png', width: 1, height: 1 }), false);
    assert.deepEqual(plain(await p.store.run('startupMedia.import', { file: { name: 'me.exe', size: 10 }, width: 10, height: 10 })), { ok: false });
    assert.deepEqual(plain(await p.store.run('startupMedia.import', { file: { name: 'me.GIF', size: 2048 }, width: 640, height: 480 })), { ok: true });
    assert.equal(p.store.get('startupMediaSource'), 'custom');
    assert.deepEqual(plain(p.store.get('startupMediaInfo')), { kind: 'image', width: 640, height: 480, animated: true });
    // A video: the shell does not flag it as an animated image; it moves because of what it is.
    assert.deepEqual(plain(await p.store.run('startupMedia.import', { file: { name: 'clip.mp4', size: 4096 }, width: 1280, height: 720 })), { ok: true });
    assert.equal(p.fake.state.startup.media.animated, false);
    assert.deepEqual(plain(p.store.get('startupMediaInfo')), { kind: 'video', width: 1280, height: 720, animated: true });
    assert.deepEqual(plain(await p.store.run('startupMedia.import', { file: { name: 'still.png', size: 4096 }, width: 64, height: 64 })), { ok: true });
    assert.deepEqual(plain(p.store.get('startupMediaInfo')), { kind: 'image', width: 64, height: 64, animated: false });

    assert.deepEqual(plain(await p.store.run('startupPreview.open')), { ok: true });
    assert.equal(p.store.get('startupPreviewActive'), true);

    assert.deepEqual(plain(await p.store.run('startupMedia.reset')), { ok: true });
    assert.equal(p.store.get('startupMediaSource'), 'preset');
    assert.equal(p.store.get('startupMediaPreset'), 'official');
    assert.equal(p.store.get('startupMediaScreenPercent'), 40);
});

test('the mic test gives moving levels while it runs', async () => {
    const p = page();
    assert.equal((await p.store.run('micTest.sample')).unavailable, true);
    assert.deepEqual(plain(await p.store.run('micTest.start')), { ok: true, mode: 'fake' });
    const levels = [];
    for (let i = 0; i < 6; i += 1) {
        const sample = await p.store.run('micTest.sample');
        assert.equal(sample.recording, true);
        assert.ok(sample.percent >= 0 && sample.percent <= 100);
        levels.push(sample.percent);
    }
    assert.ok(new Set(levels).size > 1);
    await p.store.run('micTest.stop');
    assert.equal((await p.store.run('micTest.sample')).recording, false);
});

test('answers can be held back to look at a row while its write is on the way', async () => {
    const p = page();
    p.fake.hold();
    let settled = false;
    const pending = p.store.set('globalAlwaysOnTop', false).then((result) => { settled = true; return result; });
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(settled, false);
    assert.equal(p.store.get('globalAlwaysOnTop'), true);
    p.fake.release();
    assert.deepEqual(plain(await pending), { ok: true });
    assert.equal(p.store.get('globalAlwaysOnTop'), false);
});

test('a change made elsewhere reaches the page when the shell pushes it', () => {
    const p = page();
    const seen = [];
    p.store.subscribe((detail) => seen.push([detail.key, detail.external === true]));
    p.fake.patchSnapshot({ globalAlwaysOnTop: false });
    assert.equal(p.store.get('globalAlwaysOnTop'), true);
    p.fake.pushChange();
    assert.equal(p.store.get('globalAlwaysOnTop'), false);
    assert.deepEqual(seen, [[null, true]]);
    const notices = [];
    p.window.nekoDesktopSettings.onNotice((notice) => notices.push(notice));
    p.fake.pushNotice({ type: 'restartFailed' });
    assert.deepEqual(plain(notices), [{ type: 'restartFailed' }]);
});

test('reset puts everything back', async () => {
    const p = page();
    await p.store.set('windowMode', true);
    p.fake.answers.confirm = false;
    p.fake.reset();
    assert.equal(p.store.get('windowMode'), false);
    assert.deepEqual(plain(p.fake.calls), []);
    assert.equal(p.fake.answers.confirm, true);
});

test('the pet page only gets "please open the settings window"', async () => {
    const p = page();
    assert.equal(p.window.nekoDesktopSettingsWindow, undefined);
    p.fake.installPetPageOpener();
    assert.equal(await p.window.nekoDesktopSettingsWindow.open('hotkeys'), true);
    p.fake.answers.openWindow = false;
    assert.equal(await p.window.nekoDesktopSettingsWindow.open('chat'), false);
    assert.deepEqual(plain(p.fake.calls), [{ type: 'openWindow', section: 'hotkeys' }, { type: 'openWindow', section: 'chat' }]);
});

test('without the table the stand-in still serves her page\'s values', async () => {
    const box = sandbox();
    box.load(STORE);
    box.load(FAKE);
    const store = box.window.NekoSettingsStore;
    assert.equal(store.provider, 'fake-shell');
    assert.equal(store.has('windowMode'), false);
    assert.equal(store.isAvailable('windowMode'), false);
    assert.equal(store.canRun('app.restart'), false);
    assert.equal(store.get('speakerVolume'), 100);
    assert.deepEqual(plain(await store.set('speakerVolume', 80)), { ok: true });
    assert.equal(store.get('speakerVolume'), 80);
});
