'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');

function committedPanelRefreshSource(src) {
    return src.slice(src.indexOf('async function refreshCommittedCatgirlPanel'), src.indexOf('async function rebuildSavedCatgirlPanel'));
}

function createFakeElement(tag) {
    const el = {
        tagName: String(tag || 'div').toUpperCase(),
        className: '',
        id: '',
        type: '',
        hidden: false,
        disabled: false,
        textContent: '',
        innerHTML: '',
        dataset: {},
        style: {},
        attributes: {},
        children: [],
        listeners: {},
        classList: {
            _set: new Set(),
            add(...cls) { cls.forEach((c) => this._set.add(c)); },
            remove(...cls) { cls.forEach((c) => this._set.delete(c)); },
            toggle(c, force) {
                if (force === undefined) {
                    if (this._set.has(c)) this._set.delete(c);
                    else this._set.add(c);
                    return this._set.has(c);
                }
                if (force) this._set.add(c);
                else this._set.delete(c);
                return Boolean(force);
            },
            contains(c) { return this._set.has(c); },
        },
        appendChild(child) {
            this.children.push(child);
            child.parentNode = this;
            return child;
        },
        replaceChildren(...nodes) {
            this.children = [];
            nodes.forEach((n) => this.appendChild(n));
        },
        setAttribute(k, v) { this.attributes[k] = String(v); },
        getAttribute(k) { return this.attributes[k]; },
        addEventListener(type, fn) {
            (this.listeners[type] = this.listeners[type] || []).push(fn);
        },
        click() {
            (this.listeners.click || []).forEach((fn) => fn({ target: this }));
        },
        querySelector(selector) {
            return findFirst(this, selector);
        },
        querySelectorAll(selector) {
            const matches = [];
            collectAll(this, selector, matches);
            return matches;
        },
    };
    return el;
}

function matchesSelector(node, selector) {
    if (!node || typeof node !== 'object') return false;
    if (selector.startsWith('.')) {
        const cls = selector.slice(1);
        return String(node.className || '').split(/\s+/).includes(cls);
    }
    const roleMatch = selector.match(/^\[data-role=['"]([^'"]+)['"]\]$/);
    if (roleMatch) return node.dataset && node.dataset.role === roleMatch[1];
    const testidMatch = selector.match(/^\[data-testid=['"]([^'"]+)['"]\]$/);
    if (testidMatch) return node.dataset && node.dataset.testid === testidMatch[1];
    const tierMatch = selector.match(/^\[data-tier=['"]([^'"]+)['"]\]$/);
    if (tierMatch) return node.dataset && node.dataset.tier === tierMatch[1];
    return false;
}

function findFirst(root, selector) {
    for (const child of root.children || []) {
        if (matchesSelector(child, selector)) return child;
        const found = findFirst(child, selector);
        if (found) return found;
    }
    return null;
}

function collectAll(root, selector, out) {
    for (const child of root.children || []) {
        if (matchesSelector(child, selector)) out.push(child);
        collectAll(child, selector, out);
    }
}

