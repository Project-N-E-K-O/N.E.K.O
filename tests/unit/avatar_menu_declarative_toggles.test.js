'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');
const MENU_JS_PATH = path.join(ROOT, 'static', 'avatar', 'avatar-ui-menu.js');
const POPUP_JS_PATH = path.join(ROOT, 'static', 'avatar', 'avatar-ui-popup.js');
const POPUP_CONFIG_JS_PATH = path.join(ROOT, 'static', 'avatar', 'avatar-ui-popup-config.js');
const MENU_CSS_PATH = path.join(ROOT, 'static', 'css', 'neko-avatar-menu.css');
const STORE_JS_PATH = path.join(ROOT, 'static', 'app', 'app-settings-store.js');
const NEKO_UI_JS_PATH = path.join(ROOT, 'static', 'neko-ui.js');

function readText(filePath) {
    return fs.readFileSync(filePath, 'utf8');
}

function createFakeDom() {
    const idIndex = new Map();

    class FakeClassList {
        constructor(el) {
            this._el = el;
            this._set = new Set();
        }
        _syncFromString(str) {
            this._set = new Set(String(str || '').split(/\s+/).filter(Boolean));
        }
        add(...names) {
            names.forEach((n) => { if (n) this._set.add(n); });
        }
        remove(...names) {
            names.forEach((n) => this._set.delete(n));
        }
        toggle(name, force) {
            if (force === undefined) {
                if (this._set.has(name)) { this._set.delete(name); return false; }
                this._set.add(name);
                return true;
            }
            if (force) { this._set.add(name); return true; }
            this._set.delete(name);
            return false;
        }
        contains(name) {
            return this._set.has(name);
        }
        toString() {
            return Array.from(this._set).join(' ');
        }
    }

    function camelToAttr(key) {
        return 'data-' + key.replace(/[A-Z]/g, (m) => '-' + m.toLowerCase());
    }

    function attrToCamel(attr) {
        return attr.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
    }

    function matchesSimpleSelector(el, selector) {
        const s = selector.trim();
        if (!s) return false;
        if (s.includes(',')) {
            return s.split(',').some((part) => matchesSimpleSelector(el, part));
        }
        // Handle simple compound selector: tag#id.cls1.cls2[attr="val"][attr2]
        let rest = s;
        const tagMatch = /^[a-zA-Z][a-zA-Z0-9-]*/.exec(rest);
        if (tagMatch) {
            if (el.tagName.toLowerCase() !== tagMatch[0].toLowerCase()) return false;
            rest = rest.slice(tagMatch[0].length);
        }
        const idMatches = rest.match(/#[a-zA-Z0-9_-]+/g) || [];
        for (const m of idMatches) {
            if (el.id !== m.slice(1)) return false;
        }
        rest = rest.replace(/#[a-zA-Z0-9_-]+/g, '');
        const attrRegex = /\[([^\]=]+)(?:="([^"]*)")?\]/g;
        let am;
        while ((am = attrRegex.exec(rest)) !== null) {
            const name = am[1].trim();
            const expected = am[2];
            if (expected === undefined) {
                if (!el.hasAttribute(name)) return false;
            } else if (el.getAttribute(name) !== expected) {
                return false;
            }
        }
        rest = rest.replace(attrRegex, '');
        const clsMatches = rest.match(/\.[a-zA-Z0-9_-]+/g) || [];
        for (const m of clsMatches) {
            if (!el.classList.contains(m.slice(1))) return false;
        }
        return true;
    }

    function matchesSelector(el, selector) {
        const parts = selector.trim().split(/\s+/);
        if (parts.length === 1) return matchesSimpleSelector(el, parts[0]);
        if (!matchesSimpleSelector(el, parts[parts.length - 1])) return false;
        let cur = el.parentElement;
        let idx = parts.length - 2;
        while (cur && idx >= 0) {
            if (matchesSimpleSelector(cur, parts[idx])) idx -= 1;
            cur = cur.parentElement;
        }
        return idx < 0;
    }

    function reindexTree(node, connected) {
        node._isConnected = connected;
        if (node._id) {
            if (connected) idIndex.set(node._id, node);
            else if (idIndex.get(node._id) === node) idIndex.delete(node._id);
        }
        for (const child of node.children) reindexTree(child, connected);
    }

    class FakeElement {
        constructor(tagName) {
            this.tagName = String(tagName || 'DIV').toUpperCase();
            this._id = '';
            this.children = [];
            this.parentElement = null;
            this._isConnected = false;
            this._attrs = new Map();
            this._listeners = new Map();
            this.classList = new FakeClassList(this);
            this.style = {
                setProperty(k, v) { this[k] = String(v); },
                getPropertyValue(k) { return this[k] ? String(this[k]) : ''; },
                removeProperty(k) { delete this[k]; }
            };
            this.hidden = false;
            this.disabled = false;
            this.checked = false;
            this._value = '';
            this.type = '';
            this.tabIndex = 0;
            this.title = '';
            this.textContent = '';
            this.innerText = '';
            this.scrollTop = 0;
            this.scrollHeight = 0;
            this.clientHeight = 100;
            this.offsetHeight = 0;
            this.dataset = new Proxy({}, {
                get: (_, prop) => {
                    if (typeof prop !== 'string') return undefined;
                    return this._attrs.get(camelToAttr(prop));
                },
                set: (_, prop, val) => {
                    if (typeof prop === 'string') {
                        this._attrs.set(camelToAttr(prop), String(val));
                    }
                    return true;
                },
                deleteProperty: (_, prop) => {
                    if (typeof prop === 'string') {
                        this._attrs.delete(camelToAttr(prop));
                    }
                    return true;
                }
            });
        }

        get isConnected() {
            return this._isConnected;
        }

        get value() {
            return this._value;
        }
        set value(v) {
            this._value = String(v ?? '');
        }

        get id() {
            return this._id;
        }
        set id(value) {
            const next = String(value || '');
            if (this._isConnected && this._id && idIndex.get(this._id) === this) {
                idIndex.delete(this._id);
            }
            this._id = next;
            if (next) this._attrs.set('id', next);
            else this._attrs.delete('id');
            if (this._isConnected && next) {
                idIndex.set(next, this);
            }
        }

        get className() {
            return this.classList.toString();
        }
        set className(value) {
            this.classList._syncFromString(value);
        }

        get firstChild() {
            return this.children[0] || null;
        }
        get lastElementChild() {
            return this.children[this.children.length - 1] || null;
        }

        setAttribute(name, value) {
            if (name === 'id') { this.id = value; return; }
            if (name === 'class') { this.className = value; return; }
            if (name === 'tabIndex' || name === 'tabindex') { this.tabIndex = Number(value); }
            this._attrs.set(name, String(value));
            if (name.startsWith('data-')) {
                void attrToCamel(name);
            }
        }
        getAttribute(name) {
            if (name === 'id') return this._id || null;
            if (name === 'class') return this.className;
            return this._attrs.has(name) ? this._attrs.get(name) : null;
        }
        hasAttribute(name) {
            if (name === 'id') return !!this._id;
            return this._attrs.has(name);
        }
        removeAttribute(name) {
            if (name === 'id') { this.id = ''; return; }
            this._attrs.delete(name);
        }
        toggleAttribute(name, force) {
            const has = this.hasAttribute(name);
            const next = force === undefined ? !has : !!force;
            if (next) this.setAttribute(name, '');
            else this.removeAttribute(name);
            return next;
        }

        appendChild(child) {
            if (!child) return child;
            if (child.parentElement) child.parentElement.removeChild(child);
            child.parentElement = this;
            this.children.push(child);
            if (this._isConnected) reindexTree(child, true);
            return child;
        }
        insertBefore(child, ref) {
            if (!child) return child;
            if (child.parentElement) child.parentElement.removeChild(child);
            const idx = ref ? this.children.indexOf(ref) : -1;
            child.parentElement = this;
            if (idx >= 0) this.children.splice(idx, 0, child);
            else this.children.push(child);
            if (this._isConnected) reindexTree(child, true);
            return child;
        }
        removeChild(child) {
            const idx = this.children.indexOf(child);
            if (idx >= 0) {
                this.children.splice(idx, 1);
                child.parentElement = null;
                if (this._isConnected) reindexTree(child, false);
            }
            return child;
        }
        replaceChildren(...nodes) {
            while (this.children.length) this.removeChild(this.children[0]);
            nodes.forEach((n) => this.appendChild(n));
        }
        replaceWith(next) {
            if (!this.parentElement) return;
            const parent = this.parentElement;
            const idx = parent.children.indexOf(this);
            if (idx >= 0) {
                parent.children[idx] = next;
                next.parentElement = parent;
                this.parentElement = null;
                if (parent._isConnected) {
                    reindexTree(this, false);
                    reindexTree(next, true);
                }
            }
        }
        remove() {
            if (this.parentElement) this.parentElement.removeChild(this);
        }

        addEventListener(type, fn) {
            if (!this._listeners.has(type)) this._listeners.set(type, new Set());
            this._listeners.get(type).add(fn);
        }
        removeEventListener(type, fn) {
            if (this._listeners.has(type)) this._listeners.get(type).delete(fn);
        }
        dispatchEvent(event) {
            const ev = event || { type: '' };
            if (!ev.target) ev.target = this;
            if (typeof ev.stopPropagation !== 'function') ev.stopPropagation = () => { ev._stopped = true; };
            if (typeof ev.preventDefault !== 'function') ev.preventDefault = () => { ev.defaultPrevented = true; };
            let cur = this;
            while (cur) {
                const list = cur._listeners.get(ev.type);
                if (list) {
                    for (const fn of Array.from(list)) fn.call(cur, ev);
                }
                if (!ev.bubbles || ev._stopped) break;
                cur = cur.parentElement;
            }
            return !ev.defaultPrevented;
        }

        click() {
            // Mirror native <label> behavior wrapping an <input type="checkbox">,
            // including browser capture-phase click dispatch on document for <label> and synthesized <input>.
            if (this.tagName === 'LABEL') {
                const input = this.querySelector('input');
                if (input && input.type === 'checkbox') {
                    if (input.disabled) return;
                    dispatchDocCapture({ type: 'click', target: this, bubbles: true });
                    dispatchDocCapture({ type: 'click', target: input, bubbles: true });
                    input.checked = !input.checked;
                    input.dispatchEvent({ type: 'change', bubbles: true });
                    return;
                }
            }
            if (this.tagName === 'INPUT' && this.type === 'checkbox') {
                if (this.disabled) return;
                dispatchDocCapture({ type: 'click', target: this, bubbles: true });
                this.checked = !this.checked;
                this.dispatchEvent({ type: 'change', bubbles: true });
                return;
            }
            dispatchDocCapture({ type: 'click', target: this, bubbles: true });
            this.dispatchEvent({ type: 'click', bubbles: true });
        }

        focus() {}
        matches(selector) {
            return matchesSelector(this, selector);
        }
        closest(selector) {
            let cur = this;
            while (cur) {
                if (matchesSelector(cur, selector)) return cur;
                cur = cur.parentElement;
            }
            return null;
        }
        getBoundingClientRect() {
            return { left: 0, right: 100, top: 0, bottom: 50, width: 100, height: 50 };
        }
        getClientRects() {
            return this.style.display === 'none' || this.hidden ? [] : [this.getBoundingClientRect()];
        }
        querySelectorAll(selector) {
            const found = [];
            const walk = (node) => {
                for (const child of node.children) {
                    if (matchesSelector(child, selector)) found.push(child);
                    walk(child);
                }
            };
            walk(this);
            return found;
        }
        querySelector(selector) {
            return this.querySelectorAll(selector)[0] || null;
        }
    }

    const head = new FakeElement('head');
    head._isConnected = true;
    const body = new FakeElement('body');
    body._isConnected = true;
    const documentElement = new FakeElement('html');
    documentElement._isConnected = true;
    documentElement.appendChild(head);
    documentElement.appendChild(body);

    const docListeners = new Map();
    const dispatchDocCapture = (ev) => {
        const list = docListeners.get(ev.type);
        if (!list) return;
        for (const fn of Array.from(list)) fn.call(document, ev);
    };
    const document = {
        head,
        body,
        documentElement,
        activeElement: null,
        createElement(tag) { return new FakeElement(tag); },
        createElementNS(_ns, tag) { return new FakeElement(tag); },
        getElementById(id) {
            const hit = idIndex.get(String(id || ''));
            return hit && hit.isConnected ? hit : null;
        },
        querySelector(sel) { return documentElement.querySelector(sel); },
        querySelectorAll(sel) { return documentElement.querySelectorAll(sel); },
        addEventListener(type, fn) {
            if (!docListeners.has(type)) docListeners.set(type, new Set());
            docListeners.get(type).add(fn);
        },
        removeEventListener(type, fn) {
            if (docListeners.has(type)) docListeners.get(type).delete(fn);
        }
    };

    return { document, body, FakeElement };
}

function createHarness(options = {}) {
    const { document, body, FakeElement } = createFakeDom();
    const winListeners = new Map();
    const dispatchedEvents = [];
    const toasts = [];
    const storageMap = new Map();
    const saveCalls = [];
    const sideEffects = [];

    const window = {
        document,
        appState: {},
        lanlan_config: { lanlan_name: 'Neko', model_type: 'live2d' },
        proactiveChatEnabled: false,
        proactiveVisionEnabled: true,
        focusModeEnabled: false,
        mergeMessagesEnabled: false,
        avatarReactionBubbleEnabled: true,
        avatarBubbleTextEnabled: true,
        mouseTrackingEnabled: true,
        captureSelfUiMaskEnabled: true,
        visitEnabled: false,
        visitVoiceEnabled: true,
        nekoVisitSettings: {
            ENTRY_ATTR: 'data-neko-visit-settings-entry',
            isReleased: () => true,
            onVisitEnabledChanged: (v) => sideEffects.push(['visitEnabled', v]),
        },
        nekoAutoGoodbye: {
            _enabled: true,
            isAutoCatEnabled() { return this._enabled; },
            setAutoCatEnabled(v) { this._enabled = !!v; sideEffects.push(['autoCat', !!v]); },
        },
        nekoIdleCat1Playground: {
            _enabled: false,
            isGravityCatEnabled() { return this._enabled; },
            setGravityCatEnabled(v) { this._enabled = !!v; sideEffects.push(['gravityCat', !!v]); },
        },
        nekoIdleCatAudio: {
            _enabled: true,
            isEnabled() { return this._enabled; },
            setEnabled(v) { this._enabled = !!v; sideEffects.push(['catAudio', !!v]); },
        },
        saveNEKOSettings() {
            saveCalls.push({
                proactiveChatEnabled: window.proactiveChatEnabled,
                proactiveVisionEnabled: window.proactiveVisionEnabled,
                focusModeEnabled: window.focusModeEnabled,
                mergeMessagesEnabled: window.mergeMessagesEnabled,
            });
        },
        resetProactiveChatBackoff() { sideEffects.push(['resetProactiveChatBackoff']); },
        stopProactiveChatSchedule() { sideEffects.push(['stopProactiveChatSchedule']); },
        acquireProactiveVisionAfterUserEnable() { sideEffects.push(['acquireProactiveVisionAfterUserEnable']); },
        releaseProactiveVisionStream() { sideEffects.push(['releaseProactiveVisionStream']); },
        stopProactiveVisionDuringSpeech() { sideEffects.push(['stopProactiveVisionDuringSpeech']); },
        showStatusToast(message, duration) { toasts.push({ message, duration }); },
        matchMedia: () => ({ matches: true }),
        requestAnimationFrame: (fn) => { fn(); return 1; },
        addEventListener(type, fn) {
            if (!winListeners.has(type)) winListeners.set(type, new Set());
            winListeners.get(type).add(fn);
        },
        removeEventListener(type, fn) {
            if (winListeners.has(type)) winListeners.get(type).delete(fn);
        },
        dispatchEvent(event) {
            dispatchedEvents.push(event);
            const set = winListeners.get(event.type);
            if (set) {
                for (const fn of Array.from(set)) fn(event);
            }
            return true;
        },
    };

    const localStorage = {
        getItem(k) { return storageMap.has(k) ? storageMap.get(k) : null; },
        setItem(k, v) { storageMap.set(k, String(v)); },
        removeItem(k) { storageMap.delete(k); },
    };

    const fetchImpl = options.fetch || (async () => ({ ok: false, status: 404, json: async () => ({}) }));

    const sandbox = {
        window,
        document,
        localStorage,
        navigator: { mediaDevices: null },
        fetch: fetchImpl,
        AbortController,
        CustomEvent: class CustomEvent {
            constructor(type, init = {}) {
                this.type = type;
                this.detail = init.detail;
            }
        },
        Event: class Event {
            constructor(type, init = {}) {
                this.type = type;
                this.bubbles = !!init.bubbles;
            }
        },
        setTimeout: (fn, ms) => {
            const t = setTimeout(fn, ms);
            if (t && typeof t.unref === 'function') t.unref();
            return t;
        },
        clearTimeout,
        setInterval,
        clearInterval,
        requestAnimationFrame: (fn) => { fn(); return 1; },
        getComputedStyle: () => ({ lineHeight: '20px' }),
        console: { log() {}, warn() {}, error() {} },
    };
    window.window = window;
    window.HTMLInputElement = FakeElement;
    window.HTMLElement = FakeElement;
    window.Element = FakeElement;
    window.localStorage = localStorage;
    window.CustomEvent = sandbox.CustomEvent;
    window.Event = sandbox.Event;
    window.fetch = fetchImpl;

    vm.createContext(sandbox);
    vm.runInContext(readText(NEKO_UI_JS_PATH), sandbox, { filename: 'neko-ui.js' });
    if (options.loadStore !== false) {
        vm.runInContext(flatDomainScript(STORE_JS_PATH), sandbox, { filename: 'app-settings-store.js' });
    }
    if (options.loadPopup !== false) {
        vm.runInContext(readText(POPUP_JS_PATH), sandbox, { filename: 'avatar-ui-popup.js' });
        vm.runInContext(readText(POPUP_CONFIG_JS_PATH), sandbox, { filename: 'avatar-ui-popup-config.js' });
    }
    if (options.loadMenu !== false) {
        vm.runInContext(readText(MENU_JS_PATH), sandbox, { filename: 'avatar-ui-menu.js' });
    }

    return { sandbox, window, document, body, dispatchedEvents, toasts, storageMap, saveCalls, sideEffects };
}

test('static guard: avatar-ui-menu.js removes all legacyToggle and proxyRow synthetic clicks', () => {
    const menuSrc = readText(MENU_JS_PATH);
    assert.equal(/\blegacyToggle\b/.test(menuSrc), false, 'avatar-ui-menu.js must have 0 legacyToggle references');
    assert.equal(/\bproxyRow\b/.test(menuSrc), false, 'avatar-ui-menu.js must have 0 proxyRow references');
    assert.equal(/_createSettingsToggleItem/.test(menuSrc), false, 'avatar-ui-menu.js must not call _createSettingsToggleItem');
    assert.equal(/legacy\.click\s*\(/.test(menuSrc), false, 'avatar-ui-menu.js must not synthesize legacy.click()');
    assert.match(menuSrc, /function pillRow\(/, 'avatar-ui-menu.js must define declarative pillRow');
    assert.match(menuSrc, /function switchRow\(/, 'avatar-ui-menu.js must define declarative switchRow');
    assert.match(menuSrc, /function checkCell\(/, 'avatar-ui-menu.js must define declarative checkCell');
});

test('static guard: neko-avatar-menu.css removes legacy .nk-check[role="switch"] and !important overrides', () => {
    const cssSrc = readText(MENU_CSS_PATH);
    const stripComments = (text) => text.replace(/\/\*[\s\S]*?\*\//g, '');
    assert.equal(/\.nk-check\[role="switch"\]/.test(stripComments(cssSrc)), false, 'neko-avatar-menu.css must remove legacy .nk-check[role="switch"] inline override rules');

    const toggleBlock = stripComments(cssSrc.split('/* 快捷面板里的声明式开关行（pillRow）', 2)[1].split('/* ---------- 4.', 1)[0]);
    assert.equal(toggleBlock.includes('!important'), false, 'toggle-row / switch-shim CSS block must not rely on !important');

    const setrowBlock = stripComments(cssSrc.split('/* 设置行：左边一句人话', 2)[1].split('/* 话题：几列文字', 1)[0]);
    assert.equal(setrowBlock.includes('!important'), false, 'setrow / switchRow CSS block must not rely on !important');
});

test('runtime guard: quick panel pillRow and settings window preserve dual anchors and avoid synthetic DOM clicks', async () => {
    const { window, document, body, saveCalls, sideEffects } = createHarness();
    const strictManager = {
        _createSettingsToggleItem() {
            throw new Error('legacy _createSettingsToggleItem must never be called by NekoAvatarMenu');
        },
        _getMouseTrackingState() {
            return window.mouseTrackingEnabled !== false;
        },
        _onMouseTrackingToggle(enabled) {
            window.mouseTrackingEnabled = enabled;
            sideEffects.push(['mouseTracking', enabled]);
        },
    };

    const popup = document.createElement('div');
    popup.id = 'live2d-popup-settings';
    body.appendChild(popup);
    window.NekoAvatarMenu.buildQuickPanel(strictManager, 'live2d', popup);

    // Quick panel dual anchors: outer #live2d-toggle-<id> (role="switch") + inner <input id="live2d-<id>" data-neko-setting="...">
    const quickChatOuter = document.getElementById('live2d-toggle-proactive-chat');
    const quickChatInput = document.getElementById('live2d-proactive-chat');
    assert.ok(quickChatOuter, 'missing outer #live2d-toggle-proactive-chat');
    assert.equal(quickChatOuter.getAttribute('role'), 'switch');
    assert.ok(quickChatInput, 'missing inner #live2d-proactive-chat');
    assert.equal(quickChatInput.type, 'checkbox');
    assert.equal(quickChatInput.dataset.nekoSetting, 'proactiveChatEnabled');
    assert.equal(quickChatOuter.querySelector('#live2d-proactive-chat'), quickChatInput);

    const quickVisionOuter = document.getElementById('live2d-toggle-proactive-vision');
    const quickVisionInput = document.getElementById('live2d-proactive-vision');
    assert.ok(quickVisionOuter, 'missing outer #live2d-toggle-proactive-vision');
    assert.equal(quickVisionOuter.getAttribute('role'), 'switch');
    assert.ok(quickVisionInput, 'missing inner #live2d-proactive-vision');
    assert.equal(quickVisionInput.type, 'checkbox');
    assert.equal(quickVisionInput.dataset.nekoSetting, 'proactiveVisionEnabled');
    assert.equal(quickVisionInput.dataset.nekoInverted, 'false');

    // Guard against synthetic .click() on quick-panel anchors when toggling from settings window.
    let quickChatClicks = 0;
    let quickVisionClicks = 0;
    const origChatClick = quickChatOuter.click.bind(quickChatOuter);
    const origVisionClick = quickVisionOuter.click.bind(quickVisionOuter);
    quickChatOuter.click = () => { quickChatClicks += 1; return origChatClick(); };
    quickVisionOuter.click = () => { quickVisionClicks += 1; return origVisionClick(); };

    // Open Settings Window and visit chat, avatar, privacy, social sections.
    const settingsRoot = window.NekoAvatarMenu.openSettings(strictManager, 'live2d', 'chat');
    for (const sec of ['avatar', 'privacy', 'social', 'chat']) {
        const navBtn = settingsRoot.querySelector(`[data-nk-nav="${sec}"]`);
        assert.ok(navBtn, `missing nav button for ${sec}`);
        navBtn.click();
    }

    // All migrated settings controls must expose BOTH outer id="${prefix}-toggle-${id}"
    // and inner <input type="checkbox" id="${prefix}-${id}" data-neko-setting="${key}">.
    // switchRow keeps role="switch" on outer; checkCell (<label class="nk-check">) MUST NOT set role="switch"
    // so it never triggers static/neko-ui.js LEGACY_HOSTS (.nk-check[role="switch"]) double/triple paw-flash.
    const expectedAnchors = [
        ['focus-mode', 'allowInterrupt', false],
        ['merge-messages', 'mergeMessagesEnabled', false],
        ['avatar-reaction-bubble', 'avatarReactionBubbleEnabled', false],
        ['mouse-tracking-toggle', 'mouseTrackingEnabled', false],
        ['auto-cat', 'autoCatEnabled', false],
        ['cat-audio', 'catAudioEnabled', false],
        ['gravity-cat', 'gravityCatEnabled', false],
        ['capture-self-ui-mask', 'captureSelfUiMaskEnabled', false],
        ['screenshot-local-save', 'screenshotLocalSave', false],
        ['visit-enabled', 'visitEnabled', true],
        ['visit-voice', 'visitVoiceEnabled', false],
    ];

    for (const [legacyId, storeKey, isSwitchRow] of expectedAnchors) {
        const outer = document.getElementById(`live2d-toggle-${legacyId}`);
        const input = document.getElementById(`live2d-${legacyId}`);
        assert.ok(outer, `missing outer anchor #live2d-toggle-${legacyId}`);
        if (isSwitchRow) {
            assert.equal(outer.getAttribute('role'), 'switch', `switchRow outer #live2d-toggle-${legacyId} must have role="switch"`);
            assert.equal(input.closest('[role="switch"]'), outer, `#live2d-${legacyId} must resolve closest('[role="switch"]') to outer anchor`);
        } else {
            assert.equal(outer.getAttribute('role'), null, `checkCell outer #live2d-toggle-${legacyId} must NOT have role="switch" (avoids neko-ui.js LEGACY_HOSTS double flash)`);
            assert.equal(outer.matches('.nk-check[role="switch"]'), false);
        }
        assert.ok(input, `missing inner checkbox #live2d-${legacyId}`);
        assert.equal(input.type, 'checkbox', `#live2d-${legacyId} must be a checkbox`);
        assert.equal(input.dataset.nekoSetting, storeKey, `#live2d-${legacyId} must carry data-neko-setting="${storeKey}"`);
    }

    // Toggling settings-window proactiveChatEnabled must write directly to NekoSettingsStore without synthetic quick-panel click.
    const settingsChatSwitch = settingsRoot.querySelector('[data-neko-setting="proactiveChatEnabled"]').closest('[role="switch"]');
    assert.notEqual(settingsChatSwitch, quickChatOuter, 'settings window row must be distinct from quick panel row');
    assert.equal(settingsChatSwitch.id, '', 'settings window must not duplicate quick panel #live2d-toggle-proactive-chat id');
    settingsChatSwitch.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(quickChatClicks, 0, 'settings window must NOT synthesize .click() on quick panel');
    assert.equal(window.NekoSettingsStore.get('proactiveChatEnabled'), true);
    assert.equal(quickChatOuter.getAttribute('aria-checked'), 'true', 'quick panel must stay synced via NekoSettingsStore.subscribe');
    assert.equal(quickChatInput.checked, true);
    assert.ok(saveCalls.length >= 1, 'store write must trigger persistence');

    // Toggling settings-window proactiveVisionEnabled must write directly to NekoSettingsStore without synthetic quick-panel click.
    settingsRoot.querySelector('[data-nk-nav="privacy"]').click();
    const settingsVisionSwitch = settingsRoot.querySelector('[data-neko-setting="proactiveVisionEnabled"]').closest('[role="switch"]');
    assert.notEqual(settingsVisionSwitch, quickVisionOuter);
    assert.equal(settingsVisionSwitch.id, '', 'settings window must not duplicate quick panel #live2d-toggle-proactive-vision id');
    settingsVisionSwitch.click();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(quickVisionClicks, 0, 'settings window must NOT synthesize .click() on quick panel');
    assert.equal(window.NekoSettingsStore.get('proactiveVisionEnabled'), false);
    assert.equal(quickVisionOuter.getAttribute('aria-checked'), 'false');
    assert.equal(quickVisionInput.checked, false);
});

test('runtime guard: screenshotLocalSave stays hidden remotely and reveals/persists/emits event locally', async () => {
    // 1. Remote / reverse-proxy deployment: available = false -> stays hidden.
    const remote = createHarness({
        fetch: async (url) => {
            if (url === '/api/screenshot/available') {
                return { ok: true, status: 200, json: async () => ({ available: false, enabled: false }) };
            }
            return { ok: false, status: 404, json: async () => ({}) };
        },
    });
    remote.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
    await new Promise((r) => setTimeout(r, 10));
    const remoteEntry = remote.document.getElementById('live2d-toggle-screenshot-local-save');
    assert.ok(remoteEntry, 'screenshot-local-save entry should exist in DOM');
    assert.equal(remoteEntry.style.display, 'none', 'remote deployment must keep screenshotLocalSave hidden');
    assert.equal(remoteEntry.getAttribute('aria-disabled'), 'true');

    // 2. Local direct deployment: available = true -> reveals, persists, dispatches event, handles 500 toast + 403 hide.
    const postBodies = [];
    let postBehavior = 'ok';
    const local = createHarness({
        fetch: async (url, init = {}) => {
            if (url === '/api/screenshot/available') {
                return { ok: true, status: 200, json: async () => ({ available: true, enabled: false }) };
            }
            if (url === '/api/screenshot/settings' && init.method === 'POST') {
                const body = JSON.parse(init.body || '{}');
                postBodies.push(body);
                if (postBehavior === 'ok') {
                    return { ok: true, status: 200, json: async () => ({ success: true, enabled: body.enabled }) };
                }
                if (postBehavior === '500') {
                    return { ok: false, status: 500, json: async () => ({ success: false }) };
                }
                if (postBehavior === '403') {
                    return { ok: false, status: 403, json: async () => ({ success: false, error: 'local_access_required' }) };
                }
            }
            return { ok: false, status: 404, json: async () => ({}) };
        },
    });
    local.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
    await new Promise((r) => setTimeout(r, 20));
    const localEntry = local.document.getElementById('live2d-toggle-screenshot-local-save');
    const localInput = local.document.getElementById('live2d-screenshot-local-save');
    assert.ok(localEntry && localInput);
    assert.equal(localEntry.style.display, '', 'local deployment must reveal screenshotLocalSave');
    assert.equal(localInput.checked, false);

    // Enable -> POST succeeds -> emits neko-screenshot-local-save-changed & writes localStorage sync key.
    localEntry.click();
    await new Promise((r) => setTimeout(r, 20));
    assert.deepEqual(postBodies, [{ enabled: true }]);
    assert.equal(localInput.checked, true);
    assert.equal(localEntry.getAttribute('role'), null);
    const changeEvents = local.dispatchedEvents.filter((e) => e.type === 'neko-screenshot-local-save-changed');
    assert.equal(changeEvents.length, 1);
    assert.equal(changeEvents[0].detail.enabled, true);
    assert.equal(JSON.parse(local.storageMap.get('nekoScreenshotLocalSaveSync')).enabled, true);

    // Disable with 500 failure -> rolls back to true and shows status toast.
    postBehavior = '500';
    localEntry.click();
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(localInput.checked, true, 'failed POST must roll back checkbox');
    assert.equal(local.toasts.length, 1, 'failed POST must display failure toast');

    // Disable with 403 local_access_required -> re-hides control and shows failure toast.
    postBehavior = '403';
    localEntry.click();
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(localEntry.style.display, 'none', '403 local_access_required must re-hide screenshotLocalSave');
    assert.equal(local.toasts.length, 2);
});

test('runtime guard: avatar-ui-popup _createSettingsToggleItem and createSettingsPopupShowSync delegate to NekoSettingsStore', async () => {
    const { sandbox, window, document, body } = createHarness();
    const storeWrites = [];
    const origSet = window.NekoSettingsStore.set.bind(window.NekoSettingsStore);
    window.NekoSettingsStore.set = (key, value) => {
        storeWrites.push([key, value]);
        return origSet(key, value);
    };

    class TestManager {}
    window.AvatarPopupMixin.apply(TestManager.prototype, 'live2d', {
        getMouseTrackingState: () => window.mouseTrackingEnabled !== false,
    });
    const manager = new TestManager();

    // Legacy toggle item (backward compatibility for tutorial/preview) delegates side effects to NekoSettingsStore.
    const visionItem = manager._createSettingsToggleItem({
        id: 'proactive-vision',
        label: '隐私模式',
        inverted: true,
        controlStyle: 'slider',
    });
    body.appendChild(visionItem);
    const visionCb = visionItem.querySelector('#live2d-proactive-vision');
    assert.equal(visionCb.dataset.nekoSetting, 'proactiveVisionEnabled');
    assert.equal(visionCb.checked, false, 'proactiveVisionEnabled=true with inverted=true starts unchecked');

    visionItem.click();
    await Promise.resolve();
    assert.deepEqual(storeWrites, [['proactiveVisionEnabled', false]]);
    assert.equal(window.NekoSettingsStore.get('proactiveVisionEnabled'), false);

    // createSettingsPopupShowSync proxies through NekoSettingsStore.subscribe when popup is visible.
    const popup = document.createElement('div');
    popup.id = 'live2d-popup-settings';
    popup.style.display = 'flex';
    popup.appendChild(visionItem);
    body.appendChild(popup);

    const onShow = sandbox.createSettingsPopupShowSync('live2d');
    onShow.call(manager, popup, 'settings');
    assert.equal(visionCb.checked, true);

    // External update through NekoSettingsStore updates visible popup automatically via subscription.
    await origSet('proactiveVisionEnabled', true);
    assert.equal(visionCb.checked, false, 'visible popup must follow NekoSettingsStore.subscribe updates');

    // When popup is closed, subscription does not mutate hidden checkboxes.
    popup.style.display = 'none';
    await origSet('proactiveVisionEnabled', false);
    assert.equal(visionCb.checked, false, 'hidden popup must not be mutated by subscription');
});

test('runtime guard: createSettingsPopupShowSync lazily subscribes when app-settings-store.js loads after avatar-ui-popup-config.js', async () => {
    // Mirror exact templates/index.html load order: popup.js -> popup-config.js -> app-settings-store.js.
    const { sandbox, window, document, body } = createHarness({ loadStore: false, loadMenu: false });
    assert.equal(window.NekoSettingsStore, undefined, 'store must not be loaded before popup-config');

    const onShow = sandbox.createSettingsPopupShowSync('live2d');
    vm.runInContext(flatDomainScript(STORE_JS_PATH), sandbox, { filename: 'app-settings-store.js' });
    assert.ok(window.NekoSettingsStore, 'store loaded after popup-config');

    class TestManager {}
    window.AvatarPopupMixin.apply(TestManager.prototype, 'live2d', {});
    const manager = new TestManager();
    const chatItem = manager._createSettingsToggleItem({
        id: 'proactive-chat',
        label: '主动搭话',
        controlStyle: 'slider',
    });
    const popup = document.createElement('div');
    popup.id = 'live2d-popup-settings';
    popup.style.display = 'flex';
    popup.appendChild(chatItem);
    body.appendChild(popup);
    const chatCb = chatItem.querySelector('#live2d-proactive-chat');

    // First popup show attaches the deferred store subscription and aligns checkbox state.
    onShow.call(manager, popup, 'settings');
    assert.equal(chatCb.checked, false);

    await window.NekoSettingsStore.set('proactiveChatEnabled', true);
    assert.equal(chatCb.checked, true, 'deferred store subscription must sync visible popup on store updates');
});

test('regression probes 1A/1B: input.updateStyle preserves caller-written checked value without overwriting from store', () => {
    // PROBE 1A: MMD cursorFollow diverges from NekoSettingsStore.mouseTrackingEnabled.
    const mmdEnv = createHarness();
    mmdEnv.window.mouseTrackingEnabled = true;
    const settingsRoot = mmdEnv.window.NekoAvatarMenu.openSettings({}, 'mmd', 'avatar');
    const trackingOuter = mmdEnv.document.getElementById('mmd-toggle-mouse-tracking-toggle');
    const trackingInput = mmdEnv.document.getElementById('mmd-mouse-tracking-toggle');
    assert.ok(trackingOuter && trackingInput);
    assert.equal(trackingInput.checked, true);

    const popup = mmdEnv.document.createElement('div');
    popup.id = 'mmd-popup-settings';
    popup.style.display = 'flex';
    mmdEnv.body.appendChild(popup);
    const onShowMmd = mmdEnv.sandbox.createSettingsPopupShowSync('mmd');
    onShowMmd.call({ _getMouseTrackingState: () => false }, popup, 'settings');
    assert.equal(trackingInput.checked, false, 'PROBE 1A: input.updateStyle must not overwrite MMD mouseTracking=false back to true');
    assert.equal(trackingOuter.getAttribute('role'), null);
    assert.ok(settingsRoot);

    // PROBE 1B: NekoSettingsStore absent (pre-load fallback) while window.proactiveChatEnabled=true.
    const noStoreEnv = createHarness({ loadStore: false });
    noStoreEnv.window.proactiveChatEnabled = true;
    const quickPopup = noStoreEnv.document.createElement('div');
    quickPopup.id = 'live2d-popup-settings';
    quickPopup.style.display = 'flex';
    noStoreEnv.body.appendChild(quickPopup);
    noStoreEnv.window.NekoAvatarMenu.buildQuickPanel({}, 'live2d', quickPopup);
    const chatOuter = noStoreEnv.document.getElementById('live2d-toggle-proactive-chat');
    const chatInput = noStoreEnv.document.getElementById('live2d-proactive-chat');
    const onShowNoStore = noStoreEnv.sandbox.createSettingsPopupShowSync('live2d');
    onShowNoStore.call({}, quickPopup, 'settings');
    assert.equal(chatInput.checked, true, 'PROBE 1B: fallback sync must keep proactiveChatEnabled=true when NekoSettingsStore is absent');
    assert.equal(chatOuter.getAttribute('aria-checked'), 'true');
});

test('regression probe 2: settlesLater screenshotLocalSave disables control immediately while POST is in flight', async () => {
    let resolvePost = null;
    const env = createHarness({
        fetch: async (url, init = {}) => {
            if (url === '/api/screenshot/available') {
                return { ok: true, status: 200, json: async () => ({ available: true, enabled: false }) };
            }
            if (url === '/api/screenshot/settings' && init.method === 'POST') {
                return new Promise((resolve) => {
                    resolvePost = () => resolve({ ok: true, status: 200, json: async () => ({ success: true, enabled: true }) });
                });
            }
            return { ok: false, status: 404, json: async () => ({}) };
        },
    });
    env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
    await new Promise((r) => setTimeout(r, 20));
    const entry = env.document.getElementById('live2d-toggle-screenshot-local-save');
    const input = env.document.getElementById('live2d-screenshot-local-save');
    assert.equal(entry.style.display, '');
    assert.equal(input.disabled, false);
    assert.equal(entry.getAttribute('aria-disabled'), 'false');

    // Click while POST is held: optimistic checked=true AND disabled immediately during in-flight request.
    entry.click();
    assert.equal(env.window.NekoSettingsStore.isPending('screenshotLocalSave'), true);
    assert.equal(input.checked, true, 'optimistic checked state must show immediately');
    assert.equal(input.disabled, true, 'PROBE 2: input must be disabled while settlesLater POST is in flight');
    assert.equal(entry.getAttribute('aria-disabled'), 'true', 'PROBE 2: outer aria-disabled must be true while in flight');

    // Settle POST -> control re-enables cleanly.
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(typeof resolvePost, 'function');
    resolvePost();
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(env.window.NekoSettingsStore.isPending('screenshotLocalSave'), false);
    assert.equal(input.disabled, false);
    assert.equal(entry.getAttribute('aria-disabled'), 'false');
    assert.equal(input.checked, true);
});

test('regression probes 3A/3B: declarative screenshotLocalSave avoids inline style/tabIndex pollution and deduplicates storage GET', async () => {
    let availableFetchCount = 0;
    let serverEnabled = true;
    const env = createHarness({
        fetch: async (url) => {
            if (url === '/api/screenshot/available') {
                availableFetchCount += 1;
                return { ok: true, status: 200, json: async () => ({ available: true, enabled: serverEnabled }) };
            }
            return { ok: false, status: 404, json: async () => ({}) };
        },
    });

    env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
    await new Promise((r) => setTimeout(r, 20));
    const entry = env.document.getElementById('live2d-toggle-screenshot-local-save');
    const input = env.document.getElementById('live2d-screenshot-local-save');
    assert.equal(entry.style.display, '');
    assert.equal(input.checked, true);
    assert.equal(availableFetchCount, 1);

    // PROBE 3A: neko-avatar-popup-opening must not pollute declarative <label class="nk-check"> with inline opacity/cursor/tabIndex or flicker display:none.
    env.window.dispatchEvent(new env.sandbox.CustomEvent('neko-avatar-popup-opening', {
        detail: { buttonId: 'settings', popupId: 'live2d-popup-settings' },
    }));
    assert.equal(entry.style.display, '', 'PROBE 3A: declarative entry must not flicker to display:none');
    assert.equal(entry.style.opacity, undefined, 'PROBE 3A: declarative entry must not get inline style.opacity');
    assert.equal(entry.style.cursor, undefined, 'PROBE 3A: declarative entry must not get inline style.cursor');
    assert.equal(entry.hasAttribute('tabIndex'), false, 'PROBE 3A: declarative <label> must not get duplicate tabIndex attribute');
    await new Promise((r) => setTimeout(r, 20));

    // PROBE 3B: a single cross-window storage event must trigger exactly ONE GET /api/screenshot/available (not 2).
    const countBeforeStorage = availableFetchCount;
    serverEnabled = false;
    const storageEvent = new env.sandbox.Event('storage');
    storageEvent.key = 'nekoScreenshotLocalSaveSync';
    env.window.dispatchEvent(storageEvent);
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(availableFetchCount - countBeforeStorage, 1, 'PROBE 3B: single storage event must issue exactly 1 GET /api/screenshot/available');
    assert.equal(input.checked, false, 'declarative entry must reflect refreshed server state after storage event');
});

test('regression verifier probes: non-page provider stays fail-closed on event and legacy unavailable key falls back cleanly', async () => {
    // REPRO_NON_PAGE_AVAIL: under a non-page provider (e.g. desktop), neko-screenshot-local-save-changed must stay fail-closed.
    const env = createHarness();
    env.window.NekoSettingsStore.use({
        name: 'desktop',
        keys: () => [],
        has: () => false,
        isAvailable: () => false,
        get: () => undefined,
        set: () => Promise.resolve(false),
        read: () => Promise.resolve({}),
    });
    assert.equal(env.window.nekoScreenshotLocalSaveSettings.getState().available, false);
    env.window.dispatchEvent(new env.sandbox.CustomEvent('neko-screenshot-local-save-changed', {
        detail: { enabled: true },
    }));
    assert.equal(
        env.window.nekoScreenshotLocalSaveSettings.getState().available,
        false,
        'REPRO_NON_PAGE_AVAIL: non-page provider must not flip screenshotLocalSaveState.available to true'
    );

    // REPRO_LEGACY_VISIT_UNAVAIL: when NekoSettingsStore.has('visitEnabled') is true but isAvailable is false,
    // backward-compatible _createSettingsToggleItem must fall back cleanly instead of bouncing back via !writable.
    const legacyEnv = createHarness();
    legacyEnv.window.nekoVisitSettings = undefined;
    legacyEnv.window.visitEnabled = false;
    assert.equal(legacyEnv.window.NekoSettingsStore.has('visitEnabled'), true);
    assert.equal(legacyEnv.window.NekoSettingsStore.isAvailable('visitEnabled'), false);

    class LegacyManager {}
    legacyEnv.window.AvatarPopupMixin.apply(LegacyManager.prototype, 'live2d', {});
    const manager = new LegacyManager();
    const visitItem = manager._createSettingsToggleItem({
        id: 'visit-enabled',
        label: '串门',
        controlStyle: 'slider',
    });
    legacyEnv.body.appendChild(visitItem);
    const visitCb = visitItem.querySelector('#live2d-visit-enabled');
    assert.equal(visitCb.checked, false);

    visitItem.click();
    await new Promise((r) => setTimeout(r, 10));
    assert.equal(visitCb.checked, true, 'REPRO_LEGACY_VISIT_UNAVAIL: legacy toggle must stay checked on fallback');
    assert.equal(legacyEnv.window.visitEnabled, true, 'REPRO_LEGACY_VISIT_UNAVAIL: legacy fallback must update window.visitEnabled');
});

test('regression Greptile P1: storage event during pending screenshotLocalSave write reconciles after HTTP 500 failure (with and without popup)', async () => {
    for (const loadPopup of [true, false]) {
        let availableGets = 0;
        let serverEnabled = false;
        let resolveFailedPost = null;

        const env = createHarness({
            loadPopup,
            fetch: async (url, init = {}) => {
                if (url === '/api/screenshot/available') {
                    availableGets += 1;
                    return { ok: true, status: 200, json: async () => ({ available: true, enabled: serverEnabled }) };
                }
                if (url === '/api/screenshot/settings' && init.method === 'POST') {
                    return new Promise((resolve) => {
                        resolveFailedPost = () => resolve({ ok: false, status: 500, json: async () => ({ success: false }) });
                    });
                }
                return { ok: false, status: 404, json: async () => ({}) };
            },
        });

        env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
        await new Promise((r) => setTimeout(r, 20));
        const entry = env.document.getElementById('live2d-toggle-screenshot-local-save');
        const input = env.document.getElementById('live2d-screenshot-local-save');
        assert.equal(entry.style.display, '');
        assert.equal(input.checked, false);
        const getsBeforeClick = availableGets;

        // Start in-flight local POST from declarative checkbox.
        entry.click();
        assert.equal(env.window.NekoSettingsStore.isPending('screenshotLocalSave'), true);
        assert.equal(input.disabled, true);

        // Another window enables saving and broadcasts via localStorage storage event while our POST is still pending.
        serverEnabled = true;
        const storageEvent = new env.sandbox.Event('storage');
        storageEvent.key = 'nekoScreenshotLocalSaveSync';
        env.window.dispatchEvent(storageEvent);
        await new Promise((r) => setTimeout(r, 15));
        assert.equal(availableGets - getsBeforeClick, 0, `loadPopup=${loadPopup}: no premature GET while write is in flight`);

        // Local POST fails with HTTP 500 -> rolls back briefly, shows toast, then runs EXACTLY ONE reconciliation GET.
        assert.equal(typeof resolveFailedPost, 'function');
        resolveFailedPost();
        await new Promise((r) => setTimeout(r, 30));

        assert.equal(availableGets - getsBeforeClick, 1, `loadPopup=${loadPopup}: exactly 1 reconciliation GET must run after pending write settles`);
        assert.equal(env.toasts.length, 1, `loadPopup=${loadPopup}: failed POST must still notify user via toast`);
        assert.equal(input.checked, true, `loadPopup=${loadPopup}: UI must reconcile to server enabled=true after 500 rollback`);
        assert.equal(input.disabled, false);
    }
});

test('regression #535/#541: close settings, switch tab, reopen privacy, or external store.set during pending write reconciles cleanly with zero ghost GETs', async () => {
    function dispatchSyncStorage(env) {
        const storageEvent = new env.sandbox.Event('storage');
        storageEvent.key = 'nekoScreenshotLocalSaveSync';
        env.window.dispatchEvent(storageEvent);
    }

    // 1. close_during_pending & close_before_storage (both loadPopup=true and loadPopup=false) + no spurious GET on next normal HTTP 200 click.
    for (const loadPopup of [true, false]) {
        for (const closeBeforeStorage of [false, true]) {
            let availableGets = 0;
            let serverEnabled = false;
            let postMode = '500';
            let resolvePost = null;

            const env = createHarness({
                loadPopup,
                fetch: async (url, init = {}) => {
                    if (url === '/api/screenshot/available') {
                        availableGets += 1;
                        return { ok: true, status: 200, json: async () => ({ available: true, enabled: serverEnabled }) };
                    }
                    if (url === '/api/screenshot/settings' && init.method === 'POST') {
                        if (postMode === '200') {
                            const body = JSON.parse(init.body || '{}');
                            serverEnabled = body.enabled === true;
                            return { ok: true, status: 200, json: async () => ({ success: true, enabled: serverEnabled }) };
                        }
                        return new Promise((resolve) => {
                            resolvePost = () => resolve({ ok: false, status: 500, json: async () => ({ success: false }) });
                        });
                    }
                    return { ok: false, status: 404, json: async () => ({}) };
                },
            });

            env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
            await new Promise((r) => setTimeout(r, 20));
            const entry = env.document.getElementById('live2d-toggle-screenshot-local-save');
            const getsBeforeClick = availableGets;

            entry.click();
            assert.equal(env.window.NekoSettingsStore.isPending('screenshotLocalSave'), true);

            serverEnabled = true;
            if (closeBeforeStorage) {
                env.window.dispatchEvent(new env.sandbox.Event('live2d-goodbye-click'));
                assert.equal(env.document.querySelectorAll('[data-neko-screenshot-local-save-entry]').length, 0);
                dispatchSyncStorage(env);
            } else {
                dispatchSyncStorage(env);
                env.window.dispatchEvent(new env.sandbox.Event('live2d-goodbye-click'));
                assert.equal(env.document.querySelectorAll('[data-neko-screenshot-local-save-entry]').length, 0);
            }
            await new Promise((r) => setTimeout(r, 15));
            assert.equal(availableGets - getsBeforeClick, 0, `loadPopup=${loadPopup} closeBeforeStorage=${closeBeforeStorage}: no premature GET`);

            resolvePost();
            await new Promise((r) => setTimeout(r, 30));
            assert.equal(availableGets - getsBeforeClick, 1, `loadPopup=${loadPopup} closeBeforeStorage=${closeBeforeStorage}: must reconcile store even while settings closed`);
            assert.equal(env.window.NekoSettingsStore.get('screenshotLocalSave'), true);

            // Reopen settings and do a normal HTTP 200 toggle with NO storage event -> must NOT fire any ghost GET.
            env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
            await new Promise((r) => setTimeout(r, 20));
            const entry2 = env.document.getElementById('live2d-toggle-screenshot-local-save');
            const input2 = env.document.getElementById('live2d-screenshot-local-save');
            assert.equal(input2.checked, true);
            postMode = '200';
            const getsBefore2ndClick = availableGets;
            entry2.click();
            await new Promise((r) => setTimeout(r, 30));
            assert.equal(availableGets - getsBefore2ndClick, 0, `loadPopup=${loadPopup} closeBeforeStorage=${closeBeforeStorage}: zero ghost GET on subsequent click`);
            assert.equal(input2.checked, false);
        }
    }

    // 2. PROBE_X2 (loadPopup=true): switch tab to appearance unmounting localSave during pending write.
    {
        let availableGets = 0;
        let serverEnabled = false;
        let postMode = '500';
        let resolvePost = null;
        const env = createHarness({
            loadPopup: true,
            fetch: async (url, init = {}) => {
                if (url === '/api/screenshot/available') {
                    availableGets += 1;
                    return { ok: true, status: 200, json: async () => ({ available: true, enabled: serverEnabled }) };
                }
                if (url === '/api/screenshot/settings' && init.method === 'POST') {
                    if (postMode === '200') {
                        const body = JSON.parse(init.body || '{}');
                        serverEnabled = body.enabled === true;
                        return { ok: true, status: 200, json: async () => ({ success: true, enabled: serverEnabled }) };
                    }
                    return new Promise((resolve) => {
                        resolvePost = () => resolve({ ok: false, status: 500, json: async () => ({ success: false }) });
                    });
                }
                return { ok: false, status: 404, json: async () => ({}) };
            },
        });
        env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
        await new Promise((r) => setTimeout(r, 20));
        // CodeRabbit #1: initial Privacy probe must keep legacy nekoScreenshotLocalSaveSettings.getState() hydrated & aligned.
        assert.deepEqual(Object.assign({}, env.window.nekoScreenshotLocalSaveSettings.getState()), {
            available: true,
            enabled: false,
            hydrated: true,
            saving: false,
        });
        const entry = env.document.getElementById('live2d-toggle-screenshot-local-save');
        const getsBeforeClick = availableGets;
        entry.click();
        serverEnabled = true;
        dispatchSyncStorage(env);
        env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'appearance');
        assert.equal(env.document.querySelectorAll('[data-neko-screenshot-local-save-entry]').length, 0);
        await new Promise((r) => setTimeout(r, 15));
        assert.equal(availableGets - getsBeforeClick, 0, 'PROBE_X2: no premature GET while pending');

        assert.equal(typeof resolvePost, 'function');
        resolvePost();
        await new Promise((r) => setTimeout(r, 30));
        assert.equal(availableGets - getsBeforeClick, 1, 'PROBE_X2: rebuilding on appearance tab during pending write must still reconcile store');
        assert.equal(env.window.NekoSettingsStore.get('screenshotLocalSave'), true);
        assert.equal(env.window.nekoScreenshotLocalSaveSettings.getState().enabled, true);

        const privacyNav = env.document.querySelector('[data-nk-nav="privacy"]');
        assert.ok(privacyNav);
        privacyNav.click();
        await new Promise((r) => setTimeout(r, 20));
        assert.equal(env.document.getElementById('live2d-screenshot-local-save').checked, true);
        postMode = '200';
        const getsBeforeNext = availableGets;
        env.document.getElementById('live2d-toggle-screenshot-local-save').click();
        await new Promise((r) => setTimeout(r, 30));
        assert.equal(availableGets - getsBeforeNext, 0, 'PROBE_X2: zero ghost GET after switching back');

        // CodeRabbit Nitpick #1: real nav-button switch to appearance keeps privacy section connected but hidden,
        // and the SAME control reconciles cleanly once POST 500 settles and user switches back via privacy nav.
        postMode = '500';
        resolvePost = null;
        const hiddenEntry = env.document.getElementById('live2d-toggle-screenshot-local-save');
        const hiddenInput = env.document.getElementById('live2d-screenshot-local-save');
        const privacySection = env.document.querySelector('[data-nk-section="privacy"]');
        assert.equal(hiddenInput.checked, false);
        const getsBeforeNavSwitch = availableGets;
        hiddenEntry.click();
        serverEnabled = true;
        dispatchSyncStorage(env);
        const appearanceNav = env.document.querySelector('[data-nk-nav="appearance"]');
        assert.ok(appearanceNav);
        appearanceNav.click();
        assert.equal(hiddenEntry.isConnected, true, 'nav switch keeps privacy control connected');
        assert.equal(privacySection.hidden, true, 'nav switch hides privacy section');
        await new Promise((r) => setTimeout(r, 15));
        assert.equal(availableGets - getsBeforeNavSwitch, 0, 'nav switch during pending must not fire premature GET');

        assert.equal(typeof resolvePost, 'function');
        resolvePost();
        await new Promise((r) => setTimeout(r, 30));
        assert.equal(availableGets - getsBeforeNavSwitch, 1, 'nav switch during pending must reconcile once after POST 500');
        privacyNav.click();
        assert.equal(privacySection.hidden, false);
        assert.equal(env.document.getElementById('live2d-toggle-screenshot-local-save'), hiddenEntry, 'must be the exact same mounted control');
        assert.equal(hiddenInput.checked, true, 'same hidden control must reflect reconciled enabled=true');
    }

    // 3. PROBE_Z (both loadPopup=false and loadPopup=true): close & reopen Privacy tab while POST #1 is still in flight, then storage arrives and POST fails 500.
    for (const loadPopup of [false, true]) {
        let availableGets = 0;
        let serverEnabled = false;
        let resolvePost = null;
        const env = createHarness({
            loadPopup,
            fetch: async (url, init = {}) => {
                if (url === '/api/screenshot/available') {
                    availableGets += 1;
                    return { ok: true, status: 200, json: async () => ({ available: true, enabled: serverEnabled }) };
                }
                if (url === '/api/screenshot/settings' && init.method === 'POST') {
                    return new Promise((resolve) => {
                        resolvePost = () => resolve({ ok: false, status: 500, json: async () => ({ success: false }) });
                    });
                }
                return { ok: false, status: 404, json: async () => ({}) };
            },
        });
        env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
        await new Promise((r) => setTimeout(r, 20));
        const entry1 = env.document.getElementById('live2d-toggle-screenshot-local-save');
        const getsBeforeClick = availableGets;

        entry1.click();
        assert.equal(env.window.NekoSettingsStore.isPending('screenshotLocalSave'), true);

        // Close and reopen Privacy tab while POST #1 is still pending -> mounts fresh entry2.
        env.window.dispatchEvent(new env.sandbox.Event('live2d-goodbye-click'));
        env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
        const entry2 = env.document.getElementById('live2d-toggle-screenshot-local-save');
        const input2 = env.document.getElementById('live2d-screenshot-local-save');
        assert.notEqual(entry2, entry1);
        assert.equal(input2.disabled, true, `PROBE_Z loadPopup=${loadPopup}: reopened checkbox must reflect in-flight disabled state`);

        serverEnabled = true;
        dispatchSyncStorage(env);
        await new Promise((r) => setTimeout(r, 15));
        assert.equal(availableGets - getsBeforeClick, 0, `PROBE_Z loadPopup=${loadPopup}: zero premature GET on reopen or storage while pending`);

        resolvePost();
        await new Promise((r) => setTimeout(r, 30));
        assert.equal(availableGets - getsBeforeClick, 1, `PROBE_Z loadPopup=${loadPopup}: exactly 1 reconciliation GET after POST 500`);
        assert.equal(env.window.NekoSettingsStore.get('screenshotLocalSave'), true);
        assert.equal(input2.checked, true, `PROBE_Z loadPopup=${loadPopup}: reopened checkbox must reconcile to true`);
        assert.equal(input2.disabled, false);
    }

        // 3b. CodeRabbit #3: reopen Privacy during pending POST WITHOUT any storage event -> queues deferred probe and reconciles after HTTP 500.
        for (const loadPopup of [false, true]) {
            let availableGets = 0;
            let serverEnabled = false;
            let resolvePost = null;
            const env = createHarness({
                loadPopup,
                fetch: async (url, init = {}) => {
                    if (url === '/api/screenshot/available') {
                        availableGets += 1;
                        return { ok: true, status: 200, json: async () => ({ available: true, enabled: serverEnabled }) };
                    }
                    if (url === '/api/screenshot/settings' && init.method === 'POST') {
                        return new Promise((resolve) => {
                            resolvePost = () => resolve({ ok: false, status: 500, json: async () => ({ success: false }) });
                        });
                    }
                    return { ok: false, status: 404, json: async () => ({}) };
                },
            });
            env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
            await new Promise((r) => setTimeout(r, 20));
            const entry1 = env.document.getElementById('live2d-toggle-screenshot-local-save');
            const getsBeforeClick = availableGets;
            entry1.click();

            // Backend state changed elsewhere without storage event; user closes & reopens Privacy while POST #1 is still in flight.
            serverEnabled = true;
            env.window.dispatchEvent(new env.sandbox.Event('live2d-goodbye-click'));
            env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
            const input2 = env.document.getElementById('live2d-screenshot-local-save');
            await new Promise((r) => setTimeout(r, 15));
            assert.equal(availableGets - getsBeforeClick, 0, `CodeRabbit #3 loadPopup=${loadPopup}: zero premature GET on reopen while pending`);

            resolvePost();
            await new Promise((r) => setTimeout(r, 30));
            assert.equal(availableGets - getsBeforeClick, 1, `CodeRabbit #3 loadPopup=${loadPopup}: deferred reopen probe must fire once after POST 500`);
            assert.equal(env.window.NekoSettingsStore.get('screenshotLocalSave'), true);
            assert.equal(input2.checked, true, `CodeRabbit #3 loadPopup=${loadPopup}: checkbox must reflect server true after deferred reopen probe`);
        }

    // 4. external_store_set_no_popup (#535 #2): external NekoSettingsStore.set while loadPopup=false + storage during pending + HTTP 500.
    {
        let availableGets = 0;
        let serverEnabled = false;
        let resolvePost = null;
        const env = createHarness({
            loadPopup: false,
            fetch: async (url, init = {}) => {
                if (url === '/api/screenshot/available') {
                    availableGets += 1;
                    return { ok: true, status: 200, json: async () => ({ available: true, enabled: serverEnabled }) };
                }
                if (url === '/api/screenshot/settings' && init.method === 'POST') {
                    return new Promise((resolve) => {
                        resolvePost = () => resolve({ ok: false, status: 500, json: async () => ({ success: false }) });
                    });
                }
                return { ok: false, status: 404, json: async () => ({}) };
            },
        });
        env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'privacy');
        await new Promise((r) => setTimeout(r, 20));
        const input = env.document.getElementById('live2d-screenshot-local-save');
        const getsBeforeExternal = availableGets;

        const externalPromise = env.window.NekoSettingsStore.set('screenshotLocalSave', true);
        assert.equal(env.window.NekoSettingsStore.isPending('screenshotLocalSave'), true);

        serverEnabled = true;
        dispatchSyncStorage(env);
        await new Promise((r) => setTimeout(r, 15));
        assert.equal(availableGets - getsBeforeExternal, 0, 'external_store_set_no_popup: zero premature GET');

        resolvePost();
        await externalPromise;
        await new Promise((r) => setTimeout(r, 30));
        assert.equal(availableGets - getsBeforeExternal, 1, 'external_store_set_no_popup: exactly 1 reconciliation GET');
        assert.equal(env.window.NekoSettingsStore.get('screenshotLocalSave'), true);
        assert.equal(input.checked, true);
    }

    // 5. Non-page provider (desktop) storage event stays fail-closed (0 GETs, available remains false).
    {
        let availableGets = 0;
        const env = createHarness({
            loadPopup: true,
            fetch: async (url) => {
                if (url === '/api/screenshot/available') {
                    availableGets += 1;
                    return { ok: true, status: 200, json: async () => ({ available: true, enabled: true }) };
                }
                return { ok: false, status: 404, json: async () => ({}) };
            },
        });
        env.window.NekoSettingsStore.use({
            name: 'desktop',
            keys: () => [],
            has: () => false,
            isAvailable: () => false,
            get: () => undefined,
            set: () => Promise.resolve(false),
            read: () => Promise.resolve({}),
        });
        const entry = env.document.createElement('div');
        entry.setAttribute('data-neko-screenshot-local-save-entry', '');
        env.body.appendChild(entry);
        dispatchSyncStorage(env);
        await new Promise((r) => setTimeout(r, 20));
        assert.equal(availableGets, 0, 'non-page provider must not trigger fallback /api/screenshot/available GET on storage event');
        assert.equal(env.window.nekoScreenshotLocalSaveSettings.getState().available, false);
    }
});

test('regression cloud-pr-review R1: checkCell fires single paw flash via real neko-ui.js, popup-config filters unrelated keys, and quick panel claims/reclaims anchors', async () => {
    // 1. Must-fix 4948279133: clicking a declarative checkCell (<label class="nk-check">) triggers
    //    real static/neko-ui.js flash (is-just-lit) / flashOff (is-just-unlit) EXACTLY ONCE (never 2-3x via LEGACY_HOSTS).
    {
        const env = createHarness();
        // Enable animations and async 2-frame rAF so static/neko-ui.js playMoment + LEGACY_HOSTS run like a real browser.
        env.window.matchMedia = () => ({ matches: false });
        env.window.requestAnimationFrame = (fn) => setTimeout(fn, 0);
        env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'chat');
        const cell = env.document.getElementById('live2d-toggle-merge-messages');
        const input = env.document.getElementById('live2d-merge-messages');
        const mark = cell.querySelector('.nk-pawmark');
        assert.ok(cell && input && mark);
        assert.equal(cell.getAttribute('role'), null, 'checkCell must not set role="switch" on outer <label class="nk-check">');
        assert.equal(cell.matches('.nk-check[role="switch"]'), false);

        const flashLog = [];
        const origAdd = mark.classList.add.bind(mark.classList);
        mark.classList.add = (...names) => {
            for (const n of names) {
                if (n === 'is-just-lit' || n === 'is-just-unlit') flashLog.push(n);
            }
            return origAdd(...names);
        };

        // Click label to turn ON (false -> true): flush >2 rAF ticks.
        cell.click();
        await new Promise((r) => setTimeout(r, 30));
        assert.equal(input.checked, true);
        assert.deepEqual(flashLog, ['is-just-lit'], 'enabling checkCell must trigger paw flash exactly once');

        // Click label again to turn OFF (true -> false).
        flashLog.length = 0;
        cell.click();
        await new Promise((r) => setTimeout(r, 30));
        assert.equal(input.checked, false);
        assert.deepEqual(flashLog, ['is-just-unlit'], 'disabling checkCell must trigger paw flashOff exactly once');
        if (typeof mark._nekoFlashDone === 'function') mark._nekoFlashDone();
    }

    // 2. Optional #1 (avatar-ui-popup-config.js:153): store subscription filters out unrelated high-frequency keys (e.g. voiceVolume).
    {
        const env = createHarness();
        const popup = env.document.createElement('div');
        popup.id = 'live2d-popup-settings';
        popup.style.display = 'flex';
        let quickSyncCalls = 0;
        popup._nkQuickSync = () => { quickSyncCalls += 1; };
        env.body.appendChild(popup);

        const subscribers = [];
        env.window.NekoSettingsStore = {
            provider: 'page',
            has: (k) => k === 'proactiveChatEnabled' || k === 'proactiveVisionEnabled' || k === 'voiceVolume',
            get: () => true,
            getDisplayState: () => ({ value: true, available: true, pending: false }),
            subscribe: (fn) => {
                subscribers.push(fn);
                return () => {
                    const idx = subscribers.indexOf(fn);
                    if (idx >= 0) subscribers.splice(idx, 1);
                };
            },
        };
        const onShow = env.sandbox.createSettingsPopupShowSync('live2d');
        onShow.call({}, popup, 'settings');
        assert.equal(quickSyncCalls, 1);
        assert.equal(subscribers.length, 1);

        // Unrelated high-frequency key must NOT trigger full popup sync.
        subscribers[0]({ key: 'voiceVolume', value: 75 });
        subscribers[0]({ key: 'menuOpacity', value: 80 });
        assert.equal(quickSyncCalls, 1, 'unrelated store keys must be ignored by popup show sync');

        // Relevant key, alias key (privacyMode), theme/palette (Greptile P2 4949450418), and broadcast (no key) MUST sync.
        subscribers[0]({ key: 'proactiveChatEnabled', value: true });
        assert.equal(quickSyncCalls, 2);
        subscribers[0]({ key: 'privacyMode', value: false });
        assert.equal(quickSyncCalls, 3);
        subscribers[0]({ key: 'theme', value: 'dark' });
        assert.equal(quickSyncCalls, 4, 'theme change must refresh quick panel sun/moon icon');
        subscribers[0]({ key: 'palette', value: 'night' });
        assert.equal(quickSyncCalls, 5, 'palette change must refresh quick panel theme state');
        subscribers[0]({});
        assert.equal(quickSyncCalls, 6);
    }

    // 3. Optional #2 (avatar-ui-menu.js:136): quick panel takes priority for shared tutorial anchors even when built
    //    while settings window is already open, and settings reclaims them once quick panel is removed.
    {
        const env = createHarness();
        const settingsRoot = env.window.NekoAvatarMenu.openSettings({}, 'live2d', 'chat');
        const settingsChatSwitch = settingsRoot.querySelector('[data-neko-setting="proactiveChatEnabled"]').closest('[role="switch"]');
        const settingsChatInput = settingsRoot.querySelector('[data-neko-setting="proactiveChatEnabled"]');
        assert.equal(settingsChatSwitch.id, 'live2d-toggle-proactive-chat', 'settings window holds anchor when quick panel is absent');
        assert.equal(settingsChatInput.id, 'live2d-proactive-chat');

        // Now build quick panel while settings window is still open -> quick panel claims canonical tutorial anchors with 0 duplicate IDs.
        const quickPopup = env.document.createElement('div');
        quickPopup.id = 'live2d-popup-settings';
        env.body.appendChild(quickPopup);
        env.window.NekoAvatarMenu.buildQuickPanel({}, 'live2d', quickPopup);

        const quickChatOuter = env.document.getElementById('live2d-toggle-proactive-chat');
        const quickChatInput = env.document.getElementById('live2d-proactive-chat');
        assert.ok(quickChatOuter && quickChatInput);
        assert.notEqual(quickChatOuter, settingsChatSwitch, 'quick panel must take priority for #live2d-toggle-proactive-chat');
        assert.equal(settingsChatSwitch.id, '', 'settings window must release duplicate outer id');
        assert.equal(settingsChatInput.id, '', 'settings window must release duplicate input id');

        // Remove quick panel -> next settings _nkSync() cleanly reclaims canonical anchor IDs.
        quickPopup.remove();
        settingsChatSwitch._nkSync();
        assert.equal(settingsChatSwitch.id, 'live2d-toggle-proactive-chat', 'settings window must reclaim outer anchor after quick panel disconnects');
        assert.equal(settingsChatInput.id, 'live2d-proactive-chat');
        assert.equal(env.document.getElementById('live2d-toggle-proactive-chat'), settingsChatSwitch);
    }
});
