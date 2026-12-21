'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');

function createMiniDom() {
    class MiniClassList {
        constructor(el) {
            this.el = el;
            this.set = new Set();
        }
        add(...tokens) { tokens.forEach(t => this.set.add(t)); }
        remove(...tokens) { tokens.forEach(t => this.set.delete(t)); }
        toggle(token, force) {
            if (force === undefined) {
                if (this.set.has(token)) { this.set.delete(token); return false; }
                this.set.add(token); return true;
            }
            if (force) this.set.add(token); else this.set.delete(token);
            return !!force;
        }
        contains(token) { return this.set.has(token); }
    }

    function matchesSimpleSelector(el, sel) {
        if (!sel || !el) return false;
        const s = sel.trim();
        if (s.startsWith('#')) return el.id === s.slice(1);
        if (s.startsWith('.')) return el.classList.contains(s.slice(1));
        const attrMatch = s.match(/^([a-zA-Z0-9_-]*)\[([a-zA-Z0-9_:-]+)="([^"]*)"\]$/);
        if (attrMatch) {
            const [, tag, attr, val] = attrMatch;
            if (tag && el.tagName !== tag.toUpperCase()) return false;
            if (attr === 'name') return el.name === val;
            if (attr === 'data-testid') return el.dataset.testid === val;
            if (attr === 'value') return el.value === val;
            return el.getAttribute(attr) === val;
        }
        if (s === 'select:not(.conversation-language-select)') {
            return el.tagName === 'SELECT' && !el.classList.contains('conversation-language-select');
        }
        if (s === 'input, textarea, select:not(.conversation-language-select)') {
            return el.tagName === 'INPUT' || el.tagName === 'TEXTAREA'
                || (el.tagName === 'SELECT' && !el.classList.contains('conversation-language-select'));
        }
        if (s === 'input, textarea') {
            return el.tagName === 'INPUT' || el.tagName === 'TEXTAREA';
        }
        return el.tagName === s.toUpperCase();
    }

    function findAll(root, selector) {
        const selectors = selector.split(',').map(x => x.trim()).filter(Boolean);
        const out = [];
        function walk(node) {
            for (const child of node.children) {
                if (selectors.some(sel => matchesSimpleSelector(child, sel))) {
                    out.push(child);
                }
                walk(child);
            }
        }
        walk(root);
        return out;
    }

    class MiniElement {
        constructor(tagName) {
            this.tagName = String(tagName || 'div').toUpperCase();
            this.children = [];
            this.parentNode = null;
            this.parentElement = null;
            this.dataset = {};
            this.style = { setProperty() {} };
            this.attributes = {};
            this.listeners = new Map();
            this.classList = new MiniClassList(this);
            this._className = '';
            this._textContent = '';
            this._innerHTML = '';
            this._value = '';
            this.disabled = false;
            this.readOnly = false;
            this.required = false;
            this.checked = false;
            this.selected = false;
            this.name = '';
            this.id = '';
            this.type = '';
            this.title = '';
            this.label = '';
            this.scrollLeft = 0;
            this.scrollWidth = 0;
            this.tabIndex = 0;
        }
        get className() { return this._className; }
        set className(v) {
            this._className = String(v || '');
            this.classList.set = new Set(this._className.split(/\s+/).filter(Boolean));
        }
        get textContent() { return this._textContent; }
        set textContent(v) { this._textContent = String(v ?? ''); }
        get innerHTML() { return this._innerHTML; }
        set innerHTML(v) {
            this._innerHTML = String(v ?? '');
            if (this._innerHTML === '') {
                this.children.forEach(c => { c.parentNode = null; c.parentElement = null; });
                this.children = [];
            }
        }
        get firstChild() { return this.children[0] || null; }
        get childNodes() { return this.children; }
        get isConnected() {
            let cur = this;
            while (cur) {
                if (cur === doc.body) return true;
                cur = cur.parentNode;
            }
            return false;
        }
        get options() {
            const opts = [];
            for (const c of this.children) {
                if (c.tagName === 'OPTION') opts.push(c);
                else if (c.tagName === 'OPTGROUP') {
                    for (const gc of c.children) {
                        if (gc.tagName === 'OPTION') opts.push(gc);
                    }
                }
            }
            return opts;
        }
        get value() {
            if (this.tagName === 'SELECT') {
                const opts = this.options;
                const sel = opts.find(o => o.selected);
                if (sel) return sel.value;
                return opts[0] ? opts[0].value : '';
            }
            return this._value;
        }
        set value(v) {
            const str = String(v ?? '');
            if (this.tagName === 'SELECT') {
                const opts = this.options;
                let matched = false;
                for (const o of opts) {
                    if (!matched && o.value === str) {
                        o.selected = true;
                        matched = true;
                    } else {
                        o.selected = false;
                    }
                }
                this._value = matched ? str : (opts[0] ? opts[0].value : '');
            } else {
                this._value = str;
            }
        }
        get selectedIndex() {
            const opts = this.options;
            const idx = opts.findIndex(o => o.selected);
            return idx >= 0 ? idx : (opts.length > 0 ? 0 : -1);
        }
        appendChild(child) {
            if (child.parentNode) child.parentNode.removeChild(child);
            this.children.push(child);
            child.parentNode = this;
            child.parentElement = this;
            return child;
        }
        append(...nodes) { nodes.forEach(n => this.appendChild(n)); }
        removeChild(child) {
            const idx = this.children.indexOf(child);
            if (idx >= 0) {
                this.children.splice(idx, 1);
                child.parentNode = null;
                child.parentElement = null;
            }
            return child;
        }
        remove() {
            if (this.parentNode) this.parentNode.removeChild(this);
        }
        setAttribute(k, v) {
            this.attributes[k] = String(v);
            if (k === 'id') this.id = String(v);
            if (k === 'name') this.name = String(v);
        }
        removeAttribute(k) {
            delete this.attributes[k];
        }
        getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attributes, k) ? this.attributes[k] : null; }
        addEventListener(type, fn) {
            if (!this.listeners.has(type)) this.listeners.set(type, new Set());
            this.listeners.get(type).add(fn);
        }
        removeEventListener(type, fn) {
            this.listeners.get(type)?.delete(fn);
        }
        dispatchEvent(evt) {
            const eventObj = evt || { type: '' };
            if (!eventObj.target) eventObj.target = this;
            for (const fn of Array.from(this.listeners.get(eventObj.type) || [])) {
                fn.call(this, eventObj);
            }
            return true;
        }
        click() {
            if (typeof this.onclick === 'function') this.onclick({ target: this, stopPropagation() {}, preventDefault() {} });
            return this.dispatchEvent({ type: 'click', target: this, stopPropagation() {}, preventDefault() {} });
        }
        querySelectorAll(sel) { return findAll(this, sel); }
        querySelector(sel) { return findAll(this, sel)[0] || null; }
        closest(sel) {
            let cur = this;
            while (cur) {
                if (matchesSimpleSelector(cur, sel)) return cur;
                cur = cur.parentNode;
            }
            return null;
        }
        focus() {}
        getBoundingClientRect() { return { top: 0, bottom: 20, left: 0, right: 100, width: 100, height: 20 }; }
    }

    const docListeners = new Map();
    const doc = {
        body: new MiniElement('body'),
        title: 'Initial Title',
        createElement(tag) { return new MiniElement(tag); },
        getElementById(id) { return findAll(doc.body, `#${id}`)[0] || null; },
        querySelectorAll(sel) { return findAll(doc.body, sel); },
        querySelector(sel) { return findAll(doc.body, sel)[0] || null; },
        addEventListener(type, fn) {
            if (!docListeners.has(type)) docListeners.set(type, new Set());
            docListeners.get(type).add(fn);
        },
        removeEventListener(type, fn) { docListeners.get(type)?.delete(fn); },
    };
    return { doc, MiniElement };
}

function loadCardFormContext(fetchImpl) {
    const { doc, MiniElement } = createMiniDom();
    const winListeners = new Map();
    const messages = [];
    const win = {
        document: doc,
        t: null,
        i18n: { language: 'zh-CN' },
        localStorage: { getItem: () => null, setItem: () => {} },
        characterCards: {},
        addEventListener(type, fn) {
            if (!winListeners.has(type)) winListeners.set(type, new Set());
            winListeners.get(type).add(fn);
        },
        removeEventListener(type, fn) { winListeners.get(type)?.delete(fn); },
        dispatchEvent(evt) {
            for (const fn of Array.from(winListeners.get(evt.type) || [])) {
                fn.call(win, evt);
            }
            return true;
        },
        innerHeight: 800,
        requestAnimationFrame: () => 1,
        cancelAnimationFrame: () => {},
        nekoCharacterProfileSync: {
            getSyncChoice: async () => false,
            afterCardSave: async () => {},
            afterSave: async () => {},
        },
    };
    class EventMock { constructor(type, opts = {}) { this.type = type; this.detail = opts.detail; } }

    const ctx = vm.createContext({
        window: win,
        document: doc,
        Element: MiniElement,
        Event: EventMock,
        CustomEvent: EventMock,
        CSS: { escape: v => String(v) },
        AbortController,
        getComputedStyle: () => ({
            paddingTop: '0',
            paddingBottom: '0',
            borderTopWidth: '0',
            borderBottomWidth: '0',
            lineHeight: '20',
            minHeight: '0',
            maxHeight: 'none',
        }),
        console,
        fetch: fetchImpl,
        setTimeout,
        clearTimeout,
        requestAnimationFrame: () => 1,
        cancelAnimationFrame: () => {},
        encodeURIComponent,
        URLSearchParams,
        screen: { width: 1920, height: 1080 },
        showMessage: (msg, type) => messages.push({ msg, type }),
        showAlert: async () => {},
        showAlertDialog: async () => {},
        ensureValidCharacterProfileName: async () => true,
        ensureSafeExistingCharacterPathName: async () => true,
        collectCharacterFields: (form, opts) => {
            const data = Object.assign({}, (opts && opts.baseData) || {});
            const exclude = new Set((opts && opts.excludeFieldNames) || []);
            const fieldOrder = [];
            form.querySelectorAll('input, textarea').forEach(el => {
                if (el.name && !exclude.has(el.name)) {
                    data[el.name] = el.value;
                    fieldOrder.push(el.name);
                }
            });
            return { data, duplicateKey: false, fieldOrder };
        },
        attachCharacterFieldOrderPayload: () => {},
        buildLocalCatgirlRawData: (name, data) => ({ '档案名': name, ...data }),
        syncCharacterCardCache: () => {},
        applyLocalVoiceIdToRawData: (raw, voiceId) => { raw.voice_id = voiceId; },
        setLocalRawDataFieldOrder: () => {},
        mergeFreshCatgirlRawDataWithLocal: (fresh, local) => Object.assign({}, fresh, local),
        loadCharacterData: async () => ({
            '猫娘': {
                NekoA: { '档案名': 'NekoA', model_type: 'live2d', live2d: 'mao_pro' },
            },
        }),
        loadCharacterCards: async () => {},
        closeCatgirlPanel: () => {},
        panelAttachAutoSaveListener: () => {},
        createVoiceConfigSwitchOpId: () => 'op-1',
        notifyVoiceConfigSwitching: () => {},
        readCharacterPersonalitySelection: (cat) => {
            const override = cat && cat._reserved && cat._reserved.persona_override;
            if (override && override.preset_id) {
                return { hasOverride: true, displayName: override.preset_id };
            }
            return { hasOverride: false, displayName: '' };
        },
        getWorkshopHiddenFields: () => ['voice_id', 'model_type', 'live2d', '_reserved'],
        getOrderedCharacterFieldKeys: (cat, exclude) => {
            const ex = new Set(exclude || []);
            return Object.keys(cat || {}).filter(k => !ex.has(k));
        },
        normalizeCharacterFieldName: (k) => String(k || '').trim(),
        buildCharacterLanguagePreferenceRow: () => null,
        openManagedPopup: () => null,
    });
    win.window = win;

    const voiceUtilsCode = fs.readFileSync(
        path.join(ROOT, 'static/js/voice_display_utils.js'),
        'utf8'
    );
    vm.runInContext(voiceUtilsCode, ctx);

    const code = fs.readFileSync(
        path.join(ROOT, 'static/js/character_card_manager/card-form-and-actions.js'),
        'utf8'
    );
    vm.runInContext(code, ctx);
    return { ctx, win, doc, messages };
}

