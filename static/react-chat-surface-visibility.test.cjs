const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { readMigratedPartSource, runMigratedPartInContext, transpileTsSource } = require('./app-part-test-utils.cjs');

const geometrySource = readMigratedPartSource('static/app/app-react-chat-window/message-bundle-actions-and-prompts.js');
const apiSource = readMigratedPartSource('static/app/app-react-chat-window/resize-drag-and-api.js');

function createBootstrapContext({ storedPreset = null, registry = null, imageElement = null, mirrorElement = null } = {}) {
    const attributes = {};
    const listeners = {};
    const localStorage = {
        getItem: (key) => key === 'neko.reactChatWindow.fontPreset' ? storedPreset : null,
        setItem() {},
        removeItem() {},
    };
    const bodyChildren = [];
    const createdMirrorElement = mirrorElement || {
        hidden: true,
        isConnected: true,
        style: { setProperty() {}, removeProperty() {} },
        attrs: {},
        setAttribute(name, value) { this.attrs[name] = String(value); },
        getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null; },
        removeAttribute(name) { delete this.attrs[name]; },
        appendChild(child) { this._img = child; return child; },
        querySelector() { return imageElement || this._img || null; },
    };
    const windowObj = {
        localStorage,
        NekoCatResourceRegistry: registry,
        addEventListener(type, listener) {
            listeners[type] = listener;
        },
        removeEventListener() {},
        setTimeout: () => 1,
        clearTimeout() {},
        location: { pathname: '/' },
    };
    windowObj.window = windowObj;
    const documentObj = {
        body: {
            classList: { contains: () => false },
            appendChild(child) {
                bodyChildren.push(child);
                return child;
            },
        },
        documentElement: {
            setAttribute(name, value) {
                attributes[name] = value;
            },
        },
        createElement(tag) {
            if (tag === 'div') return createdMirrorElement;
            const imgAttrs = {};
            return imageElement || {
                style: {},
                getAttribute: (name) => (name in imgAttrs ? imgAttrs[name] : null),
                setAttribute: (name, value) => { imgAttrs[name] = String(value); },
            };
        },
    };
    const vmContext = vm.createContext({
        window: windowObj,
        document: documentObj,
        localStorage,
        console: { log() {}, warn() {}, error() {} },
        setTimeout: windowObj.setTimeout,
        clearTimeout: windowObj.clearTimeout,
        URL,
    });
    const I = runMigratedPartInContext(
        'static/app/app-react-chat-window/bootstrap-state-and-geometry.js',
        vmContext,
    ).initBootstrapStateAndGeometry();
    I.scheduleCompactMinimizeBallTracking = () => {};
    I.syncCompactInteractionGeometry = () => {};
    return {
        I,
        windowObj,
        attributes,
        listeners,
        localStorage,
        mirrorElement: createdMirrorElement,
    };
}

function createCompactMirrorWideArtMatcher(registry) {
    return (assetUrl) => {
        const ctx = createBootstrapContext({ registry });
        ctx.I.handleIdleCat1CompactMirrorState({
            detail: {
                active: true,
                assetUrl,
                surfaceScreenRect: { left: 100, top: 200, width: 320, height: 64 },
                catRect: { width: 112, height: 112 },
            },
        });
        return ctx.mirrorElement.getAttribute('data-neko-cat1-wide-art') === 'true';
    };
}

function createChatFontPresetContext(storedPreset = null) {
    const ctx = createBootstrapContext({ storedPreset });
    return {
        attributes: ctx.attributes,
        listeners: ctx.listeners,
        localStorage: ctx.localStorage,
        restorePreference: ctx.I.restoreChatFontPresetPreference,
    };
}

function assignmentBlock(name, nextName) {
    const start = geometrySource.indexOf(`I.${name} = function ${name}`);
    const end = geometrySource.indexOf(`\n    I.${nextName}`, start);
    assert.notEqual(start, -1, `missing ${name}`);
    assert.notEqual(end, -1, `missing ${nextName} boundary`);
    return transpileTsSource(geometrySource.slice(start, end), 'message-bundle-actions-and-prompts.ts');
}