test('onboarding renderStageOne partitions 9 presets into 3 tiers with collapsed toggle', () => {
    const stageOne = createFakeElement('div');
    stageOne.className = 'character-personality-stage-one';
    const stageTwo = createFakeElement('div');
    stageTwo.className = 'character-personality-stage-two';
    const overlay = createFakeElement('div');
    overlay.appendChild(stageOne);
    overlay.appendChild(stageTwo);

    const sandbox = {
        window: {
            addEventListener() {},
            removeEventListener() {},
            dispatchEvent() {},
            setTimeout,
            clearTimeout,
            t: (_k, fb) => (typeof fb === 'string' ? fb : _k),
            location: { origin: 'http://localhost:48911' },
        },
        document: {
            body: { style: {} },
            createElement: createFakeElement,
            addEventListener() {},
            getElementById: () => null,
        },
        getComputedStyle: () => ({ pointerEvents: 'auto' }),
        CustomEvent: function CustomEvent(name, init) {
            this.type = name;
            this.detail = init && init.detail;
        },
        console,
        setTimeout,
        clearTimeout,
    };
    sandbox.window.window = sandbox.window;
    vm.createContext(sandbox);
    const source = fs.readFileSync(
        path.join(ROOT, 'static', 'js', 'character_personality_onboarding.js'),
        'utf8'
    );
    vm.runInContext(source, sandbox);

    const manager = sandbox.window.CharacterPersonalityOnboarding;
    manager.overlay = overlay;
    manager.currentCharacterName = 'YUI';
    manager.openReason = 'onboarding';
    manager.presets = [
        { preset_id: 'natural_chat', display_name: '自然对话', display_tier: 'featured', profile: {} },
        { preset_id: 'caring_assistant', display_name: '温柔陪伴', display_tier: 'featured', profile: {} },
        { preset_id: 'chaotic_online_friend', display_name: '沙雕网友', display_tier: 'standard', profile: {} },
        { preset_id: 'empathetic_older_sister', display_name: '知心姐姐', display_tier: 'standard', profile: {} },
        { preset_id: 'classic_genki', display_name: '元气猫娘', display_tier: 'standard', profile: {} },
        { preset_id: 'frail_younger_sister', display_name: '病弱妹妹', display_tier: 'standard', profile: {} },
        { preset_id: 'tsundere_helper', display_name: '傲娇小猫', display_tier: 'collapsed', profile: {} },
        { preset_id: 'sharp_tongued_junior', display_name: '毒舌学妹', display_tier: 'collapsed', profile: {} },
        { preset_id: 'elegant_butler', display_name: '优雅执事', display_tier: 'collapsed', profile: {} },
    ];

    manager.renderStageOne();

    const featuredTier = stageOne.querySelector("[data-tier='featured']");
    const standardTier = stageOne.querySelector("[data-tier='standard']");
    const collapsedTier = stageOne.querySelector("[data-tier='collapsed']");
    assert.ok(featuredTier, 'featured tier section rendered');
    assert.ok(standardTier, 'standard tier section rendered');
    assert.ok(collapsedTier, 'collapsed tier section rendered');

    assert.equal(featuredTier.querySelectorAll('.character-personality-card').length, 2);
    assert.equal(standardTier.querySelectorAll('.character-personality-card').length, 4);

    const collapsedGrid = collapsedTier.querySelector("[data-testid='character-personality-collapsed-grid']");
    const toggleBtn = collapsedTier.querySelector("[data-testid='character-personality-more-toggle']");
    assert.ok(collapsedGrid && toggleBtn);
    assert.equal(collapsedGrid.querySelectorAll('.character-personality-card').length, 3);
    assert.equal(collapsedGrid.hidden, true, 'collapsed tier starts hidden');
    assert.equal(toggleBtn.getAttribute('aria-expanded'), 'false');

    toggleBtn.click();
    assert.equal(collapsedGrid.hidden, false, 'clicking toggle expands collapsed tier');
    assert.equal(toggleBtn.getAttribute('aria-expanded'), 'true');

    toggleBtn.click();
    assert.equal(collapsedGrid.hidden, true, 'clicking toggle again collapses tier');
    assert.equal(toggleBtn.getAttribute('aria-expanded'), 'false');
});

test('VRM motion runtime covers all 9 presets and legacy Chinese names', () => {
    const src = fs.readFileSync(path.join(ROOT, 'static', 'vrm', 'motion', 'runtime.js'), 'utf8');
    for (const id of [
        'natural_chat',
        'caring_assistant',
        'chaotic_online_friend',
        'empathetic_older_sister',
        'classic_genki',
        'frail_younger_sister',
        'tsundere_helper',
        'sharp_tongued_junior',
        'elegant_butler',
    ]) {
        assert.match(src, new RegExp(`\\b${id}:\\s*Object\\.freeze\\(`), `missing PERSONA_PROFILES.${id}`);
    }
    for (const alias of ['自然对话', '温柔陪伴', '元气猫娘', '经典元气猫娘', '傲娇小猫', '傲娇毒舌小猫', '优雅执事', '优雅全能管家']) {
        assert.ok(src.includes(`'${alias}':`), `missing PERSONA_NAME_TO_ID alias ${alias}`);
    }
});