function languageCardHarness(languageRequest) {
    const cache = [];
    const response = (status, payload) => ({
        status, ok: status === 200, json: async () => payload, clone() { return this; },
    });
    const { ctx, win, doc } = loadCardFormContext(async (url, init = {}) => {
        if (url === '/api/characters/character/NekoA/language-preference') {
            return languageRequest(init.body && JSON.parse(init.body), response);
        }
        return response(200, { success: true, voices: {}, selection: { mode: 'default' } });
    });
    win.nekoLocalMutationSecurity = {
        getMutationHeaders: async () => ({}), refreshToken: async () => {},
    };
    win.setConversationLanguagePreference = (language, name) => {
        cache.push(language);
        win.dispatchEvent({
            type: 'neko:conversation-language-changed',
            detail: { character_name: name, language },
        });
    };
    const host = doc.createElement('div');
    doc.body.appendChild(host);
    async function open(raw) {
        ctx.buildCatgirlDetailForm('NekoA', raw, false, host);
        await new Promise(resolve => setImmediate(resolve));
        return host.querySelector('[data-testid="character-language-preference"]');
    }
    return { ctx, win, host, cache, open };
}

test('character language: a replaced card cannot be retargeted by a conflict refresh or token retry', async () => {
    const original = 'a'.repeat(32), replacement = 'b'.repeat(32);
    const puts = [];
    let current = original;
    const { ctx, win, cache, open } = languageCardHarness((body, reply) => {
        if (!body) return reply(200, {
            success: true, language: current === original ? 'en' : 'ko', character_uid: current,
        });
        puts.push(body);
        if (puts.length === 1) return reply(403, { error_code: 'csrf_validation_failed' });
        if (body.character_uid !== current) return reply(409, { error_code: 'language_preference_superseded' });
        return reply(200, { success: true, language: body.language, character_uid: current });
    });
    const select = await open({ _reserved: { character_uid: original } });
    current = replacement;
    select.value = 'ja';
    select.dispatchEvent(new ctx.Event('change'));
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(puts, Array(2).fill({ language: 'ja', character_uid: original }));
    assert.deepEqual(cache, ['en', 'ko']);
    assert.equal(select.value, 'ko');
    assert.equal(select.dataset.previousValue, 'ko');
    assert.equal(select.disabled, true);
    win.dispatchEvent({
        type: 'neko:conversation-language-changed', detail: { character_name: 'NekoA', language: 'pt' },
    });
    await ctx._saveCharacterLanguagePreference('NekoA', select, null);
    assert.equal(select.disabled, true);
    assert.equal(puts.length, 2);
    const fresh = await open({ _reserved: { character_uid: replacement } });
    assert.equal(fresh.disabled, false);
    fresh.value = 'ru';
    await ctx._saveCharacterLanguagePreference('NekoA', fresh, null);
    assert.deepEqual(puts.at(-1), { language: 'ru', character_uid: replacement });
});

test('character language: the initial by-name lookup cannot replace the identity shown on the card', async () => {
    const puts = [];
    const { ctx, open } = languageCardHarness((body, reply) => {
        if (body) puts.push(body);
        return reply(200, { success: true, language: 'ko', character_uid: 'b'.repeat(32) });
    });
    const select = await open({ _reserved: { character_uid: 'a'.repeat(32) } });
    assert.equal(select.disabled, true);
    assert.equal(select.value, 'ko');
    await ctx._saveCharacterLanguagePreference('NekoA', select, null);
    assert.deepEqual(puts, []);
});

test('character language: use the first available UID for saves and cleanup, leaving legacy requests unchanged', async () => {
    const uid = 'c'.repeat(32);
    for (const [raw, readUid, saveUid, expectedFirst, expectedRetry] of [
        [{ _reserved: { character_uid: uid } }, null, null, uid, uid],
        [{ character_uid: uid }, null, null, uid, uid],
        [{}, uid, null, uid, uid],
        [{}, null, uid, null, uid],
        [{ _reserved: { character_uid: 'bad' } }, null, null, null, null],
    ]) {
        const puts = [];
        const { ctx, open } = languageCardHarness((body, reply) => {
            if (!body) return reply(200, { success: true, language: 'en', character_uid: readUid });
            puts.push(body);
            return reply(200, {
                partial_success: true, language: 'ja', character_uid: saveUid,
                recovery_backup_cleanup_failed: true, recovery_backup_cleanup_pending: true,
            });
        });
        const select = await open(raw);
        select.value = 'ja';
        await ctx._saveCharacterLanguagePreference('NekoA', select, null);
        await ctx._saveCharacterLanguagePreference('NekoA', select, null);
        assert.deepEqual(puts, [
            { language: 'ja', ...(expectedFirst && { character_uid: expectedFirst }) },
            { language: 'ja', retry_cleanup_only: true, ...(expectedRetry && { character_uid: expectedRetry }) },
        ]);
    }
});

test('character language: a late reply for a closed panel cannot publish into the replacement cache', async () => {
    const original = 'd'.repeat(32), replacement = 'e'.repeat(32);
    let finish;
    let current = original;
    const { ctx, cache, open } = languageCardHarness((body, reply) => {
        if (!body) return reply(200, {
            success: true, language: current === original ? 'en' : 'ko', character_uid: current,
        });
        return new Promise(resolve => {
            finish = () => resolve(reply(200, { success: true, language: 'ja', character_uid: original }));
        });
    });
    const old = await open({ _reserved: { character_uid: original } });
    old.value = 'ja';
    const save = ctx._saveCharacterLanguagePreference('NekoA', old, null);
    current = replacement;
    const fresh = await open({ _reserved: { character_uid: replacement } });
    finish();
    await save;
    assert.deepEqual(cache, ['en', 'ko']);
    assert.equal(fresh.value, 'ko');
});

test('F0050: _loadPanelVoices failure preserves saved voice_id and prevents /unregister_voice', async () => {
    for (const mode of ['http500', 'badJson', 'networkError']) {
        for (const savedVoiceId of ['custom123', 'gsv:speaker1']) {
            const calls = [];
            const fetchImpl = async (url, init = {}) => {
                calls.push({ url: String(url), method: init.method || 'GET', body: init.body });
                if (String(url) === '/api/characters/voices') {
                    if (mode === 'http500') return { ok: false, status: 500, json: async () => ({}) };
                    if (mode === 'badJson') return { ok: true, status: 200, json: async () => { throw new SyntaxError('bad json'); } };
                    throw new Error('network down');
                }
                if (String(url).startsWith('/api/characters/catgirl/')) {
                    return { ok: true, status: 200, json: async () => ({ success: true, character_name: 'NekoA' }) };
                }
                return { ok: true, status: 200, json: async () => ({ success: true }) };
            };

            const { ctx, doc } = loadCardFormContext(fetchImpl);
            const overlay = doc.createElement('div');
            overlay.className = 'catgirl-panel-overlay active';
            const container = doc.createElement('div');
            overlay.appendChild(container);
            doc.body.appendChild(overlay);

            ctx.buildCatgirlDetailForm('NekoA', {
                '档案名': 'NekoA',
                '性格': '温柔',
                voice_id: savedVoiceId,
                model_type: 'vrm',
            }, false, container);

            const form = container.querySelector('form');
            await form._voicesLoadPromise;

            const voiceSelect = form.querySelector('select[name="voice_id"]');
            assert.equal(voiceSelect._voiceCatalogLoaded, false, `${mode}/${savedVoiceId}: catalog loaded must be false`);
            assert.equal(voiceSelect.value, savedVoiceId, `${mode}/${savedVoiceId}: select.value must preserve saved voice_id`);
            const optValues = voiceSelect.options.map(o => o.value);
            assert.ok(optValues.includes(savedVoiceId), `${mode}/${savedVoiceId}: fallback option must exist`);

            // Even if select.value somehow turned empty without user interaction, save must NOT unregister
            voiceSelect.value = '';
            const ok = await ctx.saveCatgirlFromPanel(form, 'NekoA', false);
            assert.equal(ok, true);
            assert.equal(
                calls.some(c => c.url.includes('/unregister_voice')),
                false,
                `${mode}/${savedVoiceId}: must never POST /unregister_voice when catalog failed to load`
            );
        }
    }
});

test('F0050: explicit user selection of empty voice after 200 catalog load still calls /unregister_voice', async () => {
    const calls = [];
    const fetchImpl = async (url, init = {}) => {
        const u = String(url);
        calls.push({ url: u, method: init.method || 'GET', body: init.body });
        if (u === '/api/characters/voices') {
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    voices: { custom123: { prefix: 'CustomVoice', provider: 'minimax', source: 'clone' } },
                    free_voices: {},
                    native_voices: {},
                }),
            };
        }
        if (u === '/api/characters/custom_tts_voices?provider=gptsovits') {
            return { ok: true, status: 200, json: async () => ({ success: true, voices: [] }) };
        }
        if (u === '/api/characters/catgirl/NekoA' && (init.method || 'GET') === 'PUT') {
            return { ok: true, status: 200, json: async () => ({ success: true, character_name: 'NekoA' }) };
        }
        if (u === '/api/characters/catgirl/NekoA/unregister_voice' && init.method === 'POST') {
            return { ok: true, status: 200, json: async () => ({ success: true }) };
        }
        if (u === '/api/characters/character/NekoA/language-preference') {
            return { ok: true, status: 200, json: async () => ({ success: true, language: 'auto' }) };
        }
        throw new Error('Unexpected fetch URL: ' + u);
    };

    const { ctx, doc } = loadCardFormContext(fetchImpl);
    const overlay = doc.createElement('div');
    overlay.className = 'catgirl-panel-overlay active';
    const container = doc.createElement('div');
    overlay.appendChild(container);
    doc.body.appendChild(overlay);

    ctx.buildCatgirlDetailForm('NekoA', {
        '档案名': 'NekoA',
        '性格': '温柔',
        voice_id: 'custom123',
        model_type: 'vrm',
    }, false, container);

    const form = container.querySelector('form');
    await form._voicesLoadPromise;

    const voiceSelect = form.querySelector('select[name="voice_id"]');
    assert.equal(voiceSelect._voiceCatalogLoaded, true);
    voiceSelect.value = '';
    voiceSelect.dispatchEvent({ type: 'change' });

    await ctx.saveCatgirlFromPanel(form, 'NekoA', false);
    assert.equal(
        calls.some(c => c.url === '/api/characters/catgirl/NekoA/unregister_voice' && c.method === 'POST'),
        true,
        'explicit clear after successful catalog load must call /unregister_voice'
    );
});