function createContext(options = {}) {
    const shell = {
        style: {},
        getBoundingClientRect: () => ({
            left: 100,
            top: 300,
            width: 500,
            height: 400,
            ...(options.shellRect || {})
        })
    };
    let compactApplication = null;
    const context = {
        // 这几个函数是从源码里单独截出来跑的，模块顶上 import 的取绑定函数要在这里给上。
        requireBinding(host, key) {
            assert.notEqual(host[key] ?? null, null, `missing binding: ${key}`);
            return host[key];
        },
        requireHostFields(host, ...keys) {
            for (const key of keys) assert.notEqual(host[key], undefined, `missing binding: ${key}`);
        },
        I: {
            minimized: false,
            COMPACT_SURFACE_DEFAULT_HEIGHT: 96,
            getShell: () => shell,
            getCurrentChatSurfaceMode: () => options.mode || 'full',
            getCurrentCompactSurfaceRect: () => options.currentCompactRect || null,
            getCompactSurfaceTarget: () => options.compactTarget || null,
            applyCompactSurfaceRect: (left, top, width, height, applyOptions) => {
                compactApplication = { left, top, width, height, options: applyOptions };
                return compactApplication;
            }
        },
        window: {
            innerWidth: 1000,
            innerHeight: options.viewportHeight || 600
        }
    };
    vm.runInNewContext(assignmentBlock('clampPosition', 'ensureChatSurfaceVisible'), context);
    vm.runInNewContext(assignmentBlock('ensureChatSurfaceVisible', 'applyPosition'), context);
    return { context, shell, getCompactApplication: () => compactApplication };
}

test('the default position clamp keeps the existing header-visible boundary', () => {
    const { context } = createContext({ viewportHeight: 300 });
    const position = context.I.clampPosition(100, 200);
    assert.equal(position.left, 100);
    assert.equal(position.top, 200);
});

test('full chat uses complete height only through the explicit visibility operation', () => {
    const { context, shell } = createContext({ mode: 'full', viewportHeight: 600 });

    assert.equal(context.I.ensureChatSurfaceVisible(), true);
    assert.equal(shell.style.left, '100px');
    assert.equal(shell.style.top, '200px');
    assert.equal(shell.style.transform, 'none');
});

test('full chat returns false without rewriting a position that already fits', () => {
    const { context, shell } = createContext({
        mode: 'full',
        viewportHeight: 600,
        shellRect: { top: 100 }
    });

    assert.equal(context.I.ensureChatSurfaceVisible(), false);
    assert.deepEqual(shell.style, {});
});

test('dragged compact chat reapplies its mode-specific clamped target without persistence', () => {
    const { context, getCompactApplication } = createContext({
        mode: 'compact',
        currentCompactRect: { left: 100, top: 300, width: 430, height: 96 },
        compactTarget: { left: 100, top: 180, width: 430, height: 96 }
    });

    assert.equal(context.I.ensureChatSurfaceVisible(), true);
    const application = getCompactApplication();
    assert.equal(application.left, 100);
    assert.equal(application.top, 180);
    assert.equal(application.width, 430);
    assert.equal(application.height, 96);
    assert.equal(application.options.persist, false);
    assert.match(apiSource, /ensureChatSurfaceVisible: I\.ensureChatSurfaceVisible/);
});

test('compact chat returns false when its clamped target already matches the current rect', () => {
    const compactRect = { left: 100, top: 180, width: 430, height: 96 };
    const { context, getCompactApplication } = createContext({
        mode: 'compact',
        currentCompactRect: compactRect,
        compactTarget: { ...compactRect }
    });

    assert.equal(context.I.ensureChatSurfaceVisible(), false);
    assert.equal(getCompactApplication(), null);
});

