// The settings source that reads and writes through the desktop shell
// (frontend/app-shell/src/settings/app-settings-shell-provider.ts), used by the standalone settings window.
//
// It knows no desktop key itself: keys come from the desktop-keys table when it exists,
// then from the pet page's preferences in the shell snapshot. The table may be missing
// or broken, the shell answers asynchronously, and the shell pushes new snapshots.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const path = require('node:path');
const vm = require('node:vm');

const source = flatDomainScript('static/app/app-settings-shell-provider.js');
const storeSource = flatDomainScript('static/app/app-settings-store.js');

const plain = (value) => JSON.parse(JSON.stringify(value));

// A fake window.nekoDesktopSettings: a snapshot in memory, a log of calls, pushes on demand.
function fakeShell(initial) {
    const shell = {
        snapshot: initial,
        patches: [],
        invokes: [],
        listeners: new Set(),
        noticeListeners: new Set(),
        answer: true,
        bridge: null,
        push(next) {
            shell.snapshot = next;
            shell.listeners.forEach((listener) => listener(next));
        },
        notice(payload) {
            shell.noticeListeners.forEach((listener) => listener(payload));
        },
    };
    shell.bridge = {
        version: 1,
        getSnapshot: () => Promise.resolve(shell.snapshot),
        applyPatch: (key, value) => {
            shell.patches.push([key, value]);
            if (shell.answer === true) {
                // like the shell: the value really changes before it answers
                if (key === 'globalAlwaysOnTop') shell.snapshot = { ...shell.snapshot, globalAlwaysOnTop: value };
                if (key === 'petPreference') {
                    shell.snapshot = { ...shell.snapshot, petPrefs: { ...shell.snapshot.petPrefs, [value.key]: value.value } };
                }
            }
            return Promise.resolve(shell.answer);
        },
        invoke: (action, payload) => { shell.invokes.push([action, payload]); return Promise.resolve({ ok: true, echoed: action }); },
        onChanged: (listener) => { shell.listeners.add(listener); return () => shell.listeners.delete(listener); },
        onNotice: (listener) => { shell.noticeListeners.add(listener); return () => shell.noticeListeners.delete(listener); },
        ready: () => {},
    };
    return shell;
}

function snapshotWith(overrides = {}) {
    return {
        globalAlwaysOnTop: false,
        streamerMode: true,
        platform: 'win32',
        hotkeysEnabled: true,
        petPrefs: {
            available: true,
            loaded: true,
            ready: true,
            storeKeys: ['mergeMessagesEnabled', 'visitEnabled', 'gravityCatEnabled'],
            unavailableKeys: ['gravityCatEnabled'],
            mergeMessagesEnabled: false,
            visitEnabled: true,
            gravityCatEnabled: false,
            microphoneDevices: [{ id: 'mic-1', label: 'Mic' }],
            supportsIndependentAsr: null,
            memoryAutoReviewRepairable: false,
        },
        ...overrides,
    };
}

// A small table in the shape the third phase will write (window.NekoSettingsDesktopKeys).
function fakeTable(log) {
    return {
        keys: {
            globalAlwaysOnTop: { read: (s) => s.globalAlwaysOnTop === true, write: (value) => ['globalAlwaysOnTop', !!value] },
            windowMode: { read: (s) => s.streamerMode === true, write: (value) => ['streamerMode', !!value] },
            platform: { read: (s) => s.platform },
            linuxForceX11: { read: (s) => s.linuxForceX11 === true, write: (v) => ['linuxForceX11', !!v], available: (s) => s.platform === 'linux' },
            hotkeysEnabled: {
                read: (s) => s.hotkeysEnabled !== false,
                set: (bridge, value) => bridge.invoke('hotkeys.setEnabled', { enabled: !!value }),
            },
            broken: { read: () => { throw new Error('boom'); }, available: () => { throw new Error('boom'); }, write: () => { throw new Error('boom'); } },
        },
        actions: {
            resetToDefaultModel: { run: (bridge) => bridge.applyPatch('resetToDefaultModel', true) },
            openFeedback: { run: () => true, available: () => false },
            explode: { run: () => { throw new Error('boom'); } },
            portsSave: { run: (bridge, payload) => bridge.invoke('ports.save', payload) },
        },
        log,
    };
}

function load({ table, withStore = false } = {}) {
    const window = {
        addEventListener() {},
        dispatchEvent() { return true; },
    };
    if (table) window.NekoSettingsDesktopKeys = table;
    const sandbox = {
        window,
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
        setTimeout,
        clearTimeout,
        AbortController,
        fetch: () => Promise.reject(new Error('no backend in this test')),
    };
    if (withStore) vm.runInNewContext(storeSource, sandbox);
    vm.runInNewContext(source, sandbox);
    return window;
}