test('F0050 (nitpick #2): explicit user selection of empty voice after 500 catalog failure still calls /unregister_voice', async () => {
    const calls = [];
    const fetchImpl = async (url, init = {}) => {
        const u = String(url);
        calls.push({ url: u, method: init.method || 'GET', body: init.body });
        if (u === '/api/characters/voices') {
            return { ok: false, status: 500, json: async () => ({}) };
        }
        if (u === '/api/characters/catgirl/NekoA' && (init.method || 'GET') === 'PUT') {
            return { ok: true, status: 200, json: async () => ({ success: true, character_name: 'NekoA' }) };
        }
        if (u === '/api/characters/catgirl/NekoA/unregister_voice' && init.method === 'POST') {
            return { ok: true, status: 200, json: async () => ({ success: true }) };
        }
        if (u === '/api/characters/character/NekoA/language-preference') {
            return { ok: true, status: 200, json: async () => ({ success: true, language: 'auto' }) };
        }
        throw new Error('Unexpected fetch URL: ' + u);
    };

    const { ctx, doc } = loadCardFormContext(fetchImpl);
    const overlay = doc.createElement('div');
    overlay.className = 'catgirl-panel-overlay active';
    const container = doc.createElement('div');
    overlay.appendChild(container);
    doc.body.appendChild(overlay);

    ctx.buildCatgirlDetailForm('NekoA', {
        '档案名': 'NekoA',
        '性格': '温柔',
        voice_id: 'custom123',
        model_type: 'vrm',
    }, false, container);

    const form = container.querySelector('form');
    await form._voicesLoadPromise;

    const voiceSelect = form.querySelector('select[name="voice_id"]');
    assert.equal(voiceSelect._voiceCatalogLoaded, false);
    assert.equal(voiceSelect.value, 'custom123', 'fallback option must preserve saved voice_id on 500');

    voiceSelect.value = '';
    voiceSelect.dispatchEvent({ type: 'change' });

    await ctx.saveCatgirlFromPanel(form, 'NekoA', false);
    assert.equal(
        calls.some(c => c.url === '/api/characters/catgirl/NekoA/unregister_voice' && c.method === 'POST'),
        true,
        'explicit clear with userChanged=true must call /unregister_voice even when catalog returned 500'
    );
});

test('F0441: personality update and clear refresh in place without reverting edited fields', async () => {
    let serverSelection = { mode: 'override', preset_id: 'tsundere_sister', source: 'preset', selected_at: '2026-01-01', profile: {} };
    const fetchImpl = async (url, init = {}) => {
        const u = String(url);
        if (u === '/api/characters/character/NekoA/persona-selection') {
            if ((init.method || 'GET') === 'DELETE') {
                serverSelection = { mode: 'default', preset_id: '', profile: {} };
            }
            return { ok: true, status: 200, json: async () => ({ success: true, selection: serverSelection }) };
        }
        if (u === '/api/characters/voices') {
            return { ok: true, status: 200, json: async () => ({ voices: {} }) };
        }
        if (u === '/api/characters/custom_tts_voices?provider=gptsovits') {
            return { ok: true, status: 200, json: async () => ({ success: true, voices: [] }) };
        }
        if (u === '/api/characters/character/NekoA/language-preference') {
            return { ok: true, status: 200, json: async () => ({ success: true, language: 'auto' }) };
        }
        throw new Error('Unexpected fetch URL: ' + u);
    };

    const { ctx, win, doc } = loadCardFormContext(fetchImpl);
    const overlay = doc.createElement('div');
    overlay.className = 'catgirl-panel-overlay active';
    const container = doc.createElement('div');
    overlay.appendChild(container);
    doc.body.appendChild(overlay);

    ctx.buildCatgirlDetailForm('NekoA', {
        '档案名': 'NekoA',
        '性格': '旧性格',
    }, false, container);

    const formBefore = container.querySelector('form');
    const personalityTextarea = formBefore.querySelector('textarea[name="性格"]');
    assert.equal(personalityTextarea.value, '旧性格');
    personalityTextarea.value = '新性格';

    // Dispatch personality updated event
    win.dispatchEvent(new ctx.CustomEvent('neko:character-personality-updated', {
        detail: { characterName: 'NekoA' }
    }));
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));

    const formAfterUpdate = container.querySelector('form');
    assert.equal(formAfterUpdate, formBefore, 'form element must NOT be rebuilt');
    assert.equal(personalityTextarea.value, '新性格', 'edited field value must survive personality update');
    const clearBtn = formBefore.querySelector('[data-testid="character-personality-clear"]');
    assert.equal(clearBtn.disabled, false, 'clear button must be enabled when override is active');

    // Click personality clear button
    await clearBtn.click();
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));

    assert.equal(container.querySelector('form'), formBefore, 'form element must NOT be rebuilt on clear');
    assert.equal(personalityTextarea.value, '新性格', 'edited field value must survive personality clear');
    assert.equal(clearBtn.disabled, true, 'clear button must become disabled after clearing override');
});

test('F0443: saveCatgirlFromPanel skips /l2d PUT when #preview-motion-select is missing, empty, or disabled', async () => {
    const l2dCalls = [];
    const fetchImpl = async (url, init = {}) => {
        const u = String(url);
        if (u === '/api/characters/catgirl/l2d/NekoA' && init.method === 'PUT') {
            l2dCalls.push({ url: u, body: JSON.parse(init.body) });
            return { ok: true, status: 200, json: async () => ({ success: true }) };
        }
        if (u === '/api/characters/catgirl/NekoA' && (init.method || 'GET') === 'PUT') {
            return { ok: true, status: 200, json: async () => ({ success: true, character_name: 'NekoA' }) };
        }
        if (u === '/api/characters/voices') {
            return { ok: true, status: 200, json: async () => ({ voices: {} }) };
        }
        if (u === '/api/characters/custom_tts_voices?provider=gptsovits') {
            return { ok: true, status: 200, json: async () => ({ success: true, voices: [] }) };
        }
        if (u === '/api/characters/character/NekoA/language-preference') {
            return { ok: true, status: 200, json: async () => ({ success: true, language: 'auto' }) };
        }
        throw new Error('Unexpected fetch URL: ' + u);
    };

    const { ctx, doc } = loadCardFormContext(fetchImpl);
    const overlay = doc.createElement('div');
    overlay.className = 'catgirl-panel-overlay active';
    const container = doc.createElement('div');
    overlay.appendChild(container);
    doc.body.appendChild(overlay);

    ctx.buildCatgirlDetailForm('NekoA', {
        '档案名': 'NekoA',
        model_type: 'live2d',
        live2d: 'mao_pro',
    }, false, container);
    let form = container.querySelector('form');
    await form._voicesLoadPromise;

    // Case 1: #preview-motion-select absent
    await ctx.saveCatgirlFromPanel(form, 'NekoA', false);
    assert.equal(l2dCalls.length, 0, 'must not PUT /l2d when #preview-motion-select does not exist');
    form = container.querySelector('form');
    await form._voicesLoadPromise;

    // Case 2: #preview-motion-select present with 0 options
    const motionSelect = doc.createElement('select');
    motionSelect.id = 'preview-motion-select';
    doc.body.appendChild(motionSelect);
    await ctx.saveCatgirlFromPanel(form, 'NekoA', false);
    assert.equal(l2dCalls.length, 0, 'must not PUT /l2d when #preview-motion-select has 0 options');
    form = container.querySelector('form');
    await form._voicesLoadPromise;

    // Case 3: #preview-motion-select disabled
    const placeholderOpt = doc.createElement('option');
    placeholderOpt.value = '';
    motionSelect.appendChild(placeholderOpt);
    motionSelect.disabled = true;
    await ctx.saveCatgirlFromPanel(form, 'NekoA', false);
    assert.equal(l2dCalls.length, 0, 'must not PUT /l2d when #preview-motion-select is disabled');
    form = container.querySelector('form');
    await form._voicesLoadPromise;

    // Case 4: #preview-motion-select enabled with options -> MUST PUT
    motionSelect.disabled = false;
    const idleOpt = doc.createElement('option');
    idleOpt.value = 'motions/idle.motion3.json';
    motionSelect.appendChild(idleOpt);
    motionSelect.value = 'motions/idle.motion3.json';
    await ctx.saveCatgirlFromPanel(form, 'NekoA', false);
    assert.equal(l2dCalls.length, 1);
    assert.deepEqual(l2dCalls[0].body, { live2d_idle_animation: 'motions/idle.motion3.json' });
});

function createScreenshotComposer(pathname = '/', mobile = false) {
    const { doc } = createMiniDom();
    const sentFrames = [];
    const syncedSnapshots = [];
    const scheduledTimers = [];
    let nextTimerId = 1;

    const fakeSetTimeout = (fn, ms) => {
        const id = nextTimerId++;
        scheduledTimers.push({ id, fn, ms, cleared: false });
        return id;
    };
    const fakeClearTimeout = (id) => {
        const t = scheduledTimers.find(x => x.id === id);
        if (t) t.cleared = true;
    };

    const mountIds = [
        'micButton', 'muteButton', 'screenButton', 'stopButton', 'resetSessionButton',
        'returnSessionButton', 'textSendButton', 'textInputBox', 'screenshotButton',
        'screenshots-list', 'screenshot-thumbnail-container', 'screenshot-count', 'clear-all-screenshots',
    ];
    for (const id of mountIds) {
        const el = doc.createElement(id === 'textInputBox' ? 'textarea' : 'div');
        el.id = id;
        doc.body.appendChild(el);
    }

    const appState = {
        dom: {},
        screenshotCounter: 0,
        isTextSessionActive: true,
        isSwitchingCatgirl: false,
        socket: {
            readyState: 1,
            send(raw) { sentFrames.push(JSON.parse(raw)); },
        },
    };

    const win = {
        document: doc,
        location: { pathname },
        appState,
        appConst: {},
        appUtils: { isMobile: () => mobile },
        t: null,
        setInterval: () => 1,
        clearInterval: () => {},
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent() {},
        showStatusToast() {},
        appendMessage() {},
        resetProactiveChatBackoff() {},
        unlockAchievement: async () => {},
        reactChatWindowHost: {
            setComposerAttachments(list) { syncedSnapshots.push(list.slice()); },
            setOnComposerRemoveAttachment() {},
            setOnComposerImportImage() {},
            setOnComposerScreenshot() {},
            setOnComposerSubmit(submit) { this.submit = submit; },
            setOnAvatarInteraction() {},
        },
        navigator: {},
    };
    win.window = win;

    const ctx = vm.createContext({
        window: win,
        document: doc,
        WebSocket: { OPEN: 1 },
        CustomEvent: class { constructor(type, o = {}) { this.type = type; this.detail = o.detail; } },
        File: class {},
        Image: class {
            set src(v) {
                this._src = v;
                this.naturalWidth = 100;
                this.naturalHeight = 100;
                this.width = 100;
                this.height = 100;
                if (typeof this.onload === 'function') this.onload();
            }
            get src() { return this._src; }
        },
        console,
        setTimeout: fakeSetTimeout,
        clearTimeout: fakeClearTimeout,
    });
    const code = flatDomainScript('static/app/app-buttons.js');
    vm.runInContext(code, ctx);
    win.appButtons.init();
    return { win, doc, sentFrames, syncedSnapshots, scheduledTimers };
}

