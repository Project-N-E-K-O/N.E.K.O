const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const { JSDOM, VirtualConsole } = createRequire(path.join(root, 'frontend/react-neko-chat/package.json'))('jsdom');
const source = fs.readFileSync(path.join(root, 'static/js/theme-packages-settings.js'), 'utf8');
const template = fs.readFileSync(path.join(root, 'templates/theme_packages.html'), 'utf8');
const primaryKey = 'neko.liquidGlass.webgl';
const syncKey = primaryKey + '.sync';
const settle = async () => {
    await new Promise(setImmediate);
    for (let i = 0; i < 30; i++) await Promise.resolve();
};
const response = (body, status = 200) => ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
});

function sharedStorage(initial) {
    const values = new Map(Object.entries(initial));
    const windows = new Set();
    const facades = new Map();
    return {
        get: key => values.get(key) ?? null,
        register(window) {
            windows.add(window);
            const facade = {
                getItem: key => values.get(key) ?? null,
                setItem(key, value) {
                    value = String(value);
                    const oldValue = values.get(key) ?? null;
                    if (oldValue === value) return;
                    values.set(key, value);
                    for (const peer of windows) {
                        if (peer === window) continue;
                        peer.dispatchEvent(new peer.StorageEvent('storage', {
                            key, oldValue, newValue: value, url: peer.location.href,
                        }));
                    }
                },
                removeItem(key) {
                    const oldValue = values.get(key) ?? null;
                    values.delete(key);
                    for (const peer of windows) {
                        if (peer === window) continue;
                        peer.dispatchEvent(new peer.StorageEvent('storage', {
                            key, oldValue, newValue: null, url: peer.location.href,
                        }));
                    }
                },
            };
            facades.set(window, facade);
            Object.defineProperty(window, 'localStorage', { configurable: true, value: facade });
        },
    };
}

function broadcastBus() {
    const channels = new Set();
    const wire = [];
    class BroadcastChannel {
        constructor(name) {
            this.name = name;
            this.listeners = new Set();
            channels.add(this);
        }
        postMessage(data) {
            const copy = typeof data === 'string' ? data : JSON.parse(JSON.stringify(data));
            wire.push({ channel: this.name, data: copy });
            for (const peer of channels) {
                if (peer === this || peer.name !== this.name) continue;
                queueMicrotask(() => {
                    if (!channels.has(peer)) return;
                    for (const listener of peer.listeners) listener({ data: copy });
                });
            }
        }
        addEventListener(type, listener) {
            if (type === 'message') this.listeners.add(listener);
        }
        close() { channels.delete(this); }
    }
    return { BroadcastChannel, channels, wire };
}

function fixture(t, { useBroadcastChannel, initial = true, configured = true, backendValue = initial } = {}) {
    const backend = { value: backendValue, configured };
    const storage = sharedStorage({ [primaryKey]: initial ? '1' : '0' });
    const bus = broadcastBus();
    const errors = [];
    const surfaces = [];
    t.after(() => {
        for (const surface of surfaces) surface.dom.window.close();
        for (const channel of bus.channels) channel.close();
        assert.deepEqual(errors, [], 'settings pages must initialize without script errors');
    });
    async function surface(label) {
        const virtualConsole = new VirtualConsole();
        virtualConsole.on('jsdomError', error => errors.push(error.message));
        const dom = new JSDOM(template, {
            url: 'http://127.0.0.1:48911/settings/theme-packages',
            runScripts: 'outside-only',
            virtualConsole,
        });
        const window = dom.window;
        storage.register(window);
        if (useBroadcastChannel) window.BroadcastChannel = bus.BroadcastChannel;
        else window.BroadcastChannel = undefined;
        const puts = [];
        const gets = [];
        window.fetch = async (url, options = {}) => {
            if (url === '/api/config/page_config') return response({ autostart_csrf_token: 'token' });
            if (url === '/api/theme-packages') {
                return response({ packages: [], active: null, effects_enabled: false });
            }
            if (url === '/api/theme-packages/webgl'
                || url.startsWith('/api/theme-packages/webgl?')) {
                if (options.method === 'PUT') {
                    const enabled = JSON.parse(options.body).webgl_enabled;
                    const migration = url.includes('only_if_unconfigured=1');
                    return new Promise((resolve, reject) => {
                        puts.push({
                            enabled, migration, url,
                            succeed() {
                                backend.value = enabled;
                                backend.configured = true;
                                resolve(response(null, 204));
                            },
                            fail() { resolve(response({ error: 'failed' }, 503)); },
                            conflict() { resolve(response({ error: 'changed' }, 409)); },
                            reject,
                        });
                    });
                }
                gets.push(url);
                return response({ webgl_enabled: backend.value, webgl_configured: backend.configured });
            }
            throw new Error(`unexpected fetch: ${url}`);
        };
        window.eval(source);
        await settle();
        const input = window.document.getElementById('theme-liquid-glass');
        const status = window.document.getElementById('theme-status');
        const result = {
            label, dom, window, input, status, puts, gets,
            checked: () => input.checked,
            message: () => status.dataset.message,
            toggle(enabled) {
                input.checked = enabled;
                input.dispatchEvent(new window.Event('change', { bubbles: true }));
            },
        };
        surfaces.push(result);
        return result;
    }
    return { surface, storage, bus, backend };
}