test('without the table, pet page keys come from petPrefs and nothing else is known', async () => {
    const window = load();
    const shell = fakeShell(snapshotWith());
    const provider = window.NekoSettingsShellProvider.create(shell.bridge);
    await provider.start();

    assert.equal(provider.name, 'shell');
    assert.equal(provider.has('visitEnabled'), true);
    assert.equal(provider.get('visitEnabled'), true);
    assert.equal(provider.isAvailable('visitEnabled'), true);
    // reported by the page as unusable here
    assert.equal(provider.has('gravityCatEnabled'), true);
    assert.equal(provider.isAvailable('gravityCatEnabled'), false);
    // the device list is readable for the voice rows
    assert.deepEqual(plain(provider.get('microphoneDevices')), [{ id: 'mic-1', label: 'Mic' }]);
    // the shell's own bookkeeping is not a setting
    for (const key of ['available', 'storeKeys', 'unavailableKeys', 'supportsIndependentAsr', 'memoryAutoReviewRepairable']) {
        assert.equal(provider.has(key), false, key);
        assert.equal(provider.isAvailable(key), false, key);
    }
    // desktop keys are unknown without the table
    assert.equal(provider.has('globalAlwaysOnTop'), false);
    assert.equal(provider.isAvailable('globalAlwaysOnTop'), false);
    assert.equal(provider.get('globalAlwaysOnTop'), undefined);
    assert.equal(await provider.set('globalAlwaysOnTop', true), false);
    assert.equal(provider.canRun('resetToDefaultModel'), false);
    assert.deepEqual(plain(await provider.run('resetToDefaultModel')), { ok: false });
    assert.deepEqual(shell.patches, []);
    assert.equal(provider.settlesLater('visitEnabled'), true);
    assert.equal(provider.settlesLater('anything'), true);

    const keys = provider.keys();
    assert.ok(keys.includes('mergeMessagesEnabled') && keys.includes('visitEnabled') && keys.includes('microphoneDevices'));
    assert.equal(keys.includes('available'), false);
});

test('the avatar kind the shell keeps is readable but cannot be written', async () => {
    const window = load();
    const shell = fakeShell(snapshotWith({ petPrefs: { ...snapshotWith().petPrefs, avatarKind: 'vrm' } }));
    const provider = window.NekoSettingsShellProvider.create(shell.bridge);
    await provider.start();
    assert.equal(provider.has('avatarKind'), true);
    assert.equal(provider.isAvailable('avatarKind'), true);
    assert.equal(provider.get('avatarKind'), 'vrm');
    assert.ok(provider.keys().includes('avatarKind'));
    assert.equal(await provider.set('avatarKind', 'live2d'), false);
    assert.deepEqual(shell.patches, []);

    // Not known yet (empty) or not one of the three kinds: treated as missing.
    for (const kind of ['', 'pngtuber', undefined]) {
        shell.push(snapshotWith({ petPrefs: { ...snapshotWith().petPrefs, avatarKind: kind } }));
        assert.equal(provider.isAvailable('avatarKind'), false, String(kind));
        assert.equal(provider.get('avatarKind'), undefined, String(kind));
        assert.equal(provider.keys().includes('avatarKind'), false, String(kind));
    }
});

test('the independent settings window follows the pet presence capability and writes through the pet', async () => {
    const window = load({ withStore: true });
    const key = 'live2dPresenceEnabled';
    const prefs = { available: true, avatarKind: 'live2d', storeKeys: [key], [key]: true };
    const shell = fakeShell(snapshotWith({ petPrefs: prefs }));
    const provider = window.NekoSettingsShellProvider.create(shell.bridge);
    await provider.start();
    const store = window.NekoSettingsStore;
    store.use(provider);
    assert.equal(store.isAvailable(key), true);
    assert.equal(store.get(key), true);
    assert.equal((await store.set(key, false)).ok, true);
    assert.deepEqual(plain(shell.patches), [['petPreference', { key, value: false }]]);
    assert.equal(store.get(key), false);
    for (const petPrefs of [{ ...prefs, unavailableKeys: [key] }, { ...prefs, available: false }, { available: true }]) {
        shell.push(snapshotWith({ petPrefs }));
        assert.equal(store.isAvailable(key), false);
    }
    provider.stop();
});