for (const [pathname, mobile] of [['/', false], ['/chat', false], ['/', true]]) {
    test(`composer flags only standalone image frames (${pathname}, mobile=${mobile})`, async () => {
        const { win, sentFrames } = createScreenshotComposer(pathname, mobile);
        const { appButtons, reactChatWindowHost } = win;
        for (const text of ['   ', 'describe']) {
            sentFrames.length = 0;
            appButtons.addScreenshotToList('data:image/jpeg;base64,AAAA', null, { source: 'screenshot' });
            appButtons.addScreenshotToList('data:image/jpeg;base64,BBBB', null, { source: 'user-image' });
            const requestId = text.trim() ? 'paired' : 'standalone';
            assert.equal(await reactChatWindowHost.submit({ text, requestId, submitMethod: 'enter' }), true);
            const expected = [mobile ? 'camera' : 'screen', 'user_image'];
            if (text.trim()) expected.push('text');
            assert.deepEqual(sentFrames.map(frame => frame.input_type), expected);
            for (const frame of sentFrames) {
                assert.equal(frame.action, 'stream_data');
                assert.equal(frame.request_id, requestId);
                if (text.trim()) assert.equal('input_kind' in frame, false);
                else assert.equal(frame.input_kind, 'image_only');
            }
            assert.equal(appButtons.getPendingComposerAttachments().length, 0);
        }
    });
}

for (const [pathname, withdraw] of [['/', false], ['/', true], ['/chat', false]]) {
    test(`composer snapshots submitted images and keeps later attachments (${pathname}, withdraw=${withdraw})`, async () => {
        const { win, doc, sentFrames, syncedSnapshots } = createScreenshotComposer(pathname);
        const { appButtons, reactChatWindowHost } = win;
        const first = 'data:image/jpeg;base64,AAAA';
        const later = 'data:image/jpeg;base64,BBBB';
        const position = { x: 12, y: 34 };
        const submitted = appButtons.addScreenshotToList(first, position, { source: 'screenshot' });
        const optimistic = [];
        let resume;
        const gate = new Promise(resolve => { resume = resolve; });
        win.appChat = {
            appendReactUserMessage(payload) { optimistic.push(payload); return payload; },
            ensureUserDisplayName: () => gate,
        };
        // Electron skips the name lookup, but its composer can change during image processing.
        const react = pathname === '/chat';
        if (react) win.appButtons.normalizeImageDataUrlForPendingList = async url => { await gate; return url; };
        const sending = react
            ? reactChatWindowHost.submit({ text: 'describe', requestId: 'pair' })
            : appButtons.sendTextPayload('describe', {
                source: 'legacy-text-button', requestId: 'pair', forceReactOptimisticMessage: true,
            });
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(optimistic.length, react ? 0 : 1);
        assert.deepEqual(sentFrames, []);
        if (withdraw) appButtons.removeScreenshotFromList(submitted);
        const added = appButtons.addScreenshotToList(later, null, { source: 'user-image' });
        resume();
        assert.equal(await sending, true);
        assert.deepEqual(Array.from(optimistic[0].imageUrls), [first]);
        const expected = [['text', 'describe', 'pair']];
        if (!withdraw) expected.unshift(['screen', first, 'pair']);
        assert.deepEqual(sentFrames.map(f => [f.input_type, f.data, f.request_id]), expected);
        if (!withdraw) assert.deepEqual(sentFrames[0].avatar_position, position);
        assert.deepEqual(Array.from(syncedSnapshots.at(-1), image => image.id), [added.dataset.attachmentId]);
        assert.equal(doc.getElementById('screenshot-count').textContent, '1');
        assert.equal(doc.getElementById('screenshot-thumbnail-container').classList.contains('show'), true);
    });
}

test('extra images keep their request and only a standalone send is image-only', async () => {
    const { win, sentFrames } = createScreenshotComposer();
    const dataUrl = 'data:image/jpeg;base64,AAAA';
    assert.equal(await win.appButtons.sendTextPayload('', {
        requestId: 'standalone', extraImageDataUrls: [dataUrl],
    }), true);
    assert.deepEqual(sentFrames.map(f => [f.input_type, f.request_id, f.input_kind]), [
        ['avatar_drop_image', 'standalone', 'image_only'],
    ]);

    sentFrames.length = 0;
    assert.equal(await win.appButtons.sendTextPayload('', {
        requestId: 'paired', extraImageDataUrls: [dataUrl], stickerItems: [{ id: 'wave' }],
    }), true);
    assert.deepEqual(sentFrames.map(f => [f.input_type, f.input_kind]), [
        ['avatar_drop_image', undefined], ['text', 'sticker'],
    ]);

    // Avatar drops supply a prompt even when the user dropped only an image.
    sentFrames.length = 0;
    assert.equal(await win.appButtons.sendAvatarDropPayload({
        items: [{ type: 'image', name: 'photo.jpg', dataUrl, size: 3 }],
    }), true);
    assert.deepEqual(sentFrames.map(f => f.input_type), ['avatar_drop_image', 'text']);
    assert.ok(sentFrames[1].data.trim());
    assert.ok(sentFrames[0].request_id);
    assert.equal(sentFrames[0].request_id, sentFrames[1].request_id);
    assert.equal('input_kind' in sentFrames[0], false);
});

test('F0353: removeScreenshotFromList immediately excludes item from count, sync, and send within 300ms window', async () => {
    const { win, doc, sentFrames, syncedSnapshots, scheduledTimers } = createScreenshotComposer();

    const itemA = win.appButtons.addScreenshotToList('data:image/jpeg;base64,AAAA', null, { source: 'screenshot' });
    const itemB = win.appButtons.addScreenshotToList('data:image/jpeg;base64,BBBB', null, { source: 'screenshot' });
    assert.equal(doc.getElementById('screenshot-count').textContent, '2');

    syncedSnapshots.length = 0;
    win.appButtons.removeScreenshotFromList(itemA);

    // Immediately before 300ms animation timer fires:
    assert.equal(itemA.dataset.removing, '1');
    assert.equal(doc.getElementById('screenshot-count').textContent, '1');
    assert.deepEqual(
        Array.from(win.appButtons.getPendingComposerAttachments(), a => a.url),
        ['data:image/jpeg;base64,BBBB']
    );
    assert.equal(syncedSnapshots.length, 1, 'syncPendingComposerAttachments must run immediately');
    assert.deepEqual(Array.from(syncedSnapshots[0], a => a.url), ['data:image/jpeg;base64,BBBB']);

    // Send text + remaining screenshot B within 300ms -> only B and text should be sent (never A)
    await win.appButtons.sendTextPayload('hello', { source: 'react-chat-window' });
    const imageFrames = sentFrames.filter(f => f.action === 'stream_data' && String(f.data || '').startsWith('data:'));
    assert.equal(imageFrames.length, 1);
    assert.equal(imageFrames[0].data, 'data:image/jpeg;base64,BBBB');
    assert.equal(sentFrames.some(f => f.data === 'data:image/jpeg;base64,AAAA'), false);

    // Now test removing the ONLY screenshot and sending empty text within 300ms -> 0 frames sent
    sentFrames.length = 0;
    const itemC = win.appButtons.addScreenshotToList('data:image/jpeg;base64,CCCC', null, { source: 'screenshot' });
    win.appButtons.removeScreenshotFromList(itemC);
    assert.equal(doc.getElementById('screenshot-count').textContent, '0');
    const sentResult = await win.appButtons.sendTextPayload('', { source: 'react-chat-window' });
    assert.notEqual(sentResult, true);
    assert.equal(sentFrames.length, 0, 'removed screenshot must not be sent during 300ms window');

    // Run 300ms cleanup timers -> DOM element removed and container loses .show
    const removeTimers = scheduledTimers.filter(t => t.ms === 300 && !t.cleared);
    assert.ok(removeTimers.length >= 2);
    removeTimers.forEach(t => t.fn());
    assert.equal(doc.getElementById('screenshots-list').children.length, 0);
    assert.equal(doc.getElementById('screenshot-thumbnail-container').classList.contains('show'), false);
});

