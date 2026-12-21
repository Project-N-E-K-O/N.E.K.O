// Palettes (static/theme-manager.js, window.nekoTheme.palettes).
//
// Day / night (data-theme) says which base the page is built on; a palette says which set
// of colours is used on that base. Palettes are registered, so adding one later (black gold,
// rose gold) is a registration plus a block of CSS variables. These tests pin the registry,
// the two attributes on <html>, the per-base memory, and that switching the base still goes
// through the original day / night path. They also pin the two settings keys that sit on
// top of it (frontend/app-shell/src/settings/app-settings-store.js, frontend/app-shell/src/settings/app-settings-desktop-keys.ts).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const path = require('node:path');
const vm = require('node:vm');

const read = (relative) => fs.readFileSync(path.resolve(__dirname, '../..', relative), 'utf8');
const THEME = read('static/theme-manager.js');
const STORE = flatDomainScript('static/app/app-settings-store.js');
const KEYS = flatDomainScript('static/app/app-settings-desktop-keys.js');

const plain = (value) => JSON.parse(JSON.stringify(value));
const tick = () => new Promise((resolve) => setImmediate(resolve));

// A page with just enough of window / document for the theme manager.
// stored: what localStorage holds before the script runs. brokenStorage: every access throws.
function page({ stored = {}, brokenStorage = false, withStore = false } = {}) {
    const storage = new Map(Object.entries(stored));
    const attributes = new Map();
    const classes = new Set();
    const listeners = new Map();
    const events = [];
    const observers = [];
    const fail = () => { throw new Error('storage is not available'); };
    const localStorage = brokenStorage
        ? { getItem: fail, setItem: fail }
        : {
            getItem: (key) => (storage.has(key) ? storage.get(key) : null),
            setItem: (key, value) => { storage.set(key, String(value)); },
        };
    const root = {
        style: { setProperty() {} },
        classList: { add: (name) => classes.add(name), remove: (name) => classes.delete(name) },
        getAttribute: (name) => (attributes.has(name) ? attributes.get(name) : null),
        setAttribute: (name, value) => {
            attributes.set(name, String(value));
            if (name === 'data-theme') observers.forEach((notify) => notify());
        },
        removeAttribute: (name) => {
            const had = attributes.delete(name);
            if (had && name === 'data-theme') observers.forEach((notify) => notify());
        },
    };
    const document = { readyState: 'complete', addEventListener() {}, documentElement: root };
    const window = {
        localStorage,
        document,
        appState: {},
        addEventListener: (type, fn) => { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
        dispatchEvent: (event) => { events.push(event); (listeners.get(event.type) || []).forEach((fn) => fn(event)); return true; },
    };
    class CustomEvent { constructor(type, init) { this.type = type; this.detail = init && init.detail; } }
    class MutationObserver {
        constructor(callback) { this.callback = callback; }
        observe() { observers.push(() => this.callback([])); }
    }
    const sandbox = {
        window, document, localStorage, CustomEvent, MutationObserver, AbortController,
        console: { debug() {}, warn() {}, error() {} },
        setTimeout: () => 0, clearTimeout() {},
        fetch: () => Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) }),
    };
    vm.createContext(sandbox);
    vm.runInContext(THEME, sandbox, { filename: 'theme-manager.js' });
    if (withStore) vm.runInContext(STORE, sandbox, { filename: 'app-settings-store.js' });
    return {
        window, storage, attributes, events, sandbox,
        theme: window.nekoTheme,
        palettes: window.nekoTheme.palettes,
        store: window.NekoSettingsStore,
        look: () => [attributes.get('data-theme') || null, attributes.get('data-nk-palette') || null],
        paletteEvents: () => events.filter((event) => event.type === 'neko-palette-changed').map((event) => plain(event.detail)),
        fire: (type, init) => window.dispatchEvent(Object.assign({ type }, init)),
    };
}

test('three palettes are registered; black gold is built but not released', () => {
    const p = page();
    assert.deepEqual(plain(p.palettes.list().map((entry) => [entry.id, entry.base])), [['qingchuang', 'light'], ['xinghui', 'dark']]);
    assert.deepEqual(
        plain(p.palettes.list({ includeUnreleased: true }).map((entry) => [entry.id, entry.base, entry.released])),
        [['qingchuang', 'light', true], ['xinghui', 'dark', true], ['blackgold', 'dark', false]]
    );
    assert.equal(p.palettes.get('blackgold').labelKey, 'avatarMenu.settings.appearance.palette.blackgold');
    assert.equal(p.palettes.get('nope'), null);
});

test('the palette is written on <html> as soon as the script runs', async () => {
    const day = page();
    assert.deepEqual(day.look(), [null, 'qingchuang']);
    assert.equal(day.palettes.current(), 'qingchuang');

    const night = page({ stored: { 'neko-dark-mode': 'true' } });
    assert.deepEqual(night.look(), ['dark', 'xinghui']);
    assert.equal(night.palettes.current(), 'xinghui');
    await tick();
    assert.deepEqual(night.look(), ['dark', 'xinghui']);
});