test('chat host restores the font after the storage barrier and before React mounts', () => {
    const state = createChatFontPresetContext();

    assert.equal(state.attributes['data-neko-chat-font-preset'], undefined);
    assert.match(
        apiSource,
        /function init\(\) \{[\s\S]*?requireBinding\(I, 'restoreChatFontPresetPreference'\)\(\);[\s\S]*?requireBinding\(I, 'syncChatSurfaceModeUI'\)\(\);/
    );
    state.restorePreference();

    assert.equal(state.attributes['data-neko-chat-font-preset'], 'handwritten');
});

test('chat host restores and live-syncs the shared font preset', () => {
    const restored = createChatFontPresetContext('system');
    restored.restorePreference();
    assert.equal(restored.attributes['data-neko-chat-font-preset'], 'system');

    const live = createChatFontPresetContext();
    live.restorePreference();
    live.listeners['neko:chat-font-preset-changed']({ detail: { preset: 'system' } });
    assert.equal(live.attributes['data-neko-chat-font-preset'], 'system');

    live.listeners.storage({
        storageArea: {},
        key: 'neko.reactChatWindow.fontPreset',
        newValue: 'handwritten'
    });
    assert.equal(live.attributes['data-neko-chat-font-preset'], 'system');

    live.listeners.storage({
        storageArea: live.localStorage,
        key: 'neko.reactChatWindow.fontPreset',
        newValue: 'handwritten'
    });
    assert.equal(live.attributes['data-neko-chat-font-preset'], 'handwritten');

    live.listeners['neko:chat-font-preset-changed']({ detail: { preset: 'system' } });
    live.listeners.storage({
        storageArea: live.localStorage,
        key: null,
        newValue: null
    });
    assert.equal(live.attributes['data-neko-chat-font-preset'], 'handwritten');
});

test('compact mirror wide art follows play-yarn metadata instead of a filename', () => {
    const playYarnUrl = '/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat-play-1.webp';
    const matcher = createCompactMirrorWideArtMatcher({
        getAppearance(slot, options) {
            assert.equal(slot, 'action.cat1.play_yarn');
            assert.equal(options.random, false);
            return {
                urls: [playYarnUrl],
                metadata: { wideArt: true },
            };
        },
    });

    assert.equal(matcher(`${playYarnUrl}?v=123`), true);
    assert.equal(matcher('/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat1.webp'), false);
});

test('compact mirror keeps the narrow fallback when registry metadata is unavailable', () => {
    const matcher = createCompactMirrorWideArtMatcher(null);
    assert.equal(matcher('/static/assets/cat-resources/appearance/dev_neko/action/cat-idle-cat-play-1.webp'), false);
});

function createCompactMirrorShow(registry) {
    const attributes = { src: '/static/old-cat.gif' };
    const image = {
        style: {},
        getAttribute: (name) => (name in attributes ? attributes[name] : null),
        setAttribute: (name, value) => { attributes[name] = String(value); },
    };
    const element = {
        hidden: true,
        isConnected: true,
        style: { setProperty() {}, removeProperty() {} },
        querySelector: () => image,
        appendChild() {},
        setAttribute() {},
        removeAttribute() {},
    };
    const ctx = createBootstrapContext({ registry, imageElement: image, mirrorElement: element });
    const hidden = [];
    const origHide = ctx.I.hideIdleCat1CompactMirror;
    ctx.I.hideIdleCat1CompactMirror = (reason) => {
        hidden.push(reason);
        origHide(reason);
    };
    const show = (detail) => {
        ctx.I.handleIdleCat1CompactMirrorState({
            detail: Object.assign({
                active: true,
                surfaceScreenRect: { left: 100, top: 200, width: 320, height: 64 },
                catRect: { width: 112, height: 112 },
            }, detail || {}),
        });
    };
    return { show, element, attributes, hidden };
}

test('compact mirror hides instead of reusing a stale image when no cat art is available', () => {
    const mirror = createCompactMirrorShow(null);
    mirror.show({});
    assert.deepEqual(mirror.hidden, ['missing_asset']);
    assert.equal(mirror.element.hidden, true);
    assert.equal(mirror.attributes.src, '/static/old-cat.gif', 'the stale image is never shown');
});

test('compact mirror falls back to the registry idle art when the event has no asset', () => {
    const idleUrl = '/static/assets/cat-resources/appearance/dev_neko/idle/cat-idle-cat1.webp';
    const mirror = createCompactMirrorShow({
        getAppearance: (slot) => (slot === 'idle.cat1'
            ? { available: true, url: idleUrl, urls: [idleUrl], metadata: {} }
            : { available: false, urls: [], metadata: {} }),
    });
    mirror.show({});
    assert.deepEqual(mirror.hidden, []);
    assert.equal(mirror.element.hidden, false);
    assert.equal(mirror.attributes.src, idleUrl);
});