test('F0355: handleCatgirlSwitch restores reactChatWindowHost, title, and turn globals on rollback', async () => {
    const { doc } = createMiniDom();
    doc.title = 'CatA Terminal - Project N.E.K.O.';

    let reactMessages = [
        { id: 'm1', sender: 'user', text: 'hi CatA' },
        { id: 'm2', sender: 'assistant', text: 'meow from CatA' },
    ];
    let watchdogCallback = null;
    let shouldFailAudioClear = false;
    let shouldFailModelLoad = false;
    let hangForever = false;
    let hangInModelLoad = false;
    let onHangModelLoadEntered = null;

    const appState = {
        isSwitchingCatgirl: false,
        _currentSwitchAttemptId: null,
        _switchAttemptCounter: 0,
        socket: { readyState: 1, close() {} },
        heartbeatInterval: null,
        incomingAudioEpoch: 0,
        incomingAudioBlobQueue: [],
        pendingAudioChunkMetaQueue: [],
        isRecording: false,
        isTextSessionActive: false,
    };

    const win = {
        document: doc,
        location: { pathname: '/' },
        localStorage: { getItem: () => null, setItem() {} },
        appState,
        lanlan_config: { lanlan_name: 'CatA', model_type: 'live2d', live3d_sub_type: '' },
        invalidatePendingMusicSearch() {},
        showStatusToast() {},
        clearAudioQueue: async () => {
            if (shouldFailAudioClear) throw new Error('audio clear failed');
            if (hangForever) return new Promise(() => {});
        },
        connectWebSocket() { appState.socket = { readyState: 1, close() {} }; },
        syncVoiceChatComposerHidden() {},
        resetAgentUiForCharacterSwitch: async () => {},
        unlockAchievement: async () => {},
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent() {},
        live2dManager: {
            clearEmotion: () => {},
            setModelVisible: () => {},
            initPIXI: async () => {},
            loadUserPreferences: async () => [],
            getCurrentModel: () => null,
            loadModel: async () => {
                if (shouldFailModelLoad) throw new Error('model file missing');
                if (hangInModelLoad) {
                    if (onHangModelLoadEntered) onHangModelLoadEntered();
                    return new Promise(() => {});
                }
                return {};
            },
            pixi_app: { renderer: {}, ticker: { started: true, stop() {}, start() {}, update() {} } },
        },
        innerWidth: 1280,
        reactChatWindowHost: {
            getState: () => ({ messages: reactMessages.slice() }),
            clearMessages: () => { reactMessages = []; },
            setMessages: (msgs) => { reactMessages = msgs.slice(); },
        },
    };
    win.window = win;

    const fakeFetch = async (url) => {
        if (String(url) === '/api/characters') {
            return {
                ok: true,
                json: async () => ({
                    '猫娘': {
                        CatA: { model_type: 'live2d', live2d: 'CatA' },
                        CatB: { model_type: 'live2d', live2d: 'CatB' },
                    },
                }),
            };
        }
        if (String(url).startsWith('/api/characters/current_live2d_model')) {
            return {
                ok: true,
                json: async () => ({
                    success: true,
                    model_type: 'live2d',
                    model_info: { path: '/static/live2d/CatB/CatB.model3.json', name: 'CatB' },
                }),
            };
        }
        return { ok: true, json: async () => ({ success: true }) };
    };

    if (typeof doc.addEventListener !== 'function') {
        doc.addEventListener = () => {};
    }
    doc.readyState = 'loading';
    const ctx = vm.createContext({
        window: win,
        document: doc,
        location: { pathname: '/' },
        localStorage: win.localStorage,
        fetch: fakeFetch,
        WebSocket: { OPEN: 1, CLOSED: 3, CLOSING: 2 },
        Event,
        CustomEvent: class { constructor(type, o = {}) { this.type = type; this.detail = o.detail; } },
        console,
        setTimeout(fn, ms) {
            if (ms === 45000) {
                watchdogCallback = fn;
                return 999;
            }
            return setTimeout(fn, ms);
        },
        clearTimeout,
        clearInterval,
        encodeURIComponent,
    });
    vm.runInContext(flatDomainScript('static/app/app-chat-text-utils.js'), ctx);
    vm.runInContext(flatDomainScript('static/app/app-chat-adapter.js'), ctx);
    win.currentAssistantMessage = { id: 'g1' };
    win._assistantTurnFullText = 'partial reply';
    win._assistantTurnEndSealed = true;
    win.currentTurnAssistantBubbles = ['b1'];
    win.currentTurnAssistantAttachments = ['att1'];
    const code = flatDomainScript('static/app/app-character.js');
    vm.runInContext(code, ctx);

    // Case 1: failure in clearAudioQueue before connectWebSocket -> rolls back to CatA
    shouldFailAudioClear = true;
    await win.handleCatgirlSwitch('CatB', 'CatA');
    assert.equal(win.lanlan_config.lanlan_name, 'CatA');
    assert.equal(doc.title, 'CatA Terminal - Project N.E.K.O.');
    assert.deepEqual(reactMessages.map(m => m.id), ['m1', 'm2']);
    assert.equal(win._assistantTurnFullText, 'partial reply');
    assert.deepEqual(win.currentTurnAssistantBubbles, ['b1']);

    // Case 2: 45s watchdog timeout BEFORE connectWebSocket -> rolls back to CatA
    shouldFailAudioClear = false;
    hangForever = true;
    void win.handleCatgirlSwitch('CatB', 'CatA');
    await new Promise(r => setTimeout(r, 10));
    assert.equal(typeof watchdogCallback, 'function');
    assert.equal(reactMessages.length, 0, 'cleared during hang before watchdog');
    watchdogCallback();
    assert.equal(appState.isSwitchingCatgirl, false, 'watchdog must clear isSwitchingCatgirl itself');
    assert.equal(win.lanlan_config.lanlan_name, 'CatA');
    assert.deepEqual(reactMessages.map(m => m.id), ['m1', 'm2']);

    // Case 3: failure in loadModel AFTER connectWebSocket -> rolls forward to CatB and marks recovery
    hangForever = false;
    shouldFailModelLoad = true;
    const postWsResult = await win.handleCatgirlSwitch('CatB', 'CatA');
    assert.equal(postWsResult, false, 'incomplete model load must still return false');
    assert.equal(win.lanlan_config.lanlan_name, 'CatB', 'must stay on CatB to match switched WebSocket');
    assert.equal(doc.title, 'CatB Terminal - Project N.E.K.O.');
    assert.equal(reactMessages.length, 0, 'must not restore CatA bubbles onto CatB session');
    assert.equal(win.appCharacter.needsCurrentCharacterRecovery('CatB'), true);
    assert.equal(win.appCharacter.needsModelRecovery('CatB'), true);

    // Case 3b: 45s watchdog timeout AFTER connectWebSocket (hung loadModel) -> rolls forward to CatB
    // Start cleanly from CatA with NO prior CatB recovery flag so this distinguishes roll-forward from rollback.
    shouldFailModelLoad = false;
    const resetToCatA = await win.handleCatgirlSwitch('CatA', 'CatB');
    assert.equal(resetToCatA, true);
    assert.equal(win.lanlan_config.lanlan_name, 'CatA');
    assert.equal(win.appCharacter.needsModelRecovery('CatB'), false);

    hangInModelLoad = true;
    watchdogCallback = null;
    const loadEntered = new Promise(resolve => { onHangModelLoadEntered = resolve; });
    const hungSwitchPromise = win.handleCatgirlSwitch('CatB', 'CatA');
    await loadEntered;
    assert.equal(typeof watchdogCallback, 'function');
    assert.equal(win.lanlan_config.lanlan_name, 'CatB', 'CatB socket and name active while loadModel hangs');
    watchdogCallback();
    assert.equal(await hungSwitchPromise, false, 'watchdog roll-forward must settle returned promise to false');
    assert.equal(appState.isSwitchingCatgirl, false, 'watchdog must clear isSwitchingCatgirl itself');
    assert.equal(win.lanlan_config.lanlan_name, 'CatB');
    assert.equal(win.appCharacter.needsModelRecovery('CatB'), true, 'watchdog must freshly set recovery flag on CatB');

    // Case 4: retry same target CatB recovers model and clears recovery flag
    hangInModelLoad = false;
    onHangModelLoadEntered = null;
    const retryResult = await win.handleCatgirlSwitch('CatB', 'CatB');
    assert.equal(retryResult, true);
    assert.equal(win.lanlan_config.lanlan_name, 'CatB');
    assert.equal(win.appCharacter.needsModelRecovery('CatB'), false);
    assert.equal(reactMessages.length, 0);
});

test('PR3976 #7 & #8: optimistic React message reconciles removed screenshots on send and deletes message when nothing was sent', async () => {
    const { doc } = createMiniDom();
    const mountIds = [
        'micButton', 'muteButton', 'screenButton', 'stopButton', 'resetSessionButton',
        'returnSessionButton', 'textSendButton', 'textInputBox', 'screenshotButton',
        'screenshots-list', 'screenshot-thumbnail-container', 'screenshot-count', 'clear-all-screenshots',
    ];
    for (const id of mountIds) {
        const el = doc.createElement(id === 'textInputBox' ? 'textarea' : 'div');
        el.id = id;
        doc.body.appendChild(el);
    }

    let resolveSessionStart;
    const sentFrames = [];
    let reactMsgs = [];
    const updateCalls = [];
    const removeCalls = [];

    const appState = {
        dom: {},
        screenshotCounter: 0,
        isTextSessionActive: false,
        isSwitchingCatgirl: false,
        socket: {
            readyState: 1,
            send(raw) { sentFrames.push(JSON.parse(raw)); },
        },
    };

    const win = {
        document: doc,
        location: { pathname: '/' },
        appState,
        appConst: {},
        appUtils: { isMobile: () => false },
        t: null,
        setInterval: () => 1,
        clearInterval: () => {},
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent() {},
        showStatusToast() {},
        appendMessage() {},
        resetProactiveChatBackoff() {},
        hasAnyChatModeEnabled: () => true,
        hideVoicePreparingToast() {},
        showCurrentModel: async () => {},
        unlockAchievement: async () => {},
        ensureWebSocketOpen: async () => {},
        claimSessionStart: (_type, resolve, _reject) => {
            resolveSessionStart = resolve;
            return { id: 1 };
        },
        sessionStartRequestId: () => 'req-start-1',
        sessionStartIsCurrent: () => true,
        releaseSessionStart() {},
        appChat: {
            ensureUserDisplayName: async () => {},
            appendReactUserMessage(payload) {
                const msg = { id: payload.id, status: payload.status, text: payload.text, imageUrls: payload.imageUrls };
                reactMsgs.push(msg);
                return msg;
            },
        },
        reactChatWindowHost: {
            setComposerAttachments() {},
            setOnComposerRemoveAttachment() {},
            setOnComposerImportImage() {},
            setOnComposerScreenshot() {},
            setOnComposerSubmit() {},
            updateMessage(id, patch) {
                updateCalls.push({ id, patch });
            },
            removeMessage(id) {
                removeCalls.push(id);
                reactMsgs = reactMsgs.filter(m => m.id !== id);
                return true;
            },
        },
        navigator: {},
    };
    win.window = win;

    const ctx = vm.createContext({
        window: win,
        document: doc,
        WebSocket: { OPEN: 1 },
        CustomEvent: class { constructor(type, o = {}) { this.type = type; this.detail = o.detail; } },
        File: class {},
        Image: class {
            set src(v) {
                this._src = v;
                this.naturalWidth = 100;
                this.naturalHeight = 100;
                this.width = 100;
                this.height = 100;
                if (typeof this.onload === 'function') this.onload();
            }
            get src() { return this._src; }
        },
        console,
        setTimeout: (fn, ms) => {
            const h = setTimeout(fn, ms);
            if (h && typeof h.unref === 'function') h.unref();
            return h;
        },
        clearTimeout,
    });
    vm.runInContext(flatDomainScript('static/app/app-buttons.js'), ctx);
    win.appButtons.init();

    // Case A (#7): text + screenshot -> screenshot removed during start_session -> blocks updated to text-only
    const item1 = win.appButtons.addScreenshotToList('data:image/jpeg;base64,REMOVED', null, { source: 'screenshot' });
    const sendPromise1 = win.appButtons.sendTextPayload('hello after remove', { source: 'react-chat-window' });
    await new Promise(r => setImmediate(r));
    assert.equal(typeof resolveSessionStart, 'function');
    assert.equal(reactMsgs.length, 1);
    const optimisticId1 = reactMsgs[0].id;

    win.appButtons.removeScreenshotFromList(item1);
    resolveSessionStart();
    const ok1 = await sendPromise1;
    assert.equal(ok1, true);
    const sentUpdate = updateCalls.find(c => c.id === optimisticId1 && c.patch.status === 'sent');
    assert.ok(sentUpdate, 'must update optimistic message to sent');
    assert.deepEqual(
        JSON.parse(JSON.stringify(sentUpdate.patch.blocks)),
        [{ type: 'text', text: 'hello after remove' }],
        'must strip removed screenshot block from optimistic message'
    );

    // Case B (#8): screenshot-only -> screenshot removed during start_session -> optimistic message removed & returns false
    appState.isTextSessionActive = false;
    updateCalls.length = 0;
    removeCalls.length = 0;
    sentFrames.length = 0;
    reactMsgs = [];

    const item2 = win.appButtons.addScreenshotToList('data:image/jpeg;base64,ONLY', null, { source: 'screenshot' });
    const sendPromise2 = win.appButtons.sendTextPayload('', { source: 'react-chat-window' });
    await new Promise(r => setImmediate(r));
    assert.equal(reactMsgs.length, 1);
    const optimisticId2 = reactMsgs[0].id;

    win.appButtons.removeScreenshotFromList(item2);
    resolveSessionStart();
    const ok2 = await sendPromise2;
    assert.equal(ok2, false, 'empty send after screenshot removal must return false');
    assert.deepEqual(removeCalls, [optimisticId2], 'must remove optimistic bubble when nothing was sent');
    assert.equal(reactMsgs.length, 0);
    assert.equal(updateCalls.some(c => c.patch && c.patch.status === 'sent'), false, 'must NOT mark empty unsent message as sent');
});