test('choosing a palette on the other base goes through the original day / night switch', async () => {
    const p = page();
    await tick();
    p.events.length = 0;
    assert.equal(p.palettes.set('xinghui'), true);
    assert.deepEqual(p.look(), ['dark', 'xinghui']);
    assert.equal(p.theme.isDark(), true);
    assert.equal(p.storage.get('neko-dark-mode'), 'true');
    // The old event still fires (other scripts and the desktop shell listen to it), then the new one.
    const types = p.events.map((event) => event.type);
    assert.ok(types.includes('neko-theme-changed'));
    assert.deepEqual(p.paletteEvents(), [{ palette: 'xinghui', base: 'dark' }]);

    assert.equal(p.palettes.set('qingchuang'), true);
    assert.deepEqual(p.look(), [null, 'qingchuang']);
    assert.equal(p.storage.get('neko-dark-mode'), 'false');
});

test('each base remembers its own palette; the day / night toggle lands on it', async () => {
    const p = page({ stored: { 'neko-dark-mode': 'true' } });
    await tick();
    assert.equal(p.palettes.set('blackgold'), true);
    assert.deepEqual(p.look(), ['dark', 'blackgold']);
    assert.equal(p.palettes.current(), 'blackgold');
    assert.equal(p.storage.get('neko-palette-dark'), 'blackgold');

    p.theme.toggle();
    assert.deepEqual(p.look(), [null, 'qingchuang']);
    p.theme.toggle();
    assert.deepEqual(p.look(), ['dark', 'blackgold']);

    // A fresh page later comes back to it as well.
    const later = page({ stored: Object.fromEntries(p.storage) });
    assert.deepEqual(later.look(), ['dark', 'blackgold']);
});

test('an unknown palette changes nothing', async () => {
    const p = page();
    await tick();
    p.events.length = 0;
    assert.equal(p.palettes.set('nope'), false);
    assert.equal(p.palettes.set(undefined), false);
    assert.deepEqual(p.look(), [null, 'qingchuang']);
    assert.deepEqual(p.events, []);
});

test('a palette remembered for the wrong base, or one nobody registered, falls back to the default', () => {
    const wrongBase = page({ stored: { 'neko-dark-mode': 'true', 'neko-palette-dark': 'qingchuang' } });
    assert.deepEqual(wrongBase.look(), ['dark', 'xinghui']);
    const unknown = page({ stored: { 'neko-palette-light': 'rosegold' } });
    assert.deepEqual(unknown.look(), [null, 'qingchuang']);
});

test('registering adds a palette; released has to be said out loud', async () => {
    const p = page({ stored: { 'neko-palette-light': 'rosegold' } });
    await tick();
    p.events.length = 0;
    assert.equal(p.palettes.register(null), null);
    assert.equal(p.palettes.register({ id: 'Rose Gold', base: 'light' }), null);
    assert.equal(p.palettes.register({ id: 'rosegold', base: 'pink' }), null);
    assert.deepEqual(p.events, []);

    const added = plain(p.palettes.register({ id: 'rosegold', base: 'light', label: 'Rose gold' }));
    assert.deepEqual(added, { id: 'rosegold', base: 'light', labelKey: '', label: 'Rose gold', released: false });
    assert.deepEqual(plain(p.palettes.list().map((entry) => entry.id)), ['qingchuang', 'xinghui']);
    // It was the remembered one for this base all along: now that it exists the page uses it.
    assert.deepEqual(p.look(), [null, 'rosegold']);
    assert.deepEqual(p.paletteEvents(), [{ palette: 'rosegold', base: 'light', registered: 'rosegold' }]);

    // Registering the same id again edits it in place.
    p.palettes.register({ id: 'rosegold', base: 'light', label: 'Rose gold', released: true });
    assert.deepEqual(plain(p.palettes.list({ includeUnreleased: true }).map((entry) => entry.id)), ['qingchuang', 'xinghui', 'blackgold', 'rosegold']);
    assert.deepEqual(plain(p.palettes.list().map((entry) => entry.id)), ['qingchuang', 'xinghui', 'rosegold']);
});

test('another window changing the palette, or a script changing data-theme directly, is followed', async () => {
    const p = page({ stored: { 'neko-dark-mode': 'true' } });
    await tick();
    p.storage.set('neko-palette-dark', 'blackgold');
    p.fire('storage', { key: 'neko-palette-dark', newValue: 'blackgold' });
    assert.deepEqual(p.look(), ['dark', 'blackgold']);

    // Some pages set data-theme themselves instead of going through the theme manager.
    p.window.document.documentElement.removeAttribute('data-theme');
    assert.deepEqual(p.look(), [null, 'qingchuang']);
    p.window.document.documentElement.setAttribute('data-theme', 'dark');
    assert.deepEqual(p.look(), ['dark', 'blackgold']);
});

test('without localStorage the page still switches and remembers for as long as it lives', async () => {
    const p = page({ brokenStorage: true });
    await tick();
    assert.equal(p.palettes.set('blackgold'), true);
    assert.deepEqual(p.look(), ['dark', 'blackgold']);
    p.theme.toggle();
    assert.deepEqual(p.look(), [null, 'qingchuang']);
    p.theme.toggle();
    assert.deepEqual(p.look(), ['dark', 'blackgold']);
});