test('pet page keys are written as petPreference and the cache is fresh by the time the answer comes', async () => {
    const window = load();
    const shell = fakeShell(snapshotWith());
    const provider = window.NekoSettingsShellProvider.create(shell.bridge);
    await provider.start();

    assert.equal(await provider.set('mergeMessagesEnabled', true), true);
    assert.deepEqual(plain(shell.patches), [['petPreference', { key: 'mergeMessagesEnabled', value: true }]]);
    // the row re-reads right after the answer: it must see the new value, not flash back
    assert.equal(provider.get('mergeMessagesEnabled'), true);

    shell.answer = false;
    assert.equal(await provider.set('mergeMessagesEnabled', false), false);
    assert.equal(provider.get('mergeMessagesEnabled'), true);
    assert.equal(await provider.set('notAKey', true), false);
});

test('when her page cannot be reached every pet key is unavailable, table keys are not affected', async () => {
    const window = load({ table: fakeTable() });
    const away = snapshotWith();
    away.petPrefs = { ...away.petPrefs, available: false };
    const shell = fakeShell(away);
    const provider = window.NekoSettingsShellProvider.create(shell.bridge);
    await provider.start();
    assert.equal(provider.has('visitEnabled'), true);
    assert.equal(provider.isAvailable('visitEnabled'), false);
    assert.equal(provider.isAvailable('mergeMessagesEnabled'), false);
    assert.equal(provider.isAvailable('globalAlwaysOnTop'), true);

    // a snapshot without petPrefs at all (older shell): nothing from the pet side
    const bare = fakeShell({ globalAlwaysOnTop: true });
    const provider2 = window.NekoSettingsShellProvider.create(bare.bridge);
    await provider2.start();
    assert.equal(provider2.has('visitEnabled'), false);
    assert.equal(provider2.get('globalAlwaysOnTop'), true);
});

test('table keys read from the snapshot, write through applyPatch or set, and a broken entry does not break the source', async () => {
    const window = load({ table: fakeTable() });
    const shell = fakeShell(snapshotWith());
    const provider = window.NekoSettingsShellProvider.create(shell.bridge);
    await provider.start();

    assert.equal(provider.get('windowMode'), true);
    assert.equal(provider.get('platform'), 'win32');
    assert.equal(provider.isAvailable('linuxForceX11'), false);
    assert.equal(provider.isAvailable('windowMode'), true);

    assert.equal(await provider.set('globalAlwaysOnTop', 1), true);
    assert.deepEqual(plain(shell.patches), [['globalAlwaysOnTop', true]]);
    assert.equal(provider.get('globalAlwaysOnTop'), true);

    // a "set" key goes through invoke, not applyPatch
    assert.equal(await provider.set('hotkeysEnabled', false), true);
    assert.deepEqual(plain(shell.invokes), [['hotkeys.setEnabled', { enabled: false }]]);
    // read-only keys refuse writes
    assert.equal(await provider.set('platform', 'linux'), false);

    assert.equal(provider.has('broken'), true);
    assert.equal(provider.get('broken'), undefined);
    assert.equal(provider.isAvailable('broken'), false);
    assert.equal(await provider.set('broken', true), false);

    // actions
    assert.equal(provider.canRun('resetToDefaultModel'), true);
    assert.equal(provider.canRun('openFeedback'), false);
    assert.equal(provider.canRun('nope'), false);
    assert.deepEqual(plain(await provider.run('resetToDefaultModel')), { ok: true });
    assert.deepEqual(plain(shell.patches.at(-1)), ['resetToDefaultModel', true]);
    assert.deepEqual(plain(await provider.run('portsSave', { ports: {} })), { ok: true, echoed: 'ports.save' });
    assert.deepEqual(plain(await provider.run('explode')), { ok: false });

    // read(): every known key in one object
    const all = await provider.read();
    assert.equal(all.provider, 'shell');
    assert.equal(all.windowMode, true);
    assert.equal(all.visitEnabled, true);
    assert.equal('available' in all && all.available, true);
});