test('PR3976 #9a & #9b: rollback restores choicePrompt, mini-game session dedupe, post-clear messages, and avoids stale turn clobber', async () => {
    const { doc } = createMiniDom();
    doc.readyState = 'loading';
    const docEl = doc.createElement('html');
    doc.documentElement = docEl;

    doc.title = 'CatA Terminal - Project N.E.K.O.';

    const scheduledTimeouts = [];
    let tid = 1;
    const winListeners = new Map();
    const oldSocket = { readyState: 1, close() {} };
    let newSocket = null;
    const appState = {
        isSwitchingCatgirl: false,
        _currentSwitchAttemptId: null,
        _switchAttemptCounter: 0,
        socket: oldSocket,
        heartbeatInterval: null,
        incomingAudioEpoch: 0,
        incomingAudioBlobQueue: [],
        pendingAudioChunkMetaQueue: [],
        isRecording: false,
        isTextSessionActive: false,
    };

    const win = {
        document: doc,
        location: { pathname: '/' },
        localStorage: { getItem: () => null, setItem() {} },
        navigator: { userAgent: 'node-test' },
        appState,
        lanlan_config: { lanlan_name: 'CatA', model_type: 'live2d', live3d_sub_type: '' },
        invalidatePendingMusicSearch() {},
        showStatusToast() {},
        clearAudioQueue: async () => {
            // Simulate post-clear activity arriving BEFORE connectWebSocket replaces the socket,
            // then aborting pre-connection so rollback restores CatA's state without split-brain.
            win.reactChatWindowHost.appendMessage({
                id: 'post-clear-m1',
                role: 'assistant',
                blocks: [{ type: 'text', text: 'post-clear greeting' }],
            });
            win._assistantTurnFullText = 'post-clear live turn';
            throw new Error('audio clear failed before socket switch');
        },
        connectWebSocket() {
            newSocket = { readyState: 1, close() {} };
            appState.socket = newSocket;
        },
        syncVoiceChatComposerHidden() {},
        resetAgentUiForCharacterSwitch: async () => {},
        unlockAchievement: async () => {},
        addEventListener(type, fn) {
            if (!winListeners.has(type)) winListeners.set(type, new Set());
            winListeners.get(type).add(fn);
        },
        removeEventListener(type, fn) { winListeners.get(type)?.delete(fn); },
        dispatchEvent() { return true; },
        live2dManager: {
            clearEmotion() {},
            setModelVisible() {},
            initPIXI: async () => {},
            loadUserPreferences: async () => [],
            getCurrentModel: () => null,
            loadModel: async () => { throw new Error('model missing'); },
            pixi_app: { renderer: {}, ticker: { started: true, stop() {}, start() {}, update() {} } },
        },
        innerWidth: 1280,
        innerHeight: 800,
        setTimeout(fn, ms) {
            if (ms === 45000 || (ms >= 4000 && ms <= 5000)) {
                const id = tid++;
                scheduledTimeouts.push({ id, fn, ms, cleared: false });
                return id;
            }
            const h = setTimeout(fn, ms);
            if (h && typeof h.unref === 'function') h.unref();
            return h;
        },
        clearTimeout(id) {
            const t = scheduledTimeouts.find(x => x.id === id);
            if (t) {
                t.cleared = true;
                return;
            }
            clearTimeout(id);
        },
    };
    win.window = win;

    const fakeFetch = async (url) => {
        if (String(url) === '/api/characters') {
            return {
                ok: true,
                json: async () => ({
                    '猫娘': {
                        CatA: { model_type: 'live2d', live2d: 'CatA' },
                        CatB: { model_type: 'live2d', live2d: 'CatB' },
                    },
                }),
            };
        }
        if (String(url).startsWith('/api/characters/current_live2d_model')) {
            return {
                ok: true,
                json: async () => ({
                    success: true,
                    model_type: 'live2d',
                    model_info: { path: '/static/live2d/CatB/CatB.model3.json', name: 'CatB' },
                }),
            };
        }
        return { ok: true, json: async () => ({ success: true }) };
    };

    const ctx = vm.createContext({
        window: win,
        document: doc,
        location: win.location,
        localStorage: win.localStorage,
        navigator: win.navigator,
        fetch: fakeFetch,
        WebSocket: { OPEN: 1, CLOSED: 3, CLOSING: 2 },
        Event,
        CustomEvent: class { constructor(type, o = {}) { this.type = type; this.detail = o.detail; } },
        Element: class {},
        console,
        setTimeout: win.setTimeout,
        clearTimeout: win.clearTimeout,
        clearInterval,
        requestAnimationFrame: () => 1,
        cancelAnimationFrame: () => {},
        encodeURIComponent,
    });

    if (typeof doc.addEventListener !== 'function') {
        doc.addEventListener = () => {};
    }
    // Load real app-react-chat-window parts first, then keep a handle to internal state via helper
    const { chatHostContext, runMigratedPartInContext } = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));
    runMigratedPartInContext('static/app/app-react-chat-window/bootstrap-state-and-geometry.js', ctx).initBootstrapStateAndGeometry();
    runMigratedPartInContext('static/app/app-react-chat-window/geometry-and-messages.js', ctx).initGeometryAndMessages();
    runMigratedPartInContext('static/app/app-react-chat-window/message-bundle-actions-and-prompts.js', ctx).initMessageBundleActionsAndPrompts();
    vm.runInContext(flatDomainScript('static/app/app-chat-text-utils.js'), ctx);
    vm.runInContext(flatDomainScript('static/app/app-chat-adapter.js'), ctx);
    win.currentAssistantMessage = { id: 'old-g1' };
    win._assistantTurnFullText = 'old partial';
    win._assistantTurnEndSealed = true;
    win.currentTurnAssistantBubbles = ['old-b1'];
    win.currentTurnAssistantAttachments = ['old-att1'];
    const reactParts = chatHostContext(ctx);
    const realState = reactParts.state;
    reactParts.renderWindow = () => {};
    runMigratedPartInContext('frontend/app-shell/src/chat-host/resize-drag-and-api.ts', ctx).initResizeDragAndApi();
    vm.runInContext(flatDomainScript('static/app/app-character.js'), ctx);

    // Seed pre-switch React messages, delayed choicePrompt, and launched mini-game session dedupe
    win.reactChatWindowHost.setMessages([
        { id: 'pre-m1', role: 'user', blocks: [{ type: 'text', text: 'hi' }] },
        { id: 'pre-m2', role: 'assistant', blocks: [{ type: 'text', text: 'hello' }] },
    ]);
    win.reactChatWindowHost.setNewUserIcebreakerPrompt({
        sessionId: 'ice-1',
        revealDelayMs: 5000,
        options: [{ choice: 'A', label: 'Opt A' }],
    });
    realState._launchedMiniGameSessionIds['mg-sess-99'] = true;

    await win.handleCatgirlSwitch('CatB', 'CatA');

    // Rollback occurred before connectWebSocket (clearAudioQueue threw)
    assert.equal(win.lanlan_config.lanlan_name, 'CatA');
    const finalMsgs = win.reactChatWindowHost.getState().messages;
    assert.deepEqual(
        finalMsgs.map(m => m.id),
        ['pre-m1', 'pre-m2', 'post-clear-m1'],
        '#9b: post-clear React messages must be preserved in order after pre-switch messages'
    );
    assert.ok(realState.choicePrompt && realState.choicePrompt.sessionId === 'ice-1', '#9a: choicePrompt must be restored');
    assert.equal(realState._launchedMiniGameSessionIds['mg-sess-99'], true, '#9a: _launchedMiniGameSessionIds must be restored');
    assert.equal(reactParts.getRevealedChoicePrompt(), null, '#9a: delayed choicePrompt stays hidden until reveal timer fires');
    const activeRevealTimers = scheduledTimeouts.filter(t => !t.cleared && t.ms >= 4000 && t.ms <= 5000);
    assert.ok(activeRevealTimers.length >= 1, '#9a: reveal timer must be re-armed on rollback');
    activeRevealTimers[activeRevealTimers.length - 1].fn();
    assert.ok(reactParts.getRevealedChoicePrompt(), '#9a: firing re-armed timer reveals restored choicePrompt');
    assert.equal(win._assistantTurnFullText, 'post-clear live turn', '#9b: active post-clear turn text must NOT be clobbered by old partial');
    assert.equal(appState.socket, oldSocket, '#9b: pre-connection rollback restores oldSocket');
});

test('PR3976 #10: stale personality GET vs click-clear DELETE sequence guard keeps latest state', async () => {
    let resolveSlowGet;
    const fetchImpl = async (url, init = {}) => {
        const u = String(url);
        if (u === '/api/characters/character/NekoA/persona-selection') {
            if ((init.method || 'GET') === 'DELETE') {
                return { ok: true, status: 200, json: async () => ({ success: true, selection: { mode: 'default', preset_id: '', profile: {} } }) };
            }
            return await new Promise(resolve => {
                resolveSlowGet = resolve;
            });
        }
        if (u === '/api/characters/voices') {
            return { ok: true, status: 200, json: async () => ({ voices: {} }) };
        }
        if (u === '/api/characters/custom_tts_voices?provider=gptsovits') {
            return { ok: true, status: 200, json: async () => ({ success: true, voices: [] }) };
        }
        if (u === '/api/characters/character/NekoA/language-preference') {
            return { ok: true, status: 200, json: async () => ({ success: true, language: 'auto' }) };
        }
        throw new Error('Unexpected fetch URL: ' + u);
    };

    const { ctx, win, doc } = loadCardFormContext(fetchImpl);
    const overlay = doc.createElement('div');
    overlay.className = 'catgirl-panel-overlay active';
    const container = doc.createElement('div');
    overlay.appendChild(container);
    doc.body.appendChild(overlay);

    ctx.buildCatgirlDetailForm('NekoA', {
        '档案名': 'NekoA',
        _reserved: { persona_override: { preset_id: 'initial_preset' } },
    }, false, container);
    const form = container.querySelector('form');
    await form._voicesLoadPromise;
    const clearBtn = form.querySelector('[data-testid="character-personality-clear"]');
    assert.equal(clearBtn.disabled, false);

    // Start slow GET via personality-updated event
    win.dispatchEvent(new ctx.CustomEvent('neko:character-personality-updated', {
        detail: { characterName: 'NekoA' },
    }));
    await new Promise(r => setImmediate(r));
    assert.equal(typeof resolveSlowGet, 'function');

    // User clicks clear before slow GET resolves
    await clearBtn.click();
    await new Promise(r => setImmediate(r));
    assert.equal(clearBtn.disabled, true, 'clear must disable button immediately');

    // Now stale GET resolves with override -> MUST be dropped
    resolveSlowGet({
        ok: true,
        status: 200,
        json: async () => ({ success: true, selection: { mode: 'override', preset_id: 'stale_preset', profile: {} } }),
    });
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    assert.equal(clearBtn.disabled, true, 'stale GET resolving after DELETE must NOT re-enable override');
});

test('PR3976 #11 & #12: overlapping _loadPanelVoices discards stale load and localechange during flight preserves initial voice_id', async () => {
    let resolveFirstVoices;
    let resolveSecondGsv;
    let voicesCallCount = 0;
    const calls = [];

    const fetchImpl = async (url, init = {}) => {
        const u = String(url);
        calls.push({ url: u, method: init.method || 'GET', body: init.body });
        if (u === '/api/characters/voices') {
            voicesCallCount += 1;
            if (voicesCallCount === 1) {
                return await new Promise(resolve => { resolveFirstVoices = resolve; });
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    voices: { custom123: { prefix: 'NewVoice', provider: 'minimax', source: 'clone' } },
                    free_voices: {},
                    native_voices: {},
                }),
            };
        }
        if (u === '/api/characters/custom_tts_voices?provider=gptsovits') {
            return await new Promise(resolve => { resolveSecondGsv = resolve; });
        }
        if (u === '/api/characters/catgirl/NekoA' && (init.method || 'GET') === 'PUT') {
            return { ok: true, status: 200, json: async () => ({ success: true, character_name: 'NekoA' }) };
        }
        if (u === '/api/characters/character/NekoA/language-preference') {
            return { ok: true, status: 200, json: async () => ({ success: true, language: 'auto' }) };
        }
        throw new Error('Unexpected fetch URL: ' + u);
    };

    const { ctx, win, doc } = loadCardFormContext(fetchImpl);
    const overlay = doc.createElement('div');
    overlay.className = 'catgirl-panel-overlay active';
    const container = doc.createElement('div');
    overlay.appendChild(container);
    doc.body.appendChild(overlay);

    ctx.buildCatgirlDetailForm('NekoA', {
        '档案名': 'NekoA',
        '性格': '温柔',
        voice_id: 'custom123',
        model_type: 'vrm',
    }, false, container);
    const form = container.querySelector('form');
    const voiceSelect = form.querySelector('select[name="voice_id"]');

    // While first /api/characters/voices is still pending, voiceSelect.value is '' and user changes locale
    assert.equal(voiceSelect.value, '');
    win.i18n.language = 'en';
    win.dispatchEvent(new ctx.Event('localechange'));
    await new Promise(r => setImmediate(r));
    assert.equal(typeof resolveFirstVoices, 'function');
    assert.equal(typeof resolveSecondGsv, 'function');

    // Second (newer) GSV resolves first -> catalog complete with custom123 preserved
    resolveSecondGsv({
        ok: true,
        status: 200,
        json: async () => ({ success: true, voices: [{ voice_id: 'gsv:extra', name: 'Extra' }] }),
    });
    await form._voicesLoadPromise;
    assert.equal(voiceSelect.value, 'custom123', '#12: localechange during load must preserve initialVoiceId');
    const optgroupCountAfterNew = voiceSelect.children.filter(c => c.tagName === 'OPTGROUP').length;

    // Now the stale first /voices response resolves (simulating HTTP 200 old catalog) -> MUST be ignored
    resolveFirstVoices({
        ok: true,
        status: 200,
        json: async () => ({
            voices: { stale_voice_999: { prefix: 'StaleVoice', provider: 'cosyvoice' } },
            free_voices: {},
            native_voices: {},
        }),
    });
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));

    assert.equal(voiceSelect._voiceCatalogLoaded, true, '#11: stale load must not reset _voiceCatalogLoaded');
    assert.equal(
        voiceSelect.children.filter(c => c.tagName === 'OPTGROUP').length,
        optgroupCountAfterNew,
        '#11: stale load must not append duplicate optgroups or fallback options'
    );
    assert.equal(
        voiceSelect.options.some(o => o.value === 'stale_voice_999'),
        false,
        '#11: stale load options must not leak into voiceSelect'
    );
    assert.equal(voiceSelect.value, 'custom123');

    // Saving without explicit change must NOT call /unregister_voice
    await ctx.saveCatgirlFromPanel(form, 'NekoA', false);
    assert.equal(calls.some(c => c.url.includes('/unregister_voice')), false, '#12: save must not unregister untouched voice');
});