for (const useBroadcastChannel of [true, false]) {
    const transport = useBroadcastChannel ? 'broadcast' : 'storage';
    test(`failed Liquid Glass PUT rolls back optimistic peers (${transport})`, async t => {
        const f = fixture(t, { useBroadcastChannel });
        const first = await f.surface('first');
        const peer = await f.surface('peer');
        assert.equal(first.checked(), true);
        assert.equal(peer.checked(), true);

        first.toggle(false);
        await settle();
        assert.equal(first.checked(), false);
        assert.equal(peer.checked(), false);
        assert.equal(first.puts.length, 1);
        const liquidGlassMessages = f.bus.wire.filter(item => item.channel === 'neko:liquid-glass');
        const setMessages = liquidGlassMessages.filter(item => item.data?.type === 'set');
        if (useBroadcastChannel) {
            assert.ok(liquidGlassMessages.some(item => item.data === 'off'), 'legacy chat sync remains available');
            assert.equal(setMessages.length, 1);
            assert.equal(typeof setMessages[0].data.operationId, 'string');
        }

        first.puts[0].fail();
        await settle();
        assert.equal(first.checked(), true);
        assert.equal(peer.checked(), true);
        assert.equal(first.message(), 'failed');
        assert.equal(peer.message(), 'failed');
        assert.equal(f.backend.value, true);
        // Rollback is intentionally not persisted: doing so would emit a
        // storage event that can erase another tab's still-optimistic choice.
        assert.equal(f.storage.get(primaryKey), '0');
    });

    test(`late Liquid Glass failure preserves later selections and storage (${transport})`, async t => {
        const f = fixture(t, { useBroadcastChannel });
        const first = await f.surface('first');
        const peer = await f.surface('peer');

        first.toggle(false); // operation 1, held PUT
        await settle();
        peer.toggle(true); // operation 2, held PUT
        await settle();
        first.toggle(false); // operation 3, queued behind operation 1
        await settle();
        assert.equal(first.checked(), false);
        assert.equal(peer.checked(), false);
        assert.equal(first.puts.length, 1);
        assert.equal(peer.puts.length, 1);
        const latestSet = JSON.parse(f.storage.get(syncKey));
        assert.equal(latestSet.type, 'set');
        assert.equal(latestSet.enabled, false);

        first.puts[0].fail();
        await settle();
        assert.equal(first.checked(), false, 'origin keeps its newer selection');
        assert.equal(peer.checked(), false, 'peer keeps its newer selection');
        assert.equal(f.storage.get(primaryKey), '0', 'late rollback does not overwrite latest selection');
        assert.equal(JSON.parse(f.storage.get(syncKey)).operationId, latestSet.operationId,
            'late rollback does not replace newer storage metadata');
        assert.equal(first.puts.length, 2, 'newest queued selection is still sent');

        peer.puts[0].succeed();
        first.puts[1].succeed();
        await settle();
        assert.equal(first.checked(), false);
        assert.equal(peer.checked(), false, 'an older successful PUT cannot clear a newer remote selection');
        assert.equal(f.backend.value, false);
    });

    test(`failed Liquid Glass PUT re-reads the backend before rollback (${transport})`, async t => {
        const f = fixture(t, { useBroadcastChannel });
        const first = await f.surface('first');
        const peer = await f.surface('peer');
        const getsBefore = first.gets.length;

        first.toggle(false);
        await settle();
        // Another partition changed the backend after this tab cached true.
        f.backend.value = false;
        first.puts[0].fail();
        await settle();

        assert.ok(first.gets.length > getsBefore, 'failure path performs a fresh GET');
        assert.equal(first.checked(), false, 'origin adopts the actual backend value');
        assert.equal(peer.checked(), false, 'peer receives the reconciled rollback');
        assert.equal(first.message(), 'failed');
        assert.equal(f.storage.get(primaryKey), '0', 'reconciled rollback is not persisted');
    });

    test(`Liquid Glass migration conflict adopts the remote configuration (${transport})`, async t => {
        const f = fixture(t, { useBroadcastChannel, initial: false, configured: false, backendValue: true });
        const first = await f.surface('first');
        assert.equal(first.puts.length, 1);
        assert.equal(first.puts[0].migration, true);
        assert.equal(first.puts[0].url, '/api/theme-packages/webgl?only_if_unconfigured=1');

        // A different tab wins the migration race before our conditional PUT.
        f.backend.configured = true;
        f.backend.value = true;
        first.puts[0].conflict();
        await settle();

        assert.equal(first.checked(), true, 'remote configuration beats stale local migration');
        assert.equal(f.storage.get(primaryKey), '1');
        assert.equal(f.backend.value, true);
    });
}