test('a "set" key gets the current snapshot, so it can build the whole startup layout from it', async () => {
    const table = {
        keys: {
            startupMediaScreenPercent: {
                read: (s) => s.startup.layout.screenPercent,
                available: (s) => !!s.startup,
                set: (bridge, value, s) => bridge.applyPatch('startupMediaLayout', { ...s.startup.layout, screenPercent: value }),
            },
        },
        actions: {
            needsSnapshot: { available: (s) => s.platform === 'win32', run: (bridge, payload, s) => ({ ok: true, platform: s.platform, payload }) },
        },
    };
    const window = load({ table });
    const layout = { screenPercent: 40, aspectRatio: '16:9', customWidth: 16, customHeight: 9 };
    const shell = fakeShell(snapshotWith({ startup: { layout } }));
    const provider = window.NekoSettingsShellProvider.create(shell.bridge);
    await provider.start();
    assert.equal(provider.get('startupMediaScreenPercent'), 40);
    assert.equal(provider.isAvailable('startupMediaScreenPercent'), true);
    assert.equal(await provider.set('startupMediaScreenPercent', 70), true);
    assert.deepEqual(plain(shell.patches), [['startupMediaLayout', { screenPercent: 70, aspectRatio: '16:9', customWidth: 16, customHeight: 9 }]]);
    assert.equal(provider.canRun('needsSnapshot'), true);
    assert.deepEqual(plain(await provider.run('needsSnapshot', 7)), { ok: true, platform: 'win32', payload: 7 });
});

test('a table that is not an object, or whose entries are malformed, is ignored', async () => {
    for (const table of [42, 'x', { keys: null, actions: 'x' }, { keys: { a: { read: 1 } }, actions: { b: { run: 1 } } }]) {
        const window = load({ table });
        const shell = fakeShell(snapshotWith());
        const provider = window.NekoSettingsShellProvider.create(shell.bridge);
        await provider.start();
        assert.equal(provider.has('a'), false);
        assert.equal(provider.canRun('b'), false);
        assert.equal(provider.get('visitEnabled'), true);
        assert.ok(Array.isArray(provider.keys()));
    }
});

test('a pushed snapshot replaces the cache and redraws everything through the store', async () => {
    const window = load({ withStore: true });
    const shell = fakeShell(snapshotWith());
    const seen = [];
    const provider = window.NekoSettingsShellProvider.create(shell.bridge, { onSnapshot: (s) => seen.push(s.globalAlwaysOnTop) });
    await provider.start();
    window.NekoSettingsStore.use(provider);
    const notes = [];
    window.NekoSettingsStore.subscribe((detail) => notes.push(plain(detail)));

    const next = snapshotWith({ globalAlwaysOnTop: true });
    next.petPrefs = { ...next.petPrefs, visitEnabled: false };
    shell.push(next);
    assert.equal(window.NekoSettingsStore.get('visitEnabled'), false);
    assert.deepEqual(notes, [{ key: null, ok: true, external: true }]);
    assert.deepEqual(seen, [false, true]);

    // the store goes through the provider for writes and reports the answer
    const result = await window.NekoSettingsStore.set('mergeMessagesEnabled', true);
    assert.equal(result.ok, true);
    assert.equal(window.NekoSettingsStore.get('mergeMessagesEnabled'), true);

    // a junk push is ignored
    shell.push(null);
    assert.equal(window.NekoSettingsStore.get('visitEnabled'), false);

    // after stop() pushes no longer reach the provider
    provider.stop();
    shell.push(snapshotWith());
    assert.equal(window.NekoSettingsStore.get('visitEnabled'), false);
});

test('one-off notices from the shell go to the store when it has notifyNotice, and nowhere otherwise', async () => {
    const window = load({ withStore: true });
    const shell = fakeShell(snapshotWith());
    const provider = window.NekoSettingsShellProvider.create(shell.bridge);
    await provider.start();
    window.NekoSettingsStore.use(provider);

    // the phase-1 store has no notifyNotice: nothing breaks
    shell.notice({ type: 'restartFailed' });

    const received = [];
    window.NekoSettingsStore.notifyNotice = (notice) => received.push(plain(notice));
    shell.notice({ type: 'portProbeFailed', url: 'http://10.0.0.2:48911', error: 'refused' });
    shell.notice(null);
    assert.deepEqual(received, [{ type: 'portProbeFailed', url: 'http://10.0.0.2:48911', error: 'refused' }]);

    // another source swapped in: not ours to forward
    window.NekoSettingsStore.use(window.NekoSettingsStore.pageProvider);
    shell.notice({ type: 'restartFailed' });
    assert.equal(received.length, 1);

    window.NekoSettingsStore.use(provider);
    provider.stop();
    shell.notice({ type: 'restartFailed' });
    assert.equal(received.length, 1);
    assert.equal(shell.noticeListeners.size, 0);
});

test('start() refuses a shell that returns no snapshot, and create() refuses a missing bridge', async () => {
    const window = load();
    assert.throws(() => window.NekoSettingsShellProvider.create(null));
    assert.throws(() => window.NekoSettingsShellProvider.create({}));
    const shell = fakeShell(null);
    const provider = window.NekoSettingsShellProvider.create(shell.bridge);
    await assert.rejects(provider.start(), /no settings snapshot/);
});