test('PR3976 #13: unresolved saved Live2D idle animation skips /l2d PUT until user explicitly clears it', async () => {
    const l2dCalls = [];
    let savedIdleOnServer = 'motions/missing.motion3.json';
    const fetchImpl = async (url, init = {}) => {
        const u = String(url);
        if (u === '/api/characters/catgirl/l2d/NekoA' && init.method === 'PUT') {
            const payload = JSON.parse(init.body);
            l2dCalls.push(payload);
            savedIdleOnServer = payload.live2d_idle_animation;
            return { ok: true, status: 200, json: async () => ({ success: true }) };
        }
        if (u === '/api/characters/catgirl/NekoA' && (init.method || 'GET') === 'PUT') {
            return { ok: true, status: 200, json: async () => ({ success: true, character_name: 'NekoA' }) };
        }
        if (u === '/api/characters/voices') {
            return { ok: true, status: 200, json: async () => ({ voices: {} }) };
        }
        if (u === '/api/characters/custom_tts_voices?provider=gptsovits') {
            return { ok: true, status: 200, json: async () => ({ success: true, voices: [] }) };
        }
        if (u === '/api/characters/character/NekoA/language-preference') {
            return { ok: true, status: 200, json: async () => ({ success: true, language: 'auto' }) };
        }
        throw new Error('Unexpected fetch URL: ' + u);
    };

    const { ctx, win, doc } = loadCardFormContext(fetchImpl);
    ctx.loadCharacterData = async () => ({
        '猫娘': {
            NekoA: {
                '档案名': 'NekoA',
                model_type: 'live2d',
                live2d: 'mao_pro',
                live2d_idle_animation: savedIdleOnServer,
            },
        },
    });

    // Mount preview DOM elements and run real model-previews.js helpers
    const placeholder = doc.createElement('div');
    placeholder.className = 'preview-placeholder';
    const controlsDiv = doc.createElement('div');
    controlsDiv.id = 'live2d-preview-controls';
    const motionSelect = doc.createElement('select');
    motionSelect.id = 'preview-motion-select';
    const exprSelect = doc.createElement('select');
    exprSelect.id = 'preview-expression-select';
    const playMotionBtn = doc.createElement('button');
    playMotionBtn.id = 'preview-play-motion-btn';
    const playExprBtn = doc.createElement('button');
    playExprBtn.id = 'preview-play-expression-btn';
    doc.body.append(placeholder, controlsDiv, motionSelect, exprSelect, playMotionBtn, playExprBtn);

    const previewCode = fs.readFileSync(
        path.join(ROOT, 'static/js/character_card_manager/model-previews.js'),
        'utf8'
    );
    const fnStart = previewCode.indexOf('// 模型加载后更新预览控件');
    const fnEnd = previewCode.indexOf('// 更新角色卡信息预览', fnStart);
    const hideStart = previewCode.indexOf('// 隐藏预览控件');
    const hideEnd = previewCode.indexOf('// 注意事项标签功能', hideStart);
    const previewSnippet = previewCode.slice(fnStart, fnEnd) + '\n' + previewCode.slice(hideStart, hideEnd);

    const previewCtx = vm.createContext({
        window: Object.assign(win, {
            _currentCardRawData: {
                '档案名': 'NekoA',
                model_type: 'live2d',
                live2d: 'mao_pro',
                live2d_idle_animation: 'motions/missing.motion3.json',
            },
            _previewMotionFiles: [],
            t: (_k, fb) => fb,
        }),
        document: doc,
        live2dPreviewManager: { _userIdleAnimations: [], currentModel: null },
        currentPreviewModel: null,
        requestAnimationFrame: () => 1,
        console,
    });
    vm.runInContext(previewSnippet, previewCtx);

    await previewCtx.updatePreviewControlsAfterModelLoad({
        motion_files: ['motions/idle.motion3.json'],
        expression_files: [],
    });

    assert.equal(motionSelect.value, 'motions/missing.motion3.json', 'unresolved saved motion placeholder must be selected');
    const selectedOpt = motionSelect.options[motionSelect.selectedIndex];
    assert.equal(selectedOpt.dataset.unresolvedSavedIdle, 'true');
    assert.equal(motionSelect.dataset.savedIdleMotionUnresolved, 'true');
    assert.equal(motionSelect.dataset.userChanged, 'false');

    const overlay = doc.createElement('div');
    overlay.className = 'catgirl-panel-overlay active';
    const container = doc.createElement('div');
    overlay.appendChild(container);
    doc.body.appendChild(overlay);

    ctx.buildCatgirlDetailForm('NekoA', {
        '档案名': 'NekoA',
        '性格': '温柔',
        model_type: 'live2d',
        live2d: 'mao_pro',
        live2d_idle_animation: 'motions/missing.motion3.json',
    }, false, container);
    let form = container.querySelector('form');
    await form._voicesLoadPromise;

    // Unresolved saved idle placeholder -> must NOT wipe via PUT /l2d and rebuild retains _previousLive2dIdleAnimation
    await ctx.saveCatgirlFromPanel(form, 'NekoA', false);
    assert.equal(l2dCalls.length, 0, 'unresolved saved idle motion must skip PUT /l2d clear');
    form = container.querySelector('form');
    await form._voicesLoadPromise;
    assert.equal(form._previousLive2dIdleAnimation, 'motions/missing.motion3.json', 'rebuilt form must keep unresolved saved idle value');

    // Now user explicitly selects '' (No Idle Motion) -> genuine value change fires change and MUST send PUT /l2d with ''
    motionSelect.value = '';
    motionSelect.dispatchEvent({ type: 'change' });
    assert.equal(motionSelect.dataset.userChanged, 'true');
    assert.equal(motionSelect.dataset.savedIdleMotionUnresolved, 'false');
    await ctx.saveCatgirlFromPanel(form, 'NekoA', false);
    assert.equal(l2dCalls.length, 1, 'explicit user clear must send PUT /l2d');
    assert.deepEqual(l2dCalls[0], { live2d_idle_animation: '' });
});

test('PR3976 U5: in-flight DELETE completes side effects and reconciles if personality-updated arrived mid-flight', async () => {
    let resolveDelete;
    let resolveMidFlightGet;
    let getCallCount = 0;
    let afterSaveCount = 0;
    const fetchImpl = async (url, init = {}) => {
        const u = String(url);
        if (u === '/api/characters/character/NekoA/persona-selection') {
            if ((init.method || 'GET') === 'DELETE') {
                return await new Promise(resolve => { resolveDelete = resolve; });
            }
            getCallCount += 1;
            if (getCallCount === 1) {
                return await new Promise(resolve => { resolveMidFlightGet = resolve; });
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({ success: true, selection: { mode: 'default', preset_id: '', profile: {} } }),
            };
        }
        if (u === '/api/characters/voices') {
            return { ok: true, status: 200, json: async () => ({ voices: {} }) };
        }
        if (u === '/api/characters/custom_tts_voices?provider=gptsovits') {
            return { ok: true, status: 200, json: async () => ({ success: true, voices: [] }) };
        }
        if (u === '/api/characters/character/NekoA/language-preference') {
            return { ok: true, status: 200, json: async () => ({ success: true, language: 'auto' }) };
        }
        throw new Error('Unexpected fetch URL: ' + u);
    };

    const { ctx, win, doc, messages } = loadCardFormContext(fetchImpl);
    win.nekoCharacterProfileSync.afterSave = async () => { afterSaveCount += 1; };

    const overlay = doc.createElement('div');
    overlay.className = 'catgirl-panel-overlay active';
    const container = doc.createElement('div');
    overlay.appendChild(container);
    doc.body.appendChild(overlay);

    ctx.buildCatgirlDetailForm('NekoA', {
        '档案名': 'NekoA',
        _reserved: { persona_override: { preset_id: 'initial_preset' } },
    }, false, container);
    const form = container.querySelector('form');
    await form._voicesLoadPromise;
    const clearBtn = form.querySelector('[data-testid="character-personality-clear"]');

    // Click clear (DELETE is suspended), then dispatch personality-updated mid-flight
    const deleteClickPromise = clearBtn.click();
    await new Promise(r => setImmediate(r));
    assert.equal(typeof resolveDelete, 'function');

    win.dispatchEvent(new ctx.CustomEvent('neko:character-personality-updated', {
        detail: { characterName: 'NekoA' },
    }));
    await new Promise(r => setImmediate(r));
    assert.equal(typeof resolveMidFlightGet, 'function');

    // DELETE finishes first -> must NOT bail out; must run toast, afterSave, update UI, and trigger authoritative reconciliation GET
    resolveDelete({
        ok: true,
        status: 200,
        json: async () => ({ success: true, selection: { mode: 'default', preset_id: '', profile: {} } }),
    });
    await deleteClickPromise;
    await new Promise(r => setImmediate(r));
    assert.equal(afterSaveCount, 1, 'DELETE must still invoke afterSave even if GET started mid-flight');
    assert.equal(messages.some(m => m.type === 'success'), true, 'DELETE must still show success toast');
    assert.equal(clearBtn.disabled, true);
    assert.equal(getCallCount, 2, 'DELETE must schedule authoritative re-fetch after mid-flight event');

    // Stale mid-flight GET finally returns old override -> MUST be discarded
    resolveMidFlightGet({
        ok: true,
        status: 200,
        json: async () => ({ success: true, selection: { mode: 'override', preset_id: 'stale_preset', profile: {} } }),
    });
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    assert.equal(clearBtn.disabled, true, 'stale mid-flight GET must not override cleared default state');
});