test('app.js persona v2 upgrade notice skips fresh installs and persists ack markers', () => {
    const src = fs.readFileSync(path.join(ROOT, 'static', 'app', 'app.js'), 'utf8');
    assert.ok(src.includes("const PERSONA_V2_NOTICE_ACK_KEY = 'neko_persona_v2_upgrade_notice_ack';"));
    assert.ok(src.includes("const PERSONA_V2_NOTICE_ELIGIBLE_KEY = 'neko_persona_v2_upgrade_notice_eligible';"));
    assert.ok(src.includes("kind: 'persona_v2_upgrade'"));
    assert.ok(src.includes("notice.personaV2Upgrade.title"));
    assert.ok(src.includes("notice.personaV2Upgrade.message"));
    // Eligibility persistence call (not just the const declaration) must occur before /api/changelog mutates neko_last_notified_version
    const persistIdx = src.indexOf("localStorage.setItem(PERSONA_V2_NOTICE_ELIGIBLE_KEY, '1')");
    const changelogFetchIdx = src.indexOf("fetch(`/api/changelog?");
    assert.ok(persistIdx > -1 && changelogFetchIdx > -1, 'expected eligibility setItem and changelog fetch');
    assert.ok(
        persistIdx < changelogFetchIdx,
        'eligibility must be persisted before changelog advances neko_last_notified_version'
    );
});

test('character card manager renders v2/v1 switch wired to persona-prompt-version without trailing slash', () => {
    const src = fs.readFileSync(
        path.join(ROOT, 'static', 'js', 'character_card_manager', 'card-form-and-actions.js'),
        'utf8'
    );
    const css = fs.readFileSync(
        path.join(ROOT, 'static', 'css', 'character_personality_onboarding.css'),
        'utf8'
    );
    assert.ok(src.includes('character-persona-prompt-version-toggle'));
    assert.ok(src.includes('/persona-prompt-version`'));
    assert.ok(!src.includes('/persona-prompt-version/'));
    assert.ok(src.includes("input.classList.contains('persona-prompt-version-toggle')"));
    assert.ok(src.includes('natural_chat: true'));
    assert.ok(src.includes('caring_assistant: true'));
    assert.ok(src.includes('currentPersonality.hasVersionMeta'));
    assert.ok(css.includes('.character-personality-card.character-personality-card-featured'));
});

test('renamed Yui shows the reviewed recovery action only when the server offers it', () => {
    const src = fs.readFileSync(path.join(ROOT, 'static/js/character_card_manager/card-form-and-actions.js'), 'utf8');
    const refresh = src.slice(src.indexOf('    function refreshPersonalityDisplay()'), src.indexOf('    async function resyncPromptVersionFromServer'));
    const context = { name: 'Postcard', cat: {}, isNew: false, form: { _builtinRecoveryAvailable: true },
        window: {}, personalitySummary: { dataset: {} }, personalityClearBtn: {}, restoreYui: {},
        promptVersionRow: {}, promptVersionToggle: createFakeElement('input'), promptVersionLabel: {}, promptVersionHint: {},
        readCharacterPersonalitySelection: () => ({ hasOverride: false, hasVersionMeta: true, hasCustomSystemPrompt: false }),
    };
    vm.runInNewContext(refresh + '\nrefreshPersonalityDisplay()', context);
    assert.equal(context.restoreYui.hidden, false);
    context.form._builtinRecoveryAvailable = false;
    vm.runInNewContext('refreshPersonalityDisplay()', context);
    assert.equal(context.restoreYui.hidden, true);
});

