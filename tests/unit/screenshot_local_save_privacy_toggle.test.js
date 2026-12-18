'use strict';

const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const { foundationScript } = require('../frontend/foundation-source.cjs');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '../..');
const POPUP_PATH = path.join(REPO_ROOT, 'static/avatar/avatar-ui-popup.js');
const BUTTONS_PATH = path.join(REPO_ROOT, 'static/app/app-buttons.js');
const API_TEMPLATE_PATH = path.join(REPO_ROOT, 'templates/api_key_settings.html');
const API_JS_PATH = path.join(REPO_ROOT, 'static/js/api_key_settings.js');
const LOCALES_DIR = path.join(REPO_ROOT, 'static/locales');
const LANGS = ['en', 'es', 'ja', 'ko', 'pt', 'ru', 'zh-CN', 'zh-TW'];

const POPUP_SOURCE = fs.readFileSync(POPUP_PATH, 'utf8');
const BUTTONS_SOURCE = flatDomainScript(BUTTONS_PATH);

function deferred() {
    let resolve;
    let reject;
    const promise = new Promise((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

function flushMicrotasks() {
    return new Promise((resolve) => setImmediate(resolve));
}

function createFakeElement(tagName) {
    const attrs = new Map();
    const listeners = new Map();
    const classSet = new Set();
    const el = {
        tagName: String(tagName || 'div').toUpperCase(),
        id: '',
        type: '',
        checked: false,
        disabled: false,
        title: '',
        value: '',
        min: '',
        max: '',
        step: '',
        src: '',
        alt: '',
        innerText: '',
        textContent: '',
        dataset: {},
        style: {
            removeProperty(name) {
                delete this[name];
            },
        },
        children: [],
        parentElement: null,
        isConnected: false,
        classList: {
            add(...names) {
                names.forEach((n) => classSet.add(n));
            },
            remove(...names) {
                names.forEach((n) => classSet.delete(n));
            },
            contains(name) {
                return classSet.has(name);
            },
        },
        get className() {
            return Array.from(classSet).join(' ');
        },
        set className(value) {
            classSet.clear();
            String(value || '')
                .split(/\s+/)
                .filter(Boolean)
                .forEach((n) => classSet.add(n));
        },
        setAttribute(name, value) {
            attrs.set(name, String(value));
        },
        getAttribute(name) {
            return attrs.has(name) ? attrs.get(name) : null;
        },
        hasAttribute(name) {
            return attrs.has(name);
        },
        removeAttribute(name) {
            attrs.delete(name);
        },
        appendChild(child) {
            child.parentElement = el;
            const markConnected = (node, connected) => {
                node.isConnected = connected;
                (node.children || []).forEach((c) => markConnected(c, connected));
            };
            markConnected(child, el.isConnected);
            el.children.push(child);
            return child;
        },
        addEventListener(type, fn) {
            if (!listeners.has(type)) listeners.set(type, []);
            listeners.get(type).push(fn);
        },
        removeEventListener(type, fn) {
            const list = listeners.get(type);
            if (!list) return;
            const idx = list.indexOf(fn);
            if (idx >= 0) list.splice(idx, 1);
        },
        dispatchEvent(evt) {
            const event = evt && typeof evt === 'object' ? evt : { type: String(evt) };
            if (!event.target) event.target = el;
            if (!event.preventDefault) event.preventDefault = () => {};
            if (!event.stopPropagation) event.stopPropagation = () => {};
            (listeners.get(event.type) || []).slice().forEach((fn) => fn(event));
            return true;
        },
        click() {
            el.dispatchEvent({ type: 'click', target: el, preventDefault() {}, stopPropagation() {} });
        },
        matches(selector) {
            if (selector === ':hover') return false;
            if (selector.startsWith('#')) return el.id === selector.slice(1);
            if (selector.startsWith('.')) return classSet.has(selector.slice(1));
            if (selector === 'input[type="checkbox"]') {
                return el.tagName === 'INPUT' && el.type === 'checkbox';
            }
            if (selector === 'label') return el.tagName === 'LABEL';
            const attrEq = selector.match(/^\[([^=\]]+)="([^"]*)"\]$/);
            if (attrEq) return el.getAttribute(attrEq[1]) === attrEq[2];
            const attrOnly = selector.match(/^\[([^\]]+)\]$/);
            if (attrOnly) return el.hasAttribute(attrOnly[1]);
            return false;
        },
        querySelectorAll(selector) {
            const out = [];
            const visit = (node) => {
                for (const child of node.children || []) {
                    if (child.matches(selector)) out.push(child);
                    visit(child);
                }
            };
            visit(el);
            return out;
        },
        querySelector(selector) {
            return el.querySelectorAll(selector)[0] || null;
        },
        contains(target) {
            if (target === el) return true;
            return (el.children || []).some((c) => c.contains(target));
        },
    };
    return el;
}

function bootPopupHarness(fetchImpl, options = {}) {
    const documentRoot = createFakeElement('html');
    documentRoot.isConnected = true;
    const head = createFakeElement('head');
    const body = createFakeElement('body');
    documentRoot.appendChild(head);
    documentRoot.appendChild(body);

    const windowListeners = new Map();
    const toasts = [];
    const storageWrites = [];
    const customEvents = [];

    const doc = {
        head,
        body,
        createElement: createFakeElement,
        getElementById(id) {
            return documentRoot.querySelector(`#${id}`);
        },
        querySelector(sel) {
            return documentRoot.querySelector(sel);
        },
        querySelectorAll(sel) {
            return documentRoot.querySelectorAll(sel);
        },
        addEventListener() {},
        removeEventListener() {},
    };

    const win = {
        t(key, fallback) {
            return fallback || key;
        },
        showStatusToast(message, duration) {
            toasts.push({ message, duration });
        },
        isMobileWidth() {
            return true;
        },
        addEventListener(type, fn) {
            if (!windowListeners.has(type)) windowListeners.set(type, []);
            windowListeners.get(type).push(fn);
        },
        removeEventListener(type, fn) {
            const list = windowListeners.get(type);
            if (!list) return;
            const idx = list.indexOf(fn);
            if (idx >= 0) list.splice(idx, 1);
        },
        dispatchEvent(evt) {
            customEvents.push(evt);
            (windowListeners.get(evt.type) || []).slice().forEach((fn) => fn(evt));
            return true;
        },
    };

    class FakeCustomEvent {
        constructor(type, init = {}) {
            this.type = type;
            this.detail = init.detail;
        }
    }
    class FakeEvent {
        constructor(type, init = {}) {
            this.type = type;
            this.bubbles = !!init.bubbles;
        }
    }

    const storage = {
        setItem(key, value) {
            storageWrites.push({ key, value });
        },
        getItem() {
            return null;
        },
    };

    const sandbox = {
        window: win,
        document: doc,
        fetch: fetchImpl,
        AbortController,
        CustomEvent: FakeCustomEvent,
        Event: FakeEvent,
        console: { log() {}, warn() {}, error() {}, info() {} },
        setTimeout,
        clearTimeout,
        requestAnimationFrame: (fn) => setTimeout(fn, 0),
        cancelAnimationFrame: clearTimeout,
    };
    if (options.throwOnLocalStorageAccess) {
        Object.defineProperty(sandbox, 'localStorage', {
            configurable: true,
            get() {
                const err = new Error('Storage access denied');
                err.name = 'SecurityError';
                throw err;
            },
        });
    } else {
        sandbox.localStorage = storage;
    }

    vm.runInNewContext(POPUP_SOURCE, sandbox, { filename: POPUP_PATH });

    function DummyManager() {}
    win.AvatarPopupMixin.apply(DummyManager.prototype, 'live2d', {});
    const manager = new DummyManager();
    const popup = manager.createPopup('settings');
    body.appendChild(popup);

    return {
        win,
        doc,
        popup,
        toasts,
        storageWrites,
        customEvents,
        getEntry() {
            return doc.getElementById('live2d-toggle-screenshot-local-save');
        },
        getCheckbox() {
            return doc.getElementById('live2d-screenshot-local-save');
        },
    };
}

function bootAppButtonsHarness(fetchImpl) {
    const windowListeners = new Map();
    const win = {
        appState: { dom: {} },
        appConst: {},
        appUtils: {},
        addEventListener(type, fn) {
            if (!windowListeners.has(type)) windowListeners.set(type, []);
            windowListeners.get(type).push(fn);
        },
        dispatchEvent(evt) {
            (windowListeners.get(evt.type) || []).slice().forEach((fn) => fn(evt));
            return true;
        },
    };
    const sandbox = {
        window: win,
        document: {
            getElementById() {
                return null;
            },
            addEventListener() {},
        },
        fetch: fetchImpl,
        AbortController,
        console: { log() {}, warn() {}, error() {}, info() {} },
        setTimeout,
        clearTimeout,
    };
    vm.runInNewContext(BUTTONS_SOURCE, sandbox, { filename: BUTTONS_PATH });
    return { win, mod: win.appButtons };
}

test('layout contract: screenshot local save switch is in privacy settings, not API settings', () => {
    const apiHtml = fs.readFileSync(API_TEMPLATE_PATH, 'utf8');
    const apiJs = fs.readFileSync(API_JS_PATH, 'utf8');
    assert.doesNotMatch(apiHtml, /screenshot-save|screenshotSave/i);
    assert.doesNotMatch(apiJs, /\/api\/screenshot\/settings|screenshotSaveEnabled/i);

    const togglesStart = POPUP_SOURCE.indexOf('const settingsToggles = [');
    assert.ok(togglesStart >= 0, 'settingsToggles declaration must exist');
    const togglesEnd = POPUP_SOURCE.indexOf('];', togglesStart);
    const togglesBlock = POPUP_SOURCE.slice(togglesStart, togglesEnd);
    const maskIndex = togglesBlock.indexOf("id: 'capture-self-ui-mask'");
    const saveIndex = togglesBlock.indexOf("id: 'screenshot-local-save'");
    assert.ok(maskIndex >= 0 && saveIndex > maskIndex, 'screenshot-local-save should sit directly after capture-self-ui-mask');

    for (const lang of LANGS) {
        const data = JSON.parse(fs.readFileSync(path.join(LOCALES_DIR, `${lang}.json`), 'utf8'));
        assert.equal(data.api.screenshotSaveEnabled, undefined, `${lang} must not keep api.screenshotSaveEnabled`);
        assert.equal(data.api.screenshotSaveHint, undefined, `${lang} must not keep api.screenshotSaveHint`);
        assert.equal(data.api.screenshotSaveSettingFailed, undefined, `${lang} must not keep api.screenshotSaveSettingFailed`);
        assert.ok(data.settings.toggles.screenshotLocalSave, `${lang} missing settings.toggles.screenshotLocalSave`);
        assert.ok(data.settings.toggles.screenshotLocalSaveTooltip, `${lang} missing settings.toggles.screenshotLocalSaveTooltip`);
        assert.ok(data.settings.toggles.screenshotLocalSaveFailed, `${lang} missing settings.toggles.screenshotLocalSaveFailed`);
    }
});

test('privacy popup hides screenshot-local-save on remote clients and reveals it with persisted state locally', async () => {
    const remoteProbe = deferred();
    const remoteEnv = bootPopupHarness(() => remoteProbe.promise);
    assert.equal(remoteEnv.getEntry().style.display, 'none');

    remoteProbe.resolve({ ok: true, json: async () => ({ available: false, enabled: false }) });
    await flushMicrotasks();
    assert.equal(remoteEnv.getEntry().style.display, 'none');
    assert.equal(remoteEnv.getCheckbox().checked, false);

    const localProbe = deferred();
    const localEnv = bootPopupHarness(() => localProbe.promise);
    assert.equal(localEnv.getEntry().style.display, 'none');

    localProbe.resolve({ ok: true, json: async () => ({ available: true, enabled: true }) });
    await flushMicrotasks();
    assert.equal(localEnv.getEntry().style.display, '');
    assert.equal(localEnv.getCheckbox().checked, true);
    assert.equal(localEnv.getEntry().getAttribute('aria-checked'), 'true');
});

test('privacy popup toggle persists via POST, ignores stale GET, and rolls back with toast on failure', async () => {
    const calls = [];
    let staleGet = null;
    let postDeferred = null;
    let getCount = 0;

    const env = bootPopupHarness((url, init = {}) => {
        calls.push({ url, method: init.method || 'GET', body: init.body || null });
        if (url === '/api/screenshot/available') {
            getCount += 1;
            if (getCount === 1) {
                return Promise.resolve({ ok: true, json: async () => ({ available: true, enabled: false }) });
            }
            staleGet = deferred();
            return staleGet.promise;
        }
        if (url === '/api/screenshot/settings') {
            postDeferred = deferred();
            return postDeferred.promise;
        }
        throw new Error(`Unexpected URL: ${url}`);
    });
    await flushMicrotasks();

    const entry = env.getEntry();
    const checkbox = env.getCheckbox();
    assert.equal(entry.style.display, '');
    assert.equal(checkbox.checked, false);

    // Start a popup-open refresh, then immediately toggle ON before the GET returns.
    env.win.dispatchEvent({ type: 'neko-avatar-popup-opening', detail: { buttonId: 'settings' } });
    assert.ok(staleGet, 'opening settings popup should trigger refresh');

    entry.click();
    assert.equal(checkbox.checked, true);
    assert.equal(checkbox.disabled, true, 'switch must be disabled while POST is in flight');

    // Stale GET resolves with old enabled:false while POST is still in flight; must be ignored.
    staleGet.resolve({ ok: true, json: async () => ({ available: true, enabled: false }) });
    await flushMicrotasks();
    assert.equal(checkbox.checked, true);

    postDeferred.resolve({ ok: true, status: 200, json: async () => ({ success: true, enabled: true }) });
    await flushMicrotasks();
    assert.equal(checkbox.checked, true);
    assert.equal(checkbox.disabled, false);
    assert.equal(entry.getAttribute('aria-checked'), 'true');
    assert.equal(env.toasts.length, 0);
    assert.ok(
        env.customEvents.some((e) => e.type === 'neko-screenshot-local-save-changed' && e.detail.enabled === true),
        'should dispatch same-window change event'
    );
    assert.ok(
        env.storageWrites.some((w) => w.key === 'nekoScreenshotLocalSaveSync' && JSON.parse(w.value).enabled === true),
        'should broadcast cross-window storage sync key'
    );

    // Next write fails with 500 -> rolls back to true and shows error toast.
    checkbox._processing = false;
    entry.click();
    assert.equal(checkbox.checked, false);
    postDeferred.resolve({ ok: false, status: 500, json: async () => ({ success: false, error: 'io_error' }) });
    await flushMicrotasks();
    assert.equal(checkbox.checked, true, 'failed POST must roll checkbox back');
    assert.equal(entry.getAttribute('aria-checked'), 'true');
    assert.equal(checkbox.disabled, false);
    assert.equal(env.toasts.length, 1);

    // 403 local_access_required -> rolls back and hides entry.
    checkbox._processing = false;
    entry.click();
    postDeferred.resolve({ ok: false, status: 403, json: async () => ({ success: false, error: 'local_access_required' }) });
    await flushMicrotasks();
    assert.equal(entry.style.display, 'none');
    assert.equal(env.toasts.length, 2);
});

test('app-buttons invalidates screenshot availability cache on same-window and cross-window toggle events', async () => {
    let enabledOnServer = true;
    const requests = [];

    const { win, mod } = bootAppButtonsHarness(async (url, init = {}) => {
        requests.push({ url, method: init.method || 'GET', cache: init.cache });
        if (url === '/api/screenshot/available') {
            return { ok: true, status: 200, json: async () => ({ available: true, enabled: enabledOnServer }) };
        }
        if (url === '/api/screenshot/save') {
            return { ok: true, status: 200, json: async () => ({ success: true, path: '/tmp/shot.png' }) };
        }
        throw new Error(`Unexpected URL: ${url}`);
    });

    const first = await mod.saveScreenshotToDisk('data:image/png;base64,AAAA');
    assert.equal(first.status, 'saved');
    assert.equal(requests.filter((r) => r.url === '/api/screenshot/available').length, 1);
    assert.equal(requests[0].cache, 'no-store');

    // Without invalidation, the cached positive probe skips /available.
    const second = await mod.saveScreenshotToDisk('data:image/png;base64,BBBB');
    assert.equal(second.status, 'saved');
    assert.equal(requests.filter((r) => r.url === '/api/screenshot/available').length, 1);

    // Turning OFF in another window (Pet -> Chat via storage event) invalidates cache immediately.
    enabledOnServer = false;
    win.dispatchEvent({ type: 'storage', key: 'nekoScreenshotLocalSaveSync', newValue: '{"enabled":false}' });
    const third = await mod.saveScreenshotToDisk('data:image/png;base64,CCCC');
    assert.equal(third.status, 'unavailable');
    assert.equal(requests.filter((r) => r.url === '/api/screenshot/available').length, 2);
    assert.equal(requests.filter((r) => r.url === '/api/screenshot/save').length, 2, 'must not upload screenshot after disabled');

    // Turning ON again in same window invalidates cache and saves.
    enabledOnServer = true;
    win.dispatchEvent({ type: 'neko-screenshot-local-save-changed', detail: { enabled: true } });
    const fourth = await mod.saveScreenshotToDisk('data:image/png;base64,DDDD');
    assert.equal(fourth.status, 'saved');
    assert.equal(requests.filter((r) => r.url === '/api/screenshot/save').length, 3);
});

test('localStorage SecurityError on access does not roll back a persisted toggle', async () => {
    const env = bootPopupHarness(
        async (url) => {
            if (url === '/api/screenshot/available') {
                return { ok: true, status: 200, json: async () => ({ available: true, enabled: false }) };
            }
            if (url === '/api/screenshot/settings') {
                return { ok: true, status: 200, json: async () => ({ success: true, enabled: true }) };
            }
            throw new Error(`Unexpected URL: ${url}`);
        },
        { throwOnLocalStorageAccess: true }
    );
    await flushMicrotasks();

    env.getEntry().click();
    await flushMicrotasks();

    assert.equal(env.getCheckbox().checked, true);
    assert.equal(env.getEntry().getAttribute('aria-checked'), 'true');
    assert.equal(env.toasts.length, 0);
});

test('cross-window storage event during in-flight save triggers reconciliation refresh in finally', async () => {
    let getCount = 0;
    let postDeferred = null;
    const env = bootPopupHarness((url) => {
        if (url === '/api/screenshot/available') {
            getCount += 1;
            const enabled = getCount === 1 ? false : false;
            return Promise.resolve({ ok: true, status: 200, json: async () => ({ available: true, enabled }) });
        }
        if (url === '/api/screenshot/settings') {
            postDeferred = deferred();
            return postDeferred.promise;
        }
        throw new Error(`Unexpected URL: ${url}`);
    });
    await flushMicrotasks();
    assert.equal(getCount, 1);

    // User toggles ON in Window A, and while POST is in flight Window B turns it OFF.
    env.getEntry().click();
    assert.equal(env.getCheckbox().checked, true);
    assert.equal(env.getCheckbox().disabled, true);
    env.win.dispatchEvent({ type: 'storage', key: 'nekoScreenshotLocalSaveSync', newValue: '{"enabled":false}' });
    assert.equal(getCount, 1, 'refresh must wait until in-flight save settles');

    postDeferred.resolve({ ok: true, status: 200, json: async () => ({ success: true, enabled: true }) });
    await flushMicrotasks();
    await flushMicrotasks();

    assert.equal(getCount, 2, 'finally must reconcile with server after deferred cross-window storage event');
    assert.equal(env.getCheckbox().checked, false);
    assert.equal(env.getEntry().getAttribute('aria-checked'), 'false');
    assert.equal(env.getCheckbox().disabled, false);
});

test('app-buttons skips /api/screenshot/save upload when probe generation changes mid-flight', async () => {
    const probe = deferred();
    const saveCalls = [];
    const { win, mod } = bootAppButtonsHarness((url) => {
        if (url === '/api/screenshot/available') {
            return probe.promise;
        }
        if (url === '/api/screenshot/save') {
            saveCalls.push(url);
            return Promise.resolve({ ok: true, status: 200, json: async () => ({ success: true, path: '/tmp/shot.png' }) });
        }
        throw new Error(`Unexpected URL: ${url}`);
    });

    const pendingSave = mod.saveScreenshotToDisk('data:image/png;base64,EEEE');
    // User disables screenshot saving while /api/screenshot/available is still in flight.
    win.dispatchEvent({ type: 'neko-screenshot-local-save-changed', detail: { enabled: false } });
    probe.resolve({ ok: true, status: 200, json: async () => ({ available: true, enabled: true }) });

    const result = await pendingSave;
    assert.equal(result.status, 'unavailable');
    assert.equal(result.reason, 'stale_probe');
    assert.equal(saveCalls.length, 0, 'superseded probe must not upload screenshot');
});

test('app-buttons invalidates screenshot probe cache via real NekoSettingsStore neko:settings-changed on Bus disable and 403 terminal failure (#4950 CR R2 #4)', async () => {
    const busPath = path.join(REPO_ROOT, 'static/app/cross-window-bus.js');
    const storePath = path.join(REPO_ROOT, 'static/app/app-settings-store.js');
    const busSource = foundationScript('cross-window-bus');
    const storeSource = fs.readFileSync(storePath, 'utf8');

    for (const loadButtonsFirst of [true, false]) {
        let serverAvailable = true;
        let serverEnabled = true;
        let postMode = 'ok';
        const requests = [];
        const busPublishes = [];
        const busSubscribers = new Set();
        const storageWrites = [];
        const windowListeners = new Map();
        const dispatchedEvents = [];

        const hostBus = {
            publish(topic, payload, opts) {
                busPublishes.push({ topic, payload, opts });
                return Promise.resolve({ ok: true, deliveredCount: 1 });
            },
            subscribe(topicOrFn, maybeFn) {
                const entry = typeof topicOrFn === 'function'
                    ? { topic: null, fn: topicOrFn }
                    : { topic: topicOrFn, fn: maybeFn };
                busSubscribers.add(entry);
                return () => busSubscribers.delete(entry);
            },
        };

        const storageMap = new Map();
        const localStorageObj = {
            getItem(k) { return storageMap.has(k) ? storageMap.get(k) : null; },
            setItem(k, v) { storageWrites.push({ k, v: String(v) }); storageMap.set(k, String(v)); },
            removeItem(k) { storageMap.delete(k); },
        };

        const fetchImpl = async (url, init = {}) => {
            const method = init.method || 'GET';
            requests.push({ url, method });
            if (url === '/api/screenshot/available') {
                return { ok: true, status: 200, json: async () => ({ available: serverAvailable, enabled: serverEnabled }) };
            }
            if (url === '/api/screenshot/save') {
                return { ok: true, status: 200, json: async () => ({ success: true, path: '/tmp/shot.png' }) };
            }
            if (url === '/api/screenshot/settings' && method === 'POST') {
                if (postMode === '500') {
                    return { ok: false, status: 500, json: async () => ({ success: false, error: 'io_error' }) };
                }
                if (postMode === '403') {
                    serverAvailable = false;
                    serverEnabled = false;
                    return { ok: false, status: 403, json: async () => ({ success: false, error: 'local_access_required' }) };
                }
                const body = JSON.parse(init.body || '{}');
                serverEnabled = body.enabled === true;
                return { ok: true, status: 200, json: async () => ({ success: true, enabled: serverEnabled }) };
            }
            if (url === '/api/config/core_api') {
                return { ok: true, status: 200, json: async () => ({ disableTts: true }) };
            }
            if (url === '/api/memory/review_config' || url === '/api/memory/powerful_memory_config') {
                return { ok: true, status: 200, json: async () => ({ enabled: false }) };
            }
            throw new Error(`Unexpected URL: ${method} ${url}`);
        };

        const win = {
            location: { pathname: '/', origin: 'http://127.0.0.1:48911' },
            nekoDesktopHost: { bus: hostBus },
            appState: { dom: {} },
            appConst: {},
            appUtils: {},
            localStorage: localStorageObj,
            fetch: fetchImpl,
            addEventListener(type, fn) {
                if (!windowListeners.has(type)) windowListeners.set(type, []);
                windowListeners.get(type).push(fn);
            },
            removeEventListener() {},
            dispatchEvent(evt) {
                dispatchedEvents.push(evt);
                (windowListeners.get(evt.type) || []).slice().forEach((fn) => fn(evt));
                return true;
            },
        };
        const sandbox = {
            window: win,
            document: { readyState: 'complete', getElementById() { return null; }, addEventListener() {} },
            CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
            fetch: fetchImpl,
            localStorage: localStorageObj,
            AbortController,
            console: { log() {}, warn() {}, error() {}, info() {} },
            setTimeout,
            clearTimeout,
        };
        vm.createContext(sandbox);
        vm.runInContext(busSource, sandbox, { filename: busPath });
        if (loadButtonsFirst) {
            vm.runInContext(BUTTONS_SOURCE, sandbox, { filename: BUTTONS_PATH });
            vm.runInContext(storeSource, sandbox, { filename: storePath });
        } else {
            vm.runInContext(storeSource, sandbox, { filename: storePath });
            vm.runInContext(BUTTONS_SOURCE, sandbox, { filename: BUTTONS_PATH });
        }

        const mod = win.appButtons;
        const store = win.NekoSettingsStore;
        const flush = async () => {
            for (let i = 0; i < 6; i += 1) {
                await flushMicrotasks();
            }
        };
        const deliverPeerBus = (payload, msgId) => {
            for (const sub of busSubscribers) {
                if (sub.topic && sub.topic !== 'settings-sync') continue;
                sub.fn({
                    protocolVersion: 1,
                    msgId,
                    topic: 'settings-sync',
                    senderId: 77,
                    senderRole: 'full-chat',
                    targetScope: 'others',
                    origin: 'http://127.0.0.1:48911',
                    payload,
                });
            }
        };

        // Prime both store and app-buttons cache: available + enabled -> saveScreenshotToDisk succeeds.
        await store.read();
        assert.equal(store.get('screenshotLocalSave'), true);
        requests.length = 0;

        const first = await mod.saveScreenshotToDisk('data:image/png;base64,AAAA');
        assert.equal(first.status, 'saved');
        assert.equal(requests.filter((r) => r.url === '/api/screenshot/available').length, 1);
        assert.equal(requests.filter((r) => r.url === '/api/screenshot/save').length, 1);

        // Unrelated Bus change (disableTts) AND failed local set(false) returning 500 while server stays enabled=true
        // must NOT invalidate app-buttons cached positive probe.
        deliverPeerBus({ kind: 'store-sync', hydrated: true, explicitDirtyKeys: ['disableTts'], values: { disableTts: true } }, 10);
        await flush();
        postMode = '500';
        const failedRes = await store.set('screenshotLocalSave', false);
        assert.equal(failedRes.ok, false);
        assert.equal(store.get('screenshotLocalSave'), true);
        const availCountBeforeCached = requests.filter((r) => r.url === '/api/screenshot/available').length;
        const cached = await mod.saveScreenshotToDisk('data:image/png;base64,BBBB');
        assert.equal(cached.status, 'saved');
        assert.equal(
            requests.filter((r) => r.url === '/api/screenshot/available').length,
            availCountBeforeCached,
            `loadButtonsFirst=${loadButtonsFirst}: unrelated/failed-true events must keep app-buttons probe cache warm`,
        );
        assert.equal(requests.filter((r) => r.url === '/api/screenshot/save').length, 2);

        // Real cross-partition Bus screenshot-local-save notice after isolated peer disables on server:
        // store re-reads /available, converges to false, emits ONLY real local neko:settings-changed (zero Bus/storage rebroadcast).
        serverEnabled = false;
        busPublishes.length = 0;
        storageWrites.length = 0;
        dispatchedEvents.length = 0;
        deliverPeerBus({ kind: 'screenshot-local-save', enabled: false, ts: Date.now(), noticeId: `peer-off-${loadButtonsFirst}` }, 20);
        await flush();
        assert.equal(store.get('screenshotLocalSave'), false);
        assert.equal(busPublishes.length, 0, 'cross-partition notice must NOT rebroadcast over CrossWindowBus');
        assert.equal(storageWrites.length, 0, 'cross-partition notice must NOT write localStorage');
        assert.ok(
            dispatchedEvents.some((e) => e.type === 'neko:settings-changed' && e.detail && e.detail.key === 'screenshotLocalSave' && e.detail.value === false),
            'real NekoSettingsStore must dispatch neko:settings-changed',
        );
        assert.equal(
            dispatchedEvents.some((e) => e.type === 'neko-screenshot-local-save-changed'),
            false,
            'must rely on neko:settings-changed without emitting neko-screenshot-local-save-changed',
        );

        const availBeforeThird = requests.filter((r) => r.url === '/api/screenshot/available').length;
        const third = await mod.saveScreenshotToDisk('data:image/png;base64,CCCC');
        assert.equal(third.status, 'unavailable', `loadButtonsFirst=${loadButtonsFirst}: must abort upload after Bus disable`);
        assert.equal(
            requests.filter((r) => r.url === '/api/screenshot/available').length,
            availBeforeThird + 1,
            `loadButtonsFirst=${loadButtonsFirst}: real neko:settings-changed must force fresh /api/screenshot/available probe`,
        );
        assert.equal(
            requests.filter((r) => r.url === '/api/screenshot/save').length,
            2,
            `loadButtonsFirst=${loadButtonsFirst}: must NOT POST /api/screenshot/save after cross-partition disable`,
        );

        // Terminal 403 local_access_required on local set(): detail is { ok: false, value: false } -> MUST also invalidate cache!
        serverAvailable = true;
        serverEnabled = true;
        postMode = 'ok';
        await store.read();
        const fourth = await mod.saveScreenshotToDisk('data:image/png;base64,DDDD');
        assert.equal(fourth.status, 'saved');
        assert.equal(requests.filter((r) => r.url === '/api/screenshot/save').length, 3);

        postMode = '403';
        const terminalRes = await store.set('screenshotLocalSave', false);
        assert.equal(terminalRes.ok, false);
        assert.equal(store.get('screenshotLocalSave'), false);
        const availBeforeFifth = requests.filter((r) => r.url === '/api/screenshot/available').length;
        const fifth = await mod.saveScreenshotToDisk('data:image/png;base64,EEEE');
        assert.equal(fifth.status, 'unavailable', `loadButtonsFirst=${loadButtonsFirst}: 403 terminal failure must invalidate cache`);
        assert.equal(requests.filter((r) => r.url === '/api/screenshot/available').length, availBeforeFifth + 1);
        assert.equal(requests.filter((r) => r.url === '/api/screenshot/save').length, 3);
    }
});

test('app-buttons invalidates cached probe when public refreshScreenshotLocalSave succeeds after failed cross-partition disable notice (#4950 CR R3 pc=4955564228)', async () => {
    const busPath = path.join(REPO_ROOT, 'static/app/cross-window-bus.js');
    const storePath = path.join(REPO_ROOT, 'static/app/app-settings-store.js');
    const busSource = foundationScript('cross-window-bus');
    const storeSource = fs.readFileSync(storePath, 'utf8');

    let availMode = 'enabled';
    const requests = [];
    const busSubscribers = new Set();
    const busPublishes = [];
    const windowListeners = new Map();
    const dispatchedEvents = [];
    const activeTimers = new Map();
    let nextTimerId = 1;

    const hostBus = {
        publish(topic, payload, opts) {
            busPublishes.push({ topic, payload, opts });
            return Promise.resolve({ ok: true, deliveredCount: 1 });
        },
        subscribe(topicOrFn, maybeFn) {
            const entry = typeof topicOrFn === 'function'
                ? { topic: null, fn: topicOrFn }
                : { topic: topicOrFn, fn: maybeFn };
            busSubscribers.add(entry);
            return () => busSubscribers.delete(entry);
        },
    };
    const storageMap = new Map();
    const localStorageObj = {
        getItem(k) { return storageMap.has(k) ? storageMap.get(k) : null; },
        setItem(k, v) { storageMap.set(k, String(v)); },
        removeItem(k) { storageMap.delete(k); },
    };
    const fetchImpl = async (url, init = {}) => {
        const method = init.method || 'GET';
        requests.push({ url, method });
        if (url === '/api/screenshot/available') {
            if (availMode === '500') {
                return { ok: false, status: 500, json: async () => ({ success: false }) };
            }
            return { ok: true, status: 200, json: async () => ({ available: true, enabled: availMode === 'enabled' }) };
        }
        if (url === '/api/screenshot/save') {
            return { ok: true, status: 200, json: async () => ({ success: true, path: '/tmp/shot.png' }) };
        }
        if (url === '/api/config/core_api') {
            return { ok: true, status: 200, json: async () => ({ disableTts: false }) };
        }
        if (url === '/api/memory/review_config' || url === '/api/memory/powerful_memory_config') {
            return { ok: true, status: 200, json: async () => ({ enabled: false }) };
        }
        throw new Error(`Unexpected URL: ${method} ${url}`);
    };
    const win = {
        location: { pathname: '/', origin: 'http://127.0.0.1:48911' },
        nekoDesktopHost: { bus: hostBus },
        appState: { dom: {} },
        appConst: {},
        appUtils: {},
        localStorage: localStorageObj,
        fetch: fetchImpl,
        addEventListener(type, fn) {
            if (!windowListeners.has(type)) windowListeners.set(type, []);
            windowListeners.get(type).push(fn);
        },
        removeEventListener() {},
        dispatchEvent(evt) {
            dispatchedEvents.push(evt);
            (windowListeners.get(evt.type) || []).slice().forEach((fn) => fn(evt));
            return true;
        },
    };
    const sandbox = {
        window: win,
        document: { readyState: 'complete', getElementById() { return null; }, addEventListener() {} },
        CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
        fetch: fetchImpl,
        localStorage: localStorageObj,
        AbortController,
        console: { log() {}, warn() {}, error() {}, info() {} },
        setTimeout(fn, ms) {
            const id = nextTimerId++;
            activeTimers.set(id, { fn, ms });
            return id;
        },
        clearTimeout(id) { activeTimers.delete(id); },
    };
    vm.createContext(sandbox);
    vm.runInContext(busSource, sandbox, { filename: busPath });
    vm.runInContext(storeSource, sandbox, { filename: storePath });
    vm.runInContext(BUTTONS_SOURCE, sandbox, { filename: BUTTONS_PATH });

    const store = win.NekoSettingsStore;
    const mod = win.appButtons;

    await store.read();
    const first = await mod.saveScreenshotToDisk('data:image/png;base64,AAAA');
    assert.equal(first.status, 'saved');
    assert.equal(requests.filter((r) => r.url === '/api/screenshot/save').length, 1);

    // Cross-partition disable notice hits transient GET 500 -> arms 1500ms retry, store still cached true.
    availMode = '500';
    dispatchedEvents.length = 0;
    busPublishes.length = 0;
    for (const sub of busSubscribers) {
        if (sub.topic && sub.topic !== 'settings-sync') continue;
        sub.fn({
            protocolVersion: 1,
            msgId: 91,
            topic: 'settings-sync',
            senderId: 77,
            senderRole: 'full-chat',
            targetScope: 'others',
            origin: 'http://127.0.0.1:48911',
            payload: { kind: 'screenshot-local-save', enabled: false, ts: Date.now(), noticeId: 'r15-e2e-500' },
        });
    }
    for (let i = 0; i < 6; i += 1) await flushMicrotasks();
    assert.equal(Array.from(activeTimers.values()).filter((t) => t.ms === 1500).length, 1);

    // Server recovers with enabled=false; public refreshScreenshotLocalSave() runs BEFORE retry timer fires ->
    // cancels retry, dispatches local neko:settings-changed once, and invalidates real app-buttons probe cache!
    availMode = 'disabled';
    await store.refreshScreenshotLocalSave();
    for (let i = 0; i < 4; i += 1) await flushMicrotasks();

    assert.equal(store.get('screenshotLocalSave'), false);
    assert.equal(Array.from(activeTimers.values()).filter((t) => t.ms === 1500).length, 0);
    assert.equal(busPublishes.length, 0);
    const shotChangedNotifs = dispatchedEvents.filter(
        (e) => e.type === 'neko:settings-changed' && e.detail && e.detail.key === 'screenshotLocalSave',
    );
    assert.equal(shotChangedNotifs.length, 1, 'public refresh recovery must dispatch neko:settings-changed once');
    assert.equal(shotChangedNotifs[0].detail.value, false);

    const saveBeforeSecond = requests.filter((r) => r.url === '/api/screenshot/save').length;
    const second = await mod.saveScreenshotToDisk('data:image/png;base64,BBBB');
    assert.equal(second.status, 'unavailable', 'app-buttons must invalidate positive cache and abort upload');
    assert.equal(
        requests.filter((r) => r.url === '/api/screenshot/save').length,
        saveBeforeSecond,
        'must NOT POST /api/screenshot/save after public refresh recovered cross-partition disable',
    );
});