test('PR3976 U6: saveCatgirlFromPanel awaits localechange voice reload and preserves user-selected gsv voice', async () => {
    let resolveFirstVoices;
    let resolveLocaleGsv;
    let voicesCallCount = 0;
    const calls = [];

    const fetchImpl = async (url, init = {}) => {
        const u = String(url);
        calls.push({ url: u, method: init.method || 'GET', body: init.body });
        if (u === '/api/characters/voices') {
            voicesCallCount += 1;
            if (voicesCallCount === 1) {
                return await new Promise(resolve => { resolveFirstVoices = resolve; });
            }
            return {
                ok: true,
                status: 200,
                json: async () => ({ voices: {}, free_voices: {}, native_voices: {} }),
            };
        }
        if (u === '/api/characters/custom_tts_voices?provider=gptsovits') {
            return await new Promise(resolve => { resolveLocaleGsv = resolve; });
        }
        if (u === '/api/characters/catgirl/NekoA' && (init.method || 'GET') === 'PUT') {
            return { ok: true, status: 200, json: async () => ({ success: true, character_name: 'NekoA' }) };
        }
        if (u === '/api/characters/catgirl/voice_id/NekoA' && init.method === 'PUT') {
            return { ok: true, status: 200, json: async () => ({ success: true }) };
        }
        if (u === '/api/characters/character/NekoA/language-preference') {
            return { ok: true, status: 200, json: async () => ({ success: true, language: 'auto' }) };
        }
        throw new Error('Unexpected fetch URL: ' + u);
    };

    const { ctx, win, doc } = loadCardFormContext(fetchImpl);
    const overlay = doc.createElement('div');
    overlay.className = 'catgirl-panel-overlay active';
    const container = doc.createElement('div');
    overlay.appendChild(container);
    doc.body.appendChild(overlay);

    ctx.buildCatgirlDetailForm('NekoA', {
        '档案名': 'NekoA',
        '性格': '温柔',
        voice_id: 'custom_old',
        model_type: 'vrm',
    }, false, container);
    const form = container.querySelector('form');
    const voiceSelect = form.querySelector('select[name="voice_id"]');

    // Finish initial voices load with custom_old + gsv:new
    resolveFirstVoices({
        ok: true,
        status: 200,
        json: async () => ({ voices: { custom_old: { prefix: 'Old', provider: 'minimax' } }, free_voices: {}, native_voices: {} }),
    });
    await new Promise(r => setImmediate(r));
    resolveLocaleGsv({
        ok: true,
        status: 200,
        json: async () => ({ success: true, voices: [{ voice_id: 'gsv:new', name: 'NewGSV' }] }),
    });
    await form._voicesLoadPromise;

    // User picks gsv:new
    voiceSelect.value = 'gsv:new';
    voiceSelect.dispatchEvent({ type: 'change' });
    assert.equal(voiceSelect.value, 'gsv:new');

    // localechange starts refresh B whose GSV fetch is deferred (temporarily leaving voiceSelect.value == '')
    win.i18n.language = 'en';
    win.dispatchEvent(new ctx.Event('localechange'));
    await new Promise(r => setImmediate(r));
    assert.equal(voiceSelect.value, '');

    // Trigger save while refresh B is in flight -> save must wait for refresh B & send gsv:new (never /unregister_voice)
    const savePromise = ctx.saveCatgirlFromPanel(form, 'NekoA', false);
    await new Promise(r => setImmediate(r));
    assert.equal(calls.some(c => c.url.includes('/catgirl/NekoA')), false, 'save must wait for in-flight locale voices reload');

    resolveLocaleGsv({
        ok: true,
        status: 200,
        json: async () => ({ success: true, voices: [{ voice_id: 'gsv:new', name: 'NewGSV' }] }),
    });
    await savePromise;

    const voicePut = calls.find(c => c.url === '/api/characters/catgirl/voice_id/NekoA' && c.method === 'PUT');
    assert.ok(voicePut, 'must PUT user-selected gsv:new voice_id');
    assert.deepEqual(JSON.parse(voicePut.body), { voice_id: 'gsv:new' });
    assert.equal(calls.some(c => c.url.includes('/unregister_voice')), false, 'must never unregister when user chose gsv:new');
});

test('PR3976 #13 follow-up: unresolved saved idle motion with empty motion_files keeps select enabled and play disabled', async () => {
    const l2dCalls = [];
    let savedIdleOnServer = 'motions/missing.motion3.json';
    const fetchImpl = async (url, init = {}) => {
        const u = String(url);
        if (u === '/api/characters/catgirl/l2d/NekoA' && init.method === 'PUT') {
            const payload = JSON.parse(init.body);
            l2dCalls.push(payload);
            savedIdleOnServer = payload.live2d_idle_animation;
            return { ok: true, status: 200, json: async () => ({ success: true }) };
        }
        if (u === '/api/characters/catgirl/NekoA' && (init.method || 'GET') === 'PUT') {
            return { ok: true, status: 200, json: async () => ({ success: true, character_name: 'NekoA' }) };
        }
        if (u === '/api/characters/voices') {
            return { ok: true, status: 200, json: async () => ({ voices: {} }) };
        }
        if (u === '/api/characters/custom_tts_voices?provider=gptsovits') {
            return { ok: true, status: 200, json: async () => ({ success: true, voices: [] }) };
        }
        if (u === '/api/characters/character/NekoA/language-preference') {
            return { ok: true, status: 200, json: async () => ({ success: true, language: 'auto' }) };
        }
        throw new Error('Unexpected fetch URL: ' + u);
    };

    const { ctx, win, doc } = loadCardFormContext(fetchImpl);
    ctx.loadCharacterData = async () => ({
        '猫娘': {
            NekoA: {
                '档案名': 'NekoA',
                model_type: 'live2d',
                live2d: 'mao_pro',
                live2d_idle_animation: savedIdleOnServer,
            },
        },
    });

    const placeholder = doc.createElement('div');
    placeholder.className = 'preview-placeholder';
    const controlsDiv = doc.createElement('div');
    controlsDiv.id = 'live2d-preview-controls';
    const motionSelect = doc.createElement('select');
    motionSelect.id = 'preview-motion-select';
    const exprSelect = doc.createElement('select');
    exprSelect.id = 'preview-expression-select';
    const playMotionBtn = doc.createElement('button');
    playMotionBtn.id = 'preview-play-motion-btn';
    const playExprBtn = doc.createElement('button');
    playExprBtn.id = 'preview-play-expression-btn';
    doc.body.append(placeholder, controlsDiv, motionSelect, exprSelect, playMotionBtn, playExprBtn);

    const previewCode = fs.readFileSync(
        path.join(ROOT, 'static/js/character_card_manager/model-previews.js'),
        'utf8'
    );
    const fnStart = previewCode.indexOf('// 模型加载后更新预览控件');
    const fnEnd = previewCode.indexOf('// 更新角色卡信息预览', fnStart);
    const hideStart = previewCode.indexOf('// 隐藏预览控件');
    const hideEnd = previewCode.indexOf('// 注意事项标签功能', hideStart);
    const previewSnippet = previewCode.slice(fnStart, fnEnd) + '\n' + previewCode.slice(hideStart, hideEnd);

    const previewCtx = vm.createContext({
        window: Object.assign(win, {
            _currentCardRawData: {
                '档案名': 'NekoA',
                model_type: 'live2d',
                live2d: 'mao_pro',
                live2d_idle_animation: 'motions/missing.motion3.json',
            },
            _previewMotionFiles: [],
            t: (_k, fb) => fb,
        }),
        document: doc,
        live2dPreviewManager: { _userIdleAnimations: [], currentModel: null },
        currentPreviewModel: null,
        requestAnimationFrame: () => 1,
        console,
    });
    vm.runInContext(previewSnippet, previewCtx);

    await previewCtx.updatePreviewControlsAfterModelLoad({
        motion_files: [],
        expression_files: [],
    });

    assert.equal(motionSelect.disabled, false, 'motionSelect must remain enabled when unresolved saved idle exists even if motion_files is empty');
    assert.equal(playMotionBtn.disabled, true, 'playMotionBtn must stay disabled when motion_files is empty');
    assert.equal(motionSelect.value, 'motions/missing.motion3.json');
    assert.equal(motionSelect.options[0].textContent, '无动作');

    const overlay = doc.createElement('div');
    overlay.className = 'catgirl-panel-overlay active';
    const container = doc.createElement('div');
    overlay.appendChild(container);
    doc.body.appendChild(overlay);

    ctx.buildCatgirlDetailForm('NekoA', {
        '档案名': 'NekoA',
        '性格': '温柔',
        model_type: 'live2d',
        live2d: 'mao_pro',
        live2d_idle_animation: 'motions/missing.motion3.json',
    }, false, container);
    let form = container.querySelector('form');
    await form._voicesLoadPromise;

    await ctx.saveCatgirlFromPanel(form, 'NekoA', false);
    assert.equal(l2dCalls.length, 0, 'unedited unresolved placeholder with empty motion_files must skip PUT /l2d');
    form = container.querySelector('form');
    await form._voicesLoadPromise;

    motionSelect.value = '';
    motionSelect.dispatchEvent({ type: 'change' });
    await ctx.saveCatgirlFromPanel(form, 'NekoA', false);
    assert.equal(l2dCalls.length, 1, 'explicit user clear under empty motion_files must send PUT /l2d');
    assert.deepEqual(l2dCalls[0], { live2d_idle_animation: '' });
});

test('PR3976 4661235250: personality clear isolates afterSave sync failure from clear failure alert', async () => {
    const fetchImpl = async (url, init = {}) => {
        const u = String(url);
        if (u === '/api/characters/character/NekoA/persona-selection' && init.method === 'DELETE') {
            return {
                ok: true,
                status: 200,
                json: async () => ({ success: true, selection: { mode: 'default', preset_id: '', profile: {} } }),
            };
        }
        if (u === '/api/characters/voices') {
            return { ok: true, status: 200, json: async () => ({ voices: {}, free_voices: {}, native_voices: {} }) };
        }
        if (u === '/api/characters/custom_tts_voices?provider=gptsovits') {
            return { ok: true, status: 200, json: async () => ({ success: true, voices: [] }) };
        }
        if (u === '/api/characters/character/NekoA/language-preference') {
            return { ok: true, status: 200, json: async () => ({ success: true, language: 'auto' }) };
        }
        throw new Error('Unexpected fetch URL: ' + u);
    };

    const alerts = [];
    const { ctx, win, doc, messages } = loadCardFormContext(fetchImpl);
    ctx.showAlert = async (msg) => { alerts.push(msg); };
    win.nekoCharacterProfileSync.afterSave = async () => {
        throw new Error('sync_failed');
    };

    const overlay = doc.createElement('div');
    overlay.className = 'catgirl-panel-overlay active';
    const container = doc.createElement('div');
    overlay.appendChild(container);
    doc.body.appendChild(overlay);

    ctx.buildCatgirlDetailForm('NekoA', {
        '档案名': 'NekoA',
        _reserved: { persona_override: { preset_id: 'initial_preset' } },
    }, false, container);
    const form = container.querySelector('form');
    await form._voicesLoadPromise;
    const clearBtn = form.querySelector('[data-testid="character-personality-clear"]');

    clearBtn.click();
    await new Promise(r => setImmediate(r));
    await new Promise(r => setImmediate(r));
    assert.equal(alerts.length, 0, 'post-commit afterSave failure must NOT trigger personalityClearFailed alert');
    assert.equal(clearBtn.disabled, true, 'clear button must remain disabled after DELETE succeeded');
    assert.equal(messages.some(m => m.type === 'success'), true, 'clear success toast must still appear');
    assert.equal(
        messages.some(m => m.type === 'warning' && String(m.msg).includes('人设同步未完成')),
        true,
        'sync failure after clear must show profile sync warning message'
    );
});