test('recovering a long card rebuilds the current form before another save', async () => {
    const src = fs.readFileSync(path.join(ROOT, 'static/js/character_card_manager/card-form-and-actions.js'), 'utf8');
    const action = src.slice(src.indexOf('    const restoreYui ='), src.indexOf('    function refreshPersonalityDisplay()'));
    const form = {isConnected: true, dataset: {}}, calls = [], longText = 'Draw a small umbrella.\n'.repeat(2000);
    const context = {form, setTimeout, name: 'Postcard', document: {createElement: createFakeElement}, window: {},
        showConfirmDialog: async (message, options) => { assert.equal(message, longText); assert.ok(options.scrollMessage); assert.match(options.title, /v2 · en$/); return true; },
        fetch: async (url) => url.endsWith('/restore-builtin-yui') ? {ok:true} : {ok:true,json:async()=>({builtin_recovery:{text:longText, proof:'p', version:'v2', locale:'en'}})},
        rebuildSavedCatgirlPanel: async (target, name) => { assert.equal(target.inert, true); calls.push(name); return true; },
        loadCharacterCards: async () => calls.push('refresh'),
    };
    const btn = vm.runInNewContext(committedPanelRefreshSource(src) + action + '\nrestoreYui', context);
    await btn.listeners.click[0]();
    assert.deepEqual(calls, ['Postcard', 'refresh']);
    calls.length = 0;
    form.inert = false; // Reopen an editable form for the failed refresh case.
    context.rebuildSavedCatgirlPanel = async () => false;
    context.closeCatgirlPanel = async () => { assert.ok(form.inert); calls.push('close'); };
    await btn.listeners.click[0]();
    assert.deepEqual(calls, ['close', 'refresh']);
    calls.length = 0;
    form.inert = false;
    context.loadCharacterCards = async () => { throw Error('list unavailable'); };
    context.window.nekoCharacterProfileSync = {afterSave: async n => calls.push(n)};
    context.window.t = key => key;
    context.showAlertDialog = (msg, {type}) => calls.push(msg, type);
    await btn.listeners.click[0]();
    assert.deepEqual(calls, ['close', 'Postcard', 'character.restoreBuiltinYuiRefreshFailed', 'warning']);
});

test('a remote choice after recovery cannot write the previous postcard form back on nickname blur', async () => {
    const src = fs.readFileSync(path.join(ROOT, 'static/js/character_card_manager/card-form-and-actions.js'), 'utf8');
    const master = fs.readFileSync(path.join(ROOT, 'static/js/character_card_manager/master-profile.js'), 'utf8');
    const action = src.slice(src.indexOf('    const restoreYui ='), src.indexOf('    function refreshPersonalityDisplay()'));
    const form = {isConnected:true, dataset:{}}, name = 'Postcard';
    let editor = form, stored = {nickname:'Mint'}, acceptRemote;
    const ctx = {form, name, setTimeout, document:{createElement:createFakeElement},
        window:{nekoCharacterProfileSync:{afterSave:async()=>{acceptRemote=()=>{stored={postcard:'Keep the blue umbrella.'};};}}},
        fetch: async (_url, options) => {
            if (options?.method === 'PUT') { stored = JSON.parse(options.body); return {ok:false}; }
            return {ok:true, json:async()=>({builtin_recovery:{text:'Old postcard',proof:'p'}})};
        },
        showConfirmDialog:async()=>true,
        closeCatgirlPanel:async()=>{form.isConnected=false; editor=null;},
        rebuildSavedCatgirlPanel:async()=>{editor={isConnected:true, fields:{...stored}, dataset:{}}; return true;},
        normalizeCharacterFieldName:k=>k, collectCharacterFields:f=>({data:{...f.fields},fieldOrder:[]}), attachCharacterFieldOrderPayload:()=>{},
    };
    const btn = vm.runInNewContext(committedPanelRefreshSource(src) + action + '\nrestoreYui', ctx);
    const blur = vm.runInNewContext(master.slice(master.indexOf('async function panelAutoSaveCatgirlField'), master.indexOf('async function addMasterField')) + '\npanelAutoSaveCatgirlField', ctx);
    await btn.listeners.click[0]();
    acceptRemote(); // The conflict dialog resolves after the afterSave call has already returned.
    editor ??= {isConnected:true, fields:{...stored}, dataset:{}};
    editor.fields.nickname = 'Rain';
    await blur({name:'nickname', closest:()=>editor}, name);
    assert.deepEqual(stored, {postcard:'Keep the blue umbrella.',nickname:'Rain'});
});