test('the old theme interface is unchanged', async () => {
    const p = page();
    await tick();
    for (const name of ['apply', 'applyAnimated', 'isDark', 'toggle', 'init']) assert.equal(typeof p.theme[name], 'function');
    assert.equal(p.theme.isDark(), false);
    assert.equal(p.theme.toggle(), true);
    assert.equal(p.theme.isDark(), true);
});

// ── the settings keys on top of it ──

test('the store reads and writes the palette; theme still only says day or night', async () => {
    const p = page({ withStore: true });
    await tick();
    assert.equal(p.store.isAvailable('palette'), true);
    assert.equal(p.store.get('palette'), 'qingchuang');
    assert.equal(p.store.get('theme'), 'light');
    assert.deepEqual(plain(p.store.get('paletteOptions')).map((entry) => entry.id), ['qingchuang', 'xinghui']);

    const seen = [];
    p.store.subscribe((detail) => seen.push(detail.key));
    assert.deepEqual(plain(await p.store.set('palette', 'xinghui')), { ok: true });
    assert.deepEqual(p.look(), ['dark', 'xinghui']);
    assert.equal(p.store.get('theme'), 'dark');
    // Rows showing either key are told to redraw.
    assert.ok(seen.includes('palette') && seen.includes('theme') && seen.includes('paletteOptions'));

    assert.deepEqual(plain(await p.store.set('palette', 'nope')), { ok: false });
    assert.deepEqual(plain(await p.store.set('paletteOptions', [])), { ok: false });

    // The old key still works and lands on the palette remembered for that base.
    assert.deepEqual(plain(await p.store.set('theme', 'light')), { ok: true });
    assert.equal(p.store.get('palette'), 'qingchuang');
});

test('a page without the theme manager has no palette key', () => {
    const window = { appState: {}, addEventListener() {}, dispatchEvent() { return true; } };
    vm.runInNewContext(STORE, {
        window, AbortController,
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
        setTimeout: () => 0, clearTimeout() {}, fetch: () => Promise.resolve({ ok: false, status: 404, json: () => Promise.resolve({}) }),
    });
    assert.equal(window.NekoSettingsStore.isAvailable('palette'), false);
    assert.equal(window.NekoSettingsStore.isAvailable('paletteOptions'), false);
    assert.equal(window.NekoSettingsStore.get('palette'), undefined);
});

// The desktop shell only stores day / night. The table turns that into the default palette of
// that base, and writing a palette tells the shell which base it is built on.
function table(window = {}) {
    vm.runInNewContext(KEYS, { window });
    return window.NekoSettingsDesktopKeys;
}

test('with the shell and no registry on the page, the palette follows darkMode', async () => {
    const keys = table().keys;
    assert.equal(keys.palette.read({ darkMode: true }), 'xinghui');
    assert.equal(keys.palette.read({ darkMode: false }), 'qingchuang');
    assert.equal(keys.palette.read({}), undefined);
    assert.equal(keys.palette.available({}), false);
    assert.deepEqual(plain(keys.paletteOptions.read({ darkMode: false })).map((entry) => [entry.id, entry.base]), [['qingchuang', 'light'], ['xinghui', 'dark']]);

    const sent = [];
    const bridge = { applyPatch: (key, value) => { sent.push([key, value]); return Promise.resolve(true); } };
    assert.equal(await keys.palette.set(bridge, 'xinghui', { darkMode: false }), true);
    assert.equal(await keys.palette.set(bridge, 'qingchuang', { darkMode: true }), true);
    assert.equal(await keys.palette.set(bridge, 'blackgold', { darkMode: true }), false);
    assert.deepEqual(sent, [['appearanceMode', 'dark'], ['appearanceMode', 'light']]);
});

test('with the shell and a registry on the page, the registry decides the base and the list', async () => {
    const p = page({ stored: { 'neko-dark-mode': 'true', 'neko-palette-dark': 'blackgold' } });
    await tick();
    const keys = table(p.window).keys;
    // The page shows black gold and the shell says night: the two agree, so that is the palette.
    assert.equal(keys.palette.read({ darkMode: true }), 'blackgold');
    // The shell says day while the page still shows a night palette: the shell wins.
    assert.equal(keys.palette.read({ darkMode: false }), 'qingchuang');
    assert.deepEqual(plain(keys.paletteOptions.read({ darkMode: true })).map((entry) => entry.id), ['qingchuang', 'xinghui']);

    const sent = [];
    const bridge = { applyPatch: (key, value) => { sent.push([key, value]); return true; } };
    assert.equal(keys.palette.set(bridge, 'xinghui', { darkMode: true }), true);
    assert.deepEqual(sent, [['appearanceMode', 'dark']]);
    assert.deepEqual(p.look(), ['dark', 'xinghui']);
    assert.equal(keys.palette.set(bridge, 'nope', { darkMode: true }), false);
});