test('missing card data after recovery cannot replace the inert form with editable empty fields', async () => {
    const src = fs.readFileSync(path.join(ROOT, 'static/js/character_card_manager/card-form-and-actions.js'), 'utf8');
    const rebuild = src.slice(src.indexOf('async function rebuildSavedCatgirlPanel'), src.indexOf('async function saveCatgirlFromPanel'));
    for (const data of [null, {'猫娘': {}}, {'猫娘': {Postcard: null}}, {'猫娘': {Postcard: {}}}]) {
        const container = {closest: () => null}, form = {parentNode: container, inert: true, isConnected: true};
        let builds = 0;
        const context = {loadCharacterData: async () => data, buildCatgirlDetailForm: () => { builds++; }, form};
        const refreshed = await vm.runInNewContext(rebuild + '\nrebuildSavedCatgirlPanel(form, "Postcard")', context);
        assert.equal(refreshed, false);
        assert.equal(builds, 0);
        assert.equal(form.inert, true);
    }
});

test('recovery waits for an in-flight field save before fetching proof and unlocks on cancel', async () => {
    const script = name => fs.readFileSync(path.join(ROOT, 'static/js/character_card_manager', name + '.js'), 'utf8');
    const card = script('card-form-and-actions'), master = script('master-profile');
    const form = {isConnected:true, dataset:{}}, input = {name:'Color', closest:()=>form}, calls = [];
    let release;
    const write = new Promise(resolve => { release = resolve; });
    const context = {form, input, name:'Postcard', document:{createElement:createFakeElement}, window:{}, setTimeout,
        normalizeCharacterFieldName: value => value, collectCharacterFields: () => ({data:{Color:'Blue'}, fieldOrder:[]}),
        attachCharacterFieldOrderPayload: () => {}, showConfirmDialog: async () => false,
        fetch: async (url, init) => {
            if (init?.method === 'PUT') { calls.push('write'); return write; }
            calls.push('preview'); return {ok:true,json:async()=>({builtin_recovery:{text:'Blue',proof:'fresh'}})};
        },
    };
    const autosave = vm.runInNewContext(master.slice(master.indexOf('async function panelAutoSaveCatgirlField'), master.indexOf('async function addMasterField')) + '\npanelAutoSaveCatgirlField', context);
    const button = vm.runInNewContext(card.slice(card.indexOf('    const restoreYui ='), card.indexOf('    function refreshPersonalityDisplay()')) + '\nrestoreYui', context);
    const saving = autosave(input, 'Postcard'), recovering = button.listeners.click[0]();
    await new Promise(resolve => setTimeout(resolve, 5));
    await autosave(input, 'Postcard');
    assert.deepEqual(calls, ['write']); assert.equal(form.inert, true);
    release({ok:false}); await saving; await recovering;
    assert.deepEqual(calls, ['write', 'preview']); assert.equal(form.inert, false); assert.equal(form._profileWritesPaused, false);
});

test('a lost response or rejected recovery reloads or closes the old editor', async () => {
    const src = fs.readFileSync(path.join(ROOT, 'static/js/character_card_manager/card-form-and-actions.js'), 'utf8');
    const action = src.slice(src.indexOf('    const restoreYui ='), src.indexOf('    function refreshPersonalityDisplay()'));
    for (const [status, canRead] of [[0, true], [0, false], [503, false], [400, true], [423, true], [409, true], [409, false]]) {
        const form = {isConnected:true, dataset:{}}, calls = [];
        const context = {form, setTimeout, name:'Postcard', document:{createElement:createFakeElement},
            window:{t:key=>key}, showConfirmDialog:async()=>true, showAlertDialog:(msg,{type})=>{assert.equal(type, 'error'); calls.push(msg);},
            fetch:async (_url, options) => {
                if (options.method !== 'POST') return {ok:true,json:async()=>({builtin_recovery:{text:'Old postcard', proof:'p'}})};
                if (!status) throw new TypeError('Response lost');
                return {ok:false, status};
            },
            rebuildSavedCatgirlPanel:async()=>{ assert.ok(form.inert); calls.push('read'); return canRead; },
            closeCatgirlPanel:async()=>{ assert.ok(form.inert); calls.push('close'); },
        };
        const btn = vm.runInNewContext(committedPanelRefreshSource(src) + action + '\nrestoreYui', context);
        await btn.listeners.click[0]();
        const expected = canRead ? ['read'] : ['read', 'close'];
        const notice = status === 409 ? 'Changed' : status === 423 ? 'Busy' : 'Failed';
        assert.deepEqual(calls, [...expected, 'character.restoreBuiltinYui' + notice]);
        assert.equal(form.inert, true);
        assert.equal(form._profileWritesPaused, true);
    }
});

test('a blocked card maker never leaves the successfully created postcard editable as a new character', async () => {
    const src = fs.readFileSync(path.join(ROOT, 'static/js/character_card_manager/card-form-and-actions.js'), 'utf8');
    const start = src.indexOf('        if (isNew) {\n            const catgirlName = savedCatgirlName;');
    const branch = src.slice(start, src.indexOf('        } else {\n            const container = form.parentNode;', start)) + '\n}';
    for (const canRead of [false, true]) {
        const form = {isConnected:true, dataset:{}}, calls = [];
        const context = {isNew:true, form, savedCatgirlName:'Postcard', window:{}, URLSearchParams,
            CHARACTER_MANAGER_CARD_MAKER_WINDOW_NAME:'maker', openManagedPopup:()=>null, showAlertDialog:async()=>{},
            rebuildSavedCatgirlPanel:async (_form, name)=>{ assert.equal(name, 'Postcard'); calls.push('read'); return canRead; },
            closeCatgirlPanel:async()=>{ assert.ok(form.inert); calls.push('close'); },
        };
        await vm.runInNewContext(committedPanelRefreshSource(src) + '(async () => {' + branch + '})()', context);
        assert.deepEqual(calls, canRead ? ['read'] : ['read', 'close']);
    }
});

for (const recoveredInOtherTab of [false, true]) test(`an obsolete recovery preview (already restored: ${recoveredInOtherTab}) keeps the other tab’s postcard on nickname save`, async () => {
    const script = file => fs.readFileSync(path.join(ROOT, 'static/js/character_card_manager', file + '.js'), 'utf8');
    const src = script('card-form-and-actions'), master = script('master-profile');
    const action = src.slice(src.indexOf('    const restoreYui ='), src.indexOf('    function refreshPersonalityDisplay()'));
    const refresh = src.slice(src.indexOf('async function refreshCommittedCatgirlPanel'), src.indexOf('async function saveCatgirlFromPanel'));
    const form = {isConnected:true, dataset:{}, parentNode:{closest:()=>null}, fields:{postcard:'Old draft'}};
    const remote = {postcard:'Keep the blue umbrella from tab B'};
    let freshForm, saved;
    const context = {form, name:'Postcard', document:{createElement:createFakeElement}, window:{t:key=>key}, setTimeout,
        showConfirmDialog:async()=>true, showAlertDialog:()=>{},
        loadCharacterData:async()=>({'猫娘':{Postcard:remote}}),
        buildCatgirlDetailForm:(_name, fields)=>{ form.isConnected=false; freshForm={fields:{...fields}}; },
        normalizeCharacterFieldName:key=>key, collectCharacterFields:target=>({data:{...target.fields},fieldOrder:[]}),
        attachCharacterFieldOrderPayload:()=>{},
        fetch:async (_url, options)=>{
            if (options.method === 'POST') return {ok:false,status:409};
            if (options.method === 'PUT') { saved=JSON.parse(options.body); return {ok:false}; }
            return {ok:true,json:async()=>({builtin_recovery: recoveredInOtherTab ? null : {text:'Old draft',proof:'outdated'}})};
        },
    };
    const button = vm.runInNewContext(refresh + action + '\nrestoreYui', context);
    const autoSave = vm.runInNewContext(master.slice(master.indexOf('async function panelAutoSaveCatgirlField'), master.indexOf('async function addMasterField')) + '\npanelAutoSaveCatgirlField', context);
    await button.listeners.click[0]();
    await autoSave({name:'nickname',closest:()=>form}, 'Postcard');
    assert.equal(saved, undefined);
    assert.deepEqual(freshForm.fields, remote);
    freshForm.fields.nickname = 'Yui';
    await autoSave({name:'nickname',closest:()=>freshForm}, 'Postcard');
    assert.deepEqual(saved, {...remote,nickname:'Yui'});
});
