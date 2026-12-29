// Contract and behavior tests for the Wave 3 modular split of
// static/js/model_manager/page-controller.js into domain-specific factories.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const PROJECT_ROOT = path.resolve(__dirname, '..', '..');
const MODEL_MANAGER_DIR = path.join(PROJECT_ROOT, 'static', 'js', 'model_manager');
const MODEL_MANAGER_TEMPLATE = path.join(PROJECT_ROOT, 'templates', 'model_manager.html');
const PAGE_CONTROLLER_PATH = path.join(MODEL_MANAGER_DIR, 'page-controller.js');

const SUBMODULES = [
    { file: 'delete-modal-focus.js', exportName: 'createModelManagerDeleteModalFocus' },
    { file: 'mmd-delete-modals.js', exportName: 'createModelManagerMmdDeleteModals' },
    { file: 'vrm-expression-controls.js', exportName: 'createModelManagerVrmExpressionControls' },
    { file: 'lighting-mmd-controls.js', exportName: 'createModelManagerLightingMmdControls' },
    { file: 'status-notifications.js', exportName: 'createModelManagerStatusNotifications' },
    { file: 'idle-animation-picker.js', exportName: 'createModelManagerIdleAnimationPicker' },
    { file: 'idle-material-fade.js', exportName: 'createModelManagerIdleMaterialFade' },
    { file: 'idle-rotation.js', exportName: 'createModelManagerIdleRotation' },
    { file: 'live2d-selection.js', exportName: 'createModelManagerLive2DSelection' },
];

function createClassList(initial = []) {
    const set = new Set(initial);
    return {
        add(...names) { names.forEach((n) => set.add(n)); },
        remove(...names) { names.forEach((n) => set.delete(n)); },
        contains(name) { return set.has(name); },
        toggle(name, force) {
            if (force === undefined) {
                if (set.has(name)) { set.delete(name); return false; }
                set.add(name); return true;
            }
            if (force) { set.add(name); return true; }
            set.delete(name); return false;
        },
    };
}

function createFakeElement(tag = 'div', props = {}) {
    const listeners = {};
    const attrs = {};
    const el = {
        tagName: tag.toUpperCase(),
        id: props.id || '',
        value: props.value ?? '',
        checked: Boolean(props.checked),
        disabled: Boolean(props.disabled),
        hidden: Boolean(props.hidden),
        isConnected: true,
        textContent: props.textContent || '',
        get innerHTML() { return this._innerHTML || ''; },
        set innerHTML(value) { this._innerHTML = String(value); this.children.length = 0; },
        title: '',
        src: '',
        tabIndex: 0,
        dataset: {},
        style: {
            display: '',
            opacity: '',
            removeProperty(prop) { delete this[prop]; },
        },
        classList: createClassList(props.classes || []),
        children: [],
        options: [],
        selectedIndex: -1,
        parentElement: null,
        focusCalls: 0,
        focus(opts) {
            this.focusCalls += 1;
            this.lastFocusOpts = opts;
            if (this._ownerDoc) this._ownerDoc.activeElement = this;
        },
        setAttribute(k, v) { attrs[k] = String(v); },
        getAttribute(k) { return Object.hasOwn(attrs, k) ? attrs[k] : null; },
        removeAttribute(k) { delete attrs[k]; },
        append(...nodes) {
            nodes.forEach((n) => { if (typeof n === 'string') this.textContent += n; else this.appendChild(n); });
        },
        getClientRects() { return this.hidden ? [] : [{ width: 10, height: 10 }]; },
        appendChild(child) {
            child.parentElement = this;
            child._ownerDoc = this._ownerDoc;
            this.children.push(child);
            if (this.tagName === 'SELECT' && child.tagName === 'OPTION') {
                this.options.push(child);
            }
            return child;
        },
        addEventListener(type, fn) {
            (listeners[type] ||= []).push(fn);
        },
        removeEventListener(type, fn) {
            listeners[type] = (listeners[type] || []).filter((f) => f !== fn);
        },
        dispatchEvent(evt) {
            const event = {
                target: this,
                currentTarget: this,
                preventDefault() { this.defaultPrevented = true; },
                stopPropagation() { this.propagationStopped = true; },
                ...evt,
            };
            for (const fn of listeners[event.type] || []) {
                fn(event);
            }
            return event;
        },
        contains(target) {
            if (target === this) return true;
            return this.children.some((c) => typeof c.contains === 'function' && c.contains(target));
        },
        querySelector(sel) {
            if (sel.startsWith('.')) {
                const cls = sel.slice(1);
                for (const c of this.children) {
                    if (c.classList?.contains(cls)) return c;
                    const nested = c.querySelector?.(sel);
                    if (nested) return nested;
                }
            }
            return null;
        },
        querySelectorAll(sel) {
            if (typeof this._querySelectorAllOverride === 'function') {
                return this._querySelectorAllOverride(sel);
            }
            return this.children.filter((c) => !c.disabled && !c.hidden);
        },
    };
    return el;
}

function createFakeDocument(elementsById = {}) {
    const docListeners = {};
    const body = createFakeElement('body');
    const doc = {
        body,
        activeElement: body,
        _hasOverlay: false,
        getElementById(id) {
            return elementsById[id] || null;
        },
        createElement(tag) {
            const el = createFakeElement(tag);
            el._ownerDoc = doc;
            return el;
        },
        querySelector(sel) {
            if (sel === '.modal-overlay') {
                return doc._hasOverlay ? createFakeElement('div', { classes: ['modal-overlay'] }) : null;
            }
            return null;
        },
        addEventListener(type, fn) {
            (docListeners[type] ||= []).push(fn);
        },
        removeEventListener(type, fn) {
            docListeners[type] = (docListeners[type] || []).filter((f) => f !== fn);
        },
        dispatchKeydown(evt) {
            const event = {
                type: 'keydown',
                defaultPrevented: false,
                preventDefault() { this.defaultPrevented = true; },
                ...evt,
            };
            for (const fn of docListeners.keydown || []) fn(event);
            return event;
        },
    };
    for (const el of Object.values(elementsById)) {
        if (el) el._ownerDoc = doc;
    }
    return doc;
}

function loadSubmodulesInVm() {
    const win = {};
    win.window = win;
    win.globalThis = win;
    const context = vm.createContext({
        window: win,
        globalThis: win,
        console,
        setTimeout,
        clearTimeout,
        Event: class FakeEvent {
            constructor(type, init = {}) {
                this.type = type;
                this.bubbles = Boolean(init.bubbles);
            }
        },
    });
    const loadListeners = {};
    win.addEventListener = (type, handler) => { loadListeners[type] = handler; };
    for (const mod of SUBMODULES) {
        const filePath = path.join(MODEL_MANAGER_DIR, mod.file);
        const code = fs.readFileSync(filePath, 'utf8');
        vm.runInContext(code, context, { filename: mod.file });
    }
    delete win.addEventListener;
    win.loadListeners = loadListeners;
    return win;
}

test('templates/model_manager.html loads extracted submodules in strict dependency order before page-controller.js', () => {
    const html = fs.readFileSync(MODEL_MANAGER_TEMPLATE, 'utf8');
    const expectedOrder = [
        'path-request-fullscreen.js',
        'delete-modal-focus.js',
        'mmd-delete-modals.js',
        'vrm-expression-controls.js',
        'lighting-mmd-controls.js',
        'status-notifications.js',
        'idle-animation-picker.js',
        'idle-material-fade.js',
        'idle-rotation.js',
        'live2d-selection.js',
        'page-controller.js',
    ];
    const scriptRegex = /<script\s+[^>]*src=(?:"([^"]+)"|'([^']+)')/g;
    let match;
    const loadedScripts = [];
    while ((match = scriptRegex.exec(html)) !== null) {
        loadedScripts.push(match[1] || match[2]);
    }

    const positions = expectedOrder.map((name) => {
        const needle = `/static/js/model_manager/${name}?v={{ static_asset_version | default('0') }}`;
        const idx = loadedScripts.findIndex(src => src === needle);
        assert.ok(idx >= 0, `Expected versioned script src for ${name} in templates/model_manager.html`);
        return idx;
    });
    for (let i = 1; i < positions.length; i += 1) {
        assert.ok(
            positions[i - 1] < positions[i],
            `${expectedOrder[i - 1]} must load before ${expectedOrder[i]}`
        );
    }
});

test('all extracted submodules register expected factories on window in browser-like vm and avoid trailing API slashes', () => {
    const win = loadSubmodulesInVm();
    for (const mod of SUBMODULES) {
        assert.equal(
            typeof win[mod.exportName],
            'function',
            `${mod.file} must export window.${mod.exportName}`
        );
        const src = fs.readFileSync(path.join(MODEL_MANAGER_DIR, mod.file), 'utf8');
        assert.doesNotMatch(
            src,
            /['"`]\/api\/[^'"`]*\/['"`]/,
            `${mod.file} must not contain trailing-slash API URLs`
        );
    }
});

test('page-controller.js initializes vrmExpressionControls before synchronous localization refresh to prevent TDZ', () => {
    const controllerSource = fs.readFileSync(PAGE_CONTROLLER_PATH, 'utf8');
    const initPos = controllerSource.indexOf('window.createModelManagerVrmExpressionControls(');
    const dropdownInitPos = controllerSource.indexOf('function initDropdownManagers()');
    const refreshPos = controllerSource.indexOf('refreshLocalizedInteractiveTexts();');
    assert.ok(initPos > 0, 'page-controller.js must call window.createModelManagerVrmExpressionControls');
    assert.ok(initPos < dropdownInitPos, 'vrmExpressionControls must initialize before initDropdownManagers');
    assert.ok(initPos < refreshPos, 'vrmExpressionControls must initialize before refreshLocalizedInteractiveTexts');
    assert.ok(controllerSource.includes('window.createModelManagerDeleteModalFocus('));
    assert.ok(controllerSource.includes('window.createModelManagerMmdDeleteModals('));
    assert.ok(controllerSource.includes('window.createModelManagerLightingMmdControls('));
});

test('delete-modal-focus restores trigger focus, yields to .modal-overlay, and traps Tab/Escape', () => {
    const win = loadSubmodulesInVm();
    const triggerBtn = createFakeElement('button', { id: 'open-btn' });
    const firstBtn = createFakeElement('button', { id: 'first' });
    const lastBtn = createFakeElement('button', { id: 'last' });
    const modal = createFakeElement('div', { id: 'delete-modal' });
    modal.appendChild(firstBtn);
    modal.appendChild(lastBtn);
    const doc = createFakeDocument({ 'open-btn': triggerBtn, 'delete-modal': modal });
    firstBtn._ownerDoc = doc;
    lastBtn._ownerDoc = doc;
    doc.activeElement = triggerBtn;

    const focusCtrl = win.createModelManagerDeleteModalFocus({ document: doc });
    let hiddenCalls = 0;
    const unbind = focusCtrl.bindDeleteModalKeydown(() => [
        { modal, hide: () => { hiddenCalls += 1; modal.classList.remove('show'); } },
    ]);

    modal.classList.add('show');
    focusCtrl.openDeleteModalFocus(modal, triggerBtn);
    assert.equal(doc.activeElement, firstBtn);

    // Shift+Tab from first loops to last
    const shiftTab = doc.dispatchKeydown({ key: 'Tab', shiftKey: true });
    assert.equal(shiftTab.defaultPrevented, true);
    assert.equal(doc.activeElement, lastBtn);

    // Tab from last loops to first
    const forwardTab = doc.dispatchKeydown({ key: 'Tab', shiftKey: false });
    assert.equal(forwardTab.defaultPrevented, true);
    assert.equal(doc.activeElement, firstBtn);

    // Top-level .modal-overlay takes precedence over delete modal Escape
    doc._hasOverlay = true;
    const ignoredEsc = doc.dispatchKeydown({ key: 'Escape' });
    assert.equal(ignoredEsc.defaultPrevented, false);
    assert.equal(hiddenCalls, 0);

    // Without overlay, Escape closes modal; closing restores saved trigger
    doc._hasOverlay = false;
    const esc = doc.dispatchKeydown({ key: 'Escape' });
    assert.equal(esc.defaultPrevented, true);
    assert.equal(hiddenCalls, 1);

    focusCtrl.closeDeleteModalFocus(modal, triggerBtn, true);
    assert.equal(doc.activeElement, triggerBtn);
    unbind();
});

function loadRequestHelper(fetch) {
    const source = fs.readFileSync(path.join(MODEL_MANAGER_DIR, 'path-request-fullscreen.js'), 'utf8');
    return vm.runInNewContext(source + '\nRequestHelper', {
        AbortController, setTimeout, clearTimeout, fetch, console: { warn() {}, error() {} },
        modelManagerText: (_key, fallback) => fallback,
    });
}

for (const method of ['GET', 'PUT', 'DELETE']) {
    test(`model manager ${method} distinguishes a lost reply from an explicit rejection`, async () => {
        const helper = loadRequestHelper(async path => {
            if (path === 'offline') throw Object.freeze(new TypeError('connection lost'));
            if (path === 'incomplete') return Response.json({});
            return new Response(path === 'invalid' ? '{' : '{"success":false,"error":"denied"}', {
                status: path === 'rejected' ? 409 : 200,
                headers: { 'Content-Type': path === 'html' ? 'text/html' : 'application/json' },
            });
        });
        for (const path of ['offline', 'invalid', 'html', 'rejected']) {
            await assert.rejects(helper.fetchJson(path, { method }), error => {
                assert.equal(Boolean(error.writeUnconfirmed), method !== 'GET' && path !== 'rejected', path);
                if (path === 'rejected') assert.equal(error.message, 'denied');
                return true;
            });
        }
        assert.equal((await helper.fetchJson('declined', { method })).success, false);
        if (method !== 'GET') await assert.rejects(helper.fetchJson('incomplete', { method }), { writeUnconfirmed: true });
    });
}

test('lost delete replies refresh the affected selectors without retrying or reporting failure', async () => {
    const source = fs.readFileSync(PAGE_CONTROLLER_PATH, 'utf8');
    const deleted = [], refreshed = [], alerts = [];
    const selected = new Set(['live2d:old', 'vrm:old.vrm', 'mmd:old.pmx', 'pngtuber:old']);
    const context = {
        selectedDeleteModels: selected, deleteModelModalGeneration: 1, currentModelInfo: null,
        currentModelType: 'live2d', modelSelect: {}, vrmModelSelect: null, mmdModelSelect: null,
        getBoundPNGTuberDeleteKeys: () => ({}), isBoundPNGTuberDeleteKey: () => false,
        t: (key, _, params) => key + (params?.count ?? ''), showConfirm: async () => true,
        confirmDeleteBtn: {}, updateConfirmDeleteButton() {}, setModelManagerLocalizedText() {},
        console: { error() {} }, showAlert: async message => alerts.push(message),
        RequestHelper: loadRequestHelper(async (url, { method }) => {
            if (method === 'DELETE') {
                deleted.push(url);
                return new Response('{', { headers: { 'Content-Type': 'application/json' } });
            }
            refreshed.push(url);
            return Response.json([]);
        }),
        loadUserModels: async () => refreshed.push('modal'),
        loadLive3DModels: async () => refreshed.push('vrm'),
        loadMMDModels: async () => refreshed.push('mmd'),
        window: { dispatchEvent: event => refreshed.push(event.type) },
        CustomEvent: class { constructor(type) { this.type = type; } },
    };
    vm.runInNewContext(source.slice(source.indexOf('    async function deleteSelectedModels()'),
        source.indexOf('    if (deleteModelBtn)')), context);
    await context.deleteSelectedModels();
    assert.equal(deleted.length, 4);
    assert.equal(new Set(deleted).size, 4);
    assert.deepEqual(refreshed, ['modal', '/api/live2d/models', 'vrm', 'mmd', 'pngtuber-optional-refresh']);
    assert.deepEqual(alerts, ['live2d.deleteUnconfirmed4']);
});

test('mmd-delete-modals protects bound MMD model, deletes selected user models, and stops deleted VMD animation', async () => {
    const win = loadSubmodulesInVm();
    const deleteMmdModelBtn = createFakeElement('button', { id: 'delete-mmd-model-btn' });
    const deleteMmdModelModal = createFakeElement('div', { id: 'delete-mmd-model-modal' });
    const mmdUserModelList = createFakeElement('div', { id: 'mmd-user-model-list' });
    const confirmDeleteMMDBtn = createFakeElement('button', { id: 'confirm-delete-mmd-btn' });
    const cancelDeleteMMDBtn = createFakeElement('button', { id: 'cancel-delete-mmd-btn' });
    const closeDeleteMMDModal = createFakeElement('button', { id: 'close-delete-mmd-modal' });

    const deleteMmdAnimModal = createFakeElement('div', { id: 'delete-mmd-animation-modal' });
    const mmdUserAnimList = createFakeElement('div', { id: 'mmd-user-animation-list' });
    const confirmDeleteMmdAnimBtn = createFakeElement('button', { id: 'confirm-delete-mmd-animation-btn' });
    const cancelDeleteMmdAnimBtn = createFakeElement('button', { id: 'cancel-delete-mmd-animation-btn' });
    const closeDeleteMmdAnimModal = createFakeElement('button', { id: 'close-delete-mmd-animation-modal' });

    const mmdModelSelect = createFakeElement('select', { id: 'mmd-model-select', value: '/user_mmd/active.pmx' });
    const mmdAnimationSelect = createFakeElement('select', { id: 'mmd-animation-select', value: '/user_vmd/dance.vmd' });
    const playMmdAnimationBtn = createFakeElement('button', { id: 'play-mmd-animation-btn' });
    const deleteMmdAnimationBtn = createFakeElement('button', { id: 'delete-mmd-animation-btn' });

    const doc = createFakeDocument({
        'delete-mmd-model-btn': deleteMmdModelBtn,
        'delete-mmd-model-modal': deleteMmdModelModal,
        'mmd-user-model-list': mmdUserModelList,
        'confirm-delete-mmd-btn': confirmDeleteMMDBtn,
        'cancel-delete-mmd-btn': cancelDeleteMMDBtn,
        'close-delete-mmd-modal': closeDeleteMMDModal,
        'delete-mmd-animation-modal': deleteMmdAnimModal,
        'mmd-user-animation-list': mmdUserAnimList,
        'confirm-delete-mmd-animation-btn': confirmDeleteMmdAnimBtn,
        'cancel-delete-mmd-animation-btn': cancelDeleteMmdAnimBtn,
        'close-delete-mmd-animation-modal': closeDeleteMmdAnimModal,
    });

    let stoppedCount = 0;
    let resetPlaybackCount = 0;
    const statusCalls = [];
    const fetchCalls = [];
    let modelListReloaded = 0;
    let animListReloaded = 0;
    let refreshStatus = 'ready';

    win.mmdManager = {
        currentAnimationUrl: '/user_vmd/dance.vmd',
        stopAnimation() { stoppedCount += 1; },
    };

    const requestHelper = {
        async fetchJson(url, opts = {}) {
            fetchCalls.push({ url, method: opts.method || 'GET', body: opts.body || null });
            if (url === '/api/model/mmd/models') {
                return {
                    success: true,
                    models: [
                        { name: 'BuiltIn', filename: 'builtin.pmx', url: '/builtin/b.pmx', location: 'builtin', size: 1024 },
                        { name: 'Active', filename: 'active.pmx', url: '/user_mmd/active.pmx', location: 'user', size: 2048 },
                        { name: 'Spare', filename: 'spare.pmx', url: '/user_mmd/spare.pmx', location: 'user', size: 4096 },
                    ],
                };
            }
            if (url === '/api/model/mmd/animations/list') {
                return {
                    success: true,
                    animations: [
                        { name: 'Dance', filename: 'dance.vmd', url: '/user_vmd/dance.vmd' },
                    ],
                };
            }
            if (url === '/api/model/mmd/model' || url === '/api/model/mmd/animation') {
                return { success: true };
            }
            throw new Error(`Unexpected url: ${url}`);
        },
    };

    const focusCtrl = win.createModelManagerDeleteModalFocus({ document: doc });
    const modals = win.createModelManagerMmdDeleteModals({
        document: doc,
        window: win,
        requestHelper,
        showConfirm: async () => true,
        showStatus: (msg, dur, tone) => statusCalls.push({ msg, dur, tone }),
        t: (_k, fallback, params = {}) => fallback.replace(/\{\{(\w+)\}\}/g, (_, k) => String(params[k] ?? '')),
        focusController: focusCtrl,
        getMmdModelSelect: () => mmdModelSelect,
        getPlayMmdAnimationBtn: () => playMmdAnimationBtn,
        getDeleteMmdAnimationBtn: () => deleteMmdAnimationBtn,
        loadMMDModels: async () => { modelListReloaded += 1; },
        loadMMDAnimations: async ({ onSelectionRemoved }) => {
            animListReloaded += 1;
            if (refreshStatus === 'stale') {
                mmdAnimationSelect.value = '/user_vmd/new.vmd';
                mmdAnimationSelect.options = [{value:'/user_vmd/dance.vmd'}, {value:mmdAnimationSelect.value}];
            } else if (refreshStatus === 'ready' && mmdAnimationSelect.value === '/user_vmd/dance.vmd') {
                const removed = mmdAnimationSelect.value;
                mmdAnimationSelect.value = '';
                mmdAnimationSelect.options = [];
                onSelectionRemoved(removed);
            }
            return refreshStatus;
        },
        resetMmdPlaybackState: () => { resetPlaybackCount += 1; },
    });

    await modals.loadMMDUserModels();
    assert.equal(mmdUserModelList.children.length, 2, 'only user-location MMD models should render');
    const activeCheckbox = mmdUserModelList.children[0].children[0];
    const spareCheckbox = mmdUserModelList.children[1].children[0];
    assert.equal(activeCheckbox.disabled, true, 'currently bound MMD model must be disabled');
    assert.equal(spareCheckbox.disabled, false);

    spareCheckbox.checked = true;
    spareCheckbox.dispatchEvent({ type: 'change' });
    assert.equal(confirmDeleteMMDBtn.disabled, false);
    assert.equal(confirmDeleteMMDBtn.textContent, '删除选中 (1)');

    fetchCalls.length = 0;
    await modals.deleteSelectedMMDModels();
    const modelDeletes = fetchCalls.filter((c) => c.url === '/api/model/mmd/model' && c.method === 'DELETE');
    assert.equal(modelDeletes.length, 1);
    assert.deepEqual(JSON.parse(modelDeletes[0].body), { url: '/user_mmd/spare.pmx' });
    assert.equal(modelListReloaded, 1);

    await modals.loadMMDUserAnimations();
    const danceCheckbox = mmdUserAnimList.children[0].children[0];
    danceCheckbox.checked = true;
    danceCheckbox.dispatchEvent({ type: 'change' });
    fetchCalls.length = 0;
    await modals.deleteSelectedMMDAnimations();

    const animDeletes = fetchCalls.filter((c) => c.url === '/api/model/mmd/animation' && c.method === 'DELETE');
    assert.equal(animDeletes.length, 1);
    assert.deepEqual(JSON.parse(animDeletes[0].body), { url: '/user_vmd/dance.vmd' });
    assert.equal(stoppedCount, 1);
    assert.ok(resetPlaybackCount >= 1);
    assert.equal(playMmdAnimationBtn.disabled, true);
    assert.equal(animListReloaded, 1);
    assert.ok(statusCalls.length >= 2);

    // A failed refresh cannot prove that an unrelated playing file disappeared.
    refreshStatus = 'failed';
    mmdAnimationSelect.value = '/user_vmd/keep.vmd';
    win.mmdManager.currentAnimationUrl = mmdAnimationSelect.value;
    playMmdAnimationBtn.disabled = false;
    const resetsBeforeFailure = resetPlaybackCount;
    const retryCheckbox = mmdUserAnimList.children[0].children[0];
    retryCheckbox.checked = true;
    retryCheckbox.dispatchEvent({ type: 'change' });
    await modals.deleteSelectedMMDAnimations();
    assert.equal(stoppedCount, 1);
    assert.equal(resetPlaybackCount, resetsBeforeFailure);
    assert.equal(playMmdAnimationBtn.disabled, false);
    assert.equal(statusCalls.at(-1).tone, 'ok');

    // The user closes the dialog and chooses a different motion during DELETE.
    const fetchJson = requestHelper.fetchJson;
    refreshStatus = 'ready';
    let finishDelete;
    requestHelper.fetchJson = (url, opts) => opts?.method === 'DELETE'
        ? new Promise(resolve => { finishDelete = resolve; }) : fetchJson(url, opts);
    const delayedCheckbox = mmdUserAnimList.children[0].children[0];
    delayedCheckbox.checked = true;
    delayedCheckbox.dispatchEvent({ type: 'change' });
    const deleting = modals.deleteSelectedMMDAnimations();
    await new Promise(resolve => setImmediate(resolve));
    modals.hideDeleteMMDAnimationModal();
    mmdAnimationSelect.value = '/user_vmd/new.vmd';
    win.mmdManager.currentAnimationUrl = mmdAnimationSelect.value;
    finishDelete({success:true});
    await deleting;
    assert.equal(mmdAnimationSelect.value, '/user_vmd/new.vmd');
    assert.equal(stoppedCount, 1);
    assert.equal(resetPlaybackCount, resetsBeforeFailure);
    assert.equal(playMmdAnimationBtn.disabled, false);

    requestHelper.fetchJson = async (url, opts) => {
        if (opts?.method === 'DELETE') throw Object.assign(new Error('lost reply'), { writeUnconfirmed: true });
        return fetchJson(url, opts);
    };
    for (const checkbox of [mmdUserModelList.children[1].children[0], mmdUserAnimList.children[0].children[0]]) {
        checkbox.checked = true;
        checkbox.dispatchEvent({ type: 'change' });
    }
    await modals.deleteSelectedMMDModels();
    // The write already completed when a newer upload supersedes this refresh.
    refreshStatus = 'stale';
    mmdAnimationSelect.value = '/user_vmd/dance.vmd';
    const notices = statusCalls.length;
    const resets = resetPlaybackCount;
    let focusCleanup;
    focusCtrl.syncDeleteModalFocusAfterConfirm = modal => { focusCleanup = modal; };
    await modals.deleteSelectedMMDAnimations();
    assert.equal(statusCalls.length, notices + 1);
    assert.equal(mmdAnimationSelect.value, '/user_vmd/new.vmd');
    assert.equal(resetPlaybackCount, resets);
    assert.equal(focusCleanup, deleteMmdAnimModal);
    assert.equal(modelListReloaded, 2);
    assert.equal(animListReloaded, 4);
    for (const status of statusCalls.slice(-2)) {
        assert.equal(status.tone, 'warning');
        assert.match(status.msg, /1.*未确认/);
    }
});

test('mmd delete modal takes every visible string from the locale pack and leaves keys for later language changes', async () => {
    const win = loadSubmodulesInVm();
    const locale = JSON.parse(fs.readFileSync(path.join(PROJECT_ROOT, 'static/locales/ru.json'), 'utf8'));
    const translate = (key, params = {}) => String(key.split('.').reduce((node, part) => node?.[part], locale) ?? key)
        .replace(/\{\{(\w+)\}\}/g, (_, name) => String(params[name] ?? ''));
    const han = /[\u4e00-\u9fff]/;
    const list = createFakeElement('div', { id: 'mmd-user-model-list' });
    const confirmBtn = createFakeElement('button', { id: 'confirm-delete-mmd-btn' });
    const doc = createFakeDocument({ 'mmd-user-model-list': list, 'confirm-delete-mmd-btn': confirmBtn });
    const user = (name) => ({ name, filename: `${name}.pmx`, url: `/user_mmd/${name}.pmx`, location: 'user', size: 2048 });
    let models = [user('active'), user('first'), user('second')];
    const confirms = [];
    const statuses = [];
    const modals = win.createModelManagerMmdDeleteModals({
        document: doc,
        window: win,
        requestHelper: {
            async fetchJson(url, opts = {}) {
                if (url === '/api/model/mmd/models') {
                    if (!models) throw new Error('offline');
                    return { success: true, models };
                }
                return { success: JSON.parse(opts.body).url !== '/user_mmd/second.pmx' };
            },
        },
        showConfirm: async (message, title) => {
            confirms.push(message, title);
            return true;
        },
        showStatus: (message) => statuses.push(message),
        t: (key, fallback, params) => translate(key, params),
        getMmdModelSelect: () => createFakeElement('select', { value: '/user_mmd/active.pmx' }),
    });

    const loading = modals.loadMMDUserModels();
    assert.equal(list.children[0].getAttribute('data-i18n'), 'common.loading');
    assert.equal(list.children[0].textContent, locale.common.loading);
    await loading;

    const [checkbox, , label] = list.children[0].children;
    assert.equal(checkbox.title, locale.live2d.cannotDeleteBoundModel);
    assert.equal(checkbox.getAttribute('data-i18n-title'), 'live2d.cannotDeleteBoundModel');
    assert.equal(label.children[0].textContent, locale.live2d.modelInUse);
    assert.equal(label.children[0].getAttribute('data-i18n'), 'live2d.modelInUse');

    for (const row of list.children.slice(1)) {
        row.children[0].checked = true;
        row.children[0].dispatchEvent({ type: 'change' });
    }
    assert.equal(confirmBtn.textContent, translate('live2d.mmdModel.deleteSelectedCount', { count: 2 }));
    // updatePageTexts rewrites data-i18n nodes on a language change; without the params the count would be lost.
    assert.equal(confirmBtn.getAttribute('data-i18n'), 'live2d.mmdModel.deleteSelectedCount');
    assert.equal(confirmBtn.getAttribute('data-i18n-params'), '{"count":2}');

    await modals.deleteSelectedMMDModels();
    assert.equal(confirmBtn.getAttribute('data-i18n'), 'live2d.mmdModel.deleteSelected');
    assert.equal(confirmBtn.getAttribute('data-i18n-params'), null);
    assert.equal(confirms.length, 2);
    assert.deepEqual(statuses, [translate('live2d.mmdModel.deletePartialSuccess', { count: 1, failed: 1 })]);

    models = [];
    await modals.loadMMDUserModels();
    assert.equal(list.children[0].textContent, locale.live2d.mmdModel.noUserModels);
    models = null;
    await modals.loadMMDUserModels();
    assert.equal(list.children[0].textContent, locale.common.loadFailed);

    for (const text of [...confirms, ...statuses]) assert.doesNotMatch(text, han);
});

// updatePageTexts in static/i18n-i18next.js: rewrite every node that carries data-i18n.
function retranslate(element, translate) {
    const key = element.getAttribute('data-i18n');
    if (key) element.textContent = translate(key, JSON.parse(element.getAttribute('data-i18n-params') || '{}'));
    element.children.forEach((child) => retranslate(child, translate));
}

function localeTranslator(language) {
    const locale = JSON.parse(fs.readFileSync(path.join(PROJECT_ROOT, `static/locales/${language}.json`), 'utf8'));
    return (key, params = {}) => String(key.split('.').reduce((node, part) => node?.[part], locale) ?? key)
        .replace(/\{\{(\w+)\}\}/g, (_, name) => String(params[name] ?? ''));
}

function loadPageBridgeText(win, extra = {}) {
    const source = fs.readFileSync(path.join(MODEL_MANAGER_DIR, 'page-bridge.js'), 'utf8').replace(/\r\n/g, '\n');
    const start = source.indexOf('function modelManagerText(');
    const end = source.indexOf('const MODEL_MANAGER_SETTINGS_WAITING_EVENT', start);
    assert.ok(start > 0 && end > start);
    const context = vm.createContext({ window: win, console, ...extra });
    vm.runInContext(source.slice(start, end), context, { filename: 'page-bridge.js' });
    return context;
}

test('status bar text follows a language change and never returns to the initial template text', () => {
    const win = loadSubmodulesInVm();
    win.setTimeout = setTimeout;
    win.clearTimeout = clearTimeout;
    win.t = localeTranslator('ru');
    const text = createFakeElement('span');
    text.setAttribute('data-i18n', 'live2d.initializing');
    const status = createFakeElement('div');
    status.appendChild(createFakeElement('span', { classes: ['nk-status-dot'] }));
    const doc = createFakeDocument({ status, 'status-text': text });
    win.document = doc;
    const bridge = loadPageBridgeText(win, { document: doc });
    const controls = win.createModelManagerStatusNotifications({
        window: win, document: doc, t: bridge.modelManagerText, getCurrentModelInfo: () => null,
    });
    const switchTo = (language) => {
        win.t = localeTranslator(language);
        retranslate(text, win.t);
        win.loadListeners.localechange();
    };

    controls.showStatus(bridge.modelManagerText('live2d.modelUploaded', '', { name: 'Tama' }), 0);
    assert.equal(text.textContent, localeTranslator('ru')('live2d.modelUploaded', { name: 'Tama' }));
    switchTo('es');
    assert.equal(text.textContent, localeTranslator('es')('live2d.modelUploaded', { name: 'Tama' }));
    assert.equal(text.title, text.textContent);

    // The page bridge writes the same element from outside the factory.
    bridge.setModelManagerStatusText(bridge.modelManagerText('modelManager.requestTimedOut', ''));
    switchTo('pt');
    assert.equal(text.textContent, localeTranslator('pt')('modelManager.requestTimedOut'));

    // The save flow keeps its result while it translates other text, then shows it.
    const saved = bridge.modelManagerText('live2d.modelSettingsSaved', '', { name: 'Tama' });
    bridge.modelManagerText('live2d.partialSaveWarning', '');
    bridge.modelManagerText('live2d.positionSaveFailedSuffix', '');
    controls.showStatus(saved, 0);
    switchTo('ko');
    assert.equal(text.textContent, localeTranslator('ko')('live2d.modelSettingsSaved', { name: 'Tama' }));
    assert.notEqual(text.textContent, saved);
    assert.equal(text.title, text.textContent);

    // Parameters can hold file names and raw errors, so the retranslation must not read them as HTML.
    controls.showStatus(bridge.modelManagerText('live2d.modelUploaded', '', { name: '<img src=x>' }), 0);
    assert.notEqual(text.getAttribute('data-i18n-plain'), null);

    // Text assembled by the caller has no key: it stays as written.
    controls.showStatus('Tama.pmx', 0);
    switchTo('ja');
    assert.equal(text.textContent, 'Tama.pmx');
    assert.equal(text.title, 'Tama.pmx');
    assert.equal(text.getAttribute('data-i18n-params'), null);
});

test('a fatal startup error is shown even when the status and translation scripts did not load', () => {
    const source = fs.readFileSync(path.join(MODEL_MANAGER_DIR, 'page-controller.js'), 'utf8').replace(/\r\n/g, '\n');
    const start = source.indexOf('  } catch (_fatalError) {');
    const end = source.indexOf('\n  }\n});', start);
    assert.ok(start > 0 && end > start);
    const run = (win) => {
        const text = createFakeElement('span', { textContent: 'initializing' });
        text.setAttribute('data-i18n', 'live2d.initializing');
        const status = createFakeElement('div');
        const doc = createFakeDocument({ status, 'status-text': text });
        const context = vm.createContext({ window: win, document: doc, console: { error() {} } });
        vm.runInContext(`try { throw new Error('boom'); \n${source.slice(start, end)}\n}`, context);
        assert.equal(status.dataset.tone, 'error');
        assert.equal(text.title, text.textContent);
        return text;
    };

    const bare = run({});
    assert.match(bare.textContent, /boom/);
    assert.equal(bare.getAttribute('data-i18n'), null);

    const win = loadSubmodulesInVm();
    win.t = localeTranslator('ru');
    win.modelManagerText = loadPageBridgeText(win).modelManagerText;
    const localized = run(win);
    assert.equal(localized.textContent, win.t('modelManager.initFailedStatus', { error: 'boom' }));
    assert.equal(localized.getAttribute('data-i18n'), 'modelManager.initFailedStatus');

    // Startup stopped before the page created its status controls; the tooltip still has to follow.
    win.t = localeTranslator('es');
    win.document = createFakeDocument({ 'status-text': localized });
    retranslate(localized, win.t);
    win.loadListeners.localechange();
    assert.equal(localized.title, win.t('modelManager.initFailedStatus', { error: 'boom' }));
});

test('model file errors are shown from their code, and as sent when the code is unknown', () => {
    const win = { t: localeTranslator('en') };
    const bridge = loadPageBridgeText(win);
    const source = fs.readFileSync(path.join(MODEL_MANAGER_DIR, 'path-request-fullscreen.js'), 'utf8').replace(/\r\n/g, '\n');
    const start = source.indexOf('const describeModelFileError = ');
    const end = source.indexOf('\n};\n', start);
    assert.ok(start > 0 && end > start);
    const describe = vm.runInContext(`${source.slice(start, end)}\n}; describeModelFileError`, bridge);

    const sent = { error: '文件过大，最大允许 500MB', error_code: 'model_file_too_large', error_params: { max_mb: 500 } };
    assert.equal(describe(sent), win.t('modelManager.fileError.too_large', { max_mb: 500 }));
    assert.match(describe(sent), /500/);
    assert.equal(describe({ error: 'raw', error_code: 'model_file_from_a_newer_server' }), 'raw');
    assert.equal(describe({ error: 'raw', error_code: 'workshop_busy' }), 'raw');
    assert.equal(describe({ error: 'raw' }), 'raw');
    assert.equal(describe(undefined), '');
});

test('mmd animation delete modal leaves keys behind so an open dialog follows a language change', async () => {
    const win = loadSubmodulesInVm();
    const translate = localeTranslator('ru');
    const list = createFakeElement('div', { id: 'mmd-user-animation-list' });
    const confirmBtn = createFakeElement('button', { id: 'confirm-delete-mmd-animation-btn' });
    const doc = createFakeDocument({ 'mmd-user-animation-list': list, 'confirm-delete-mmd-animation-btn': confirmBtn });
    let animations = [{ name: 'wave', filename: 'wave.vmd', url: '/user_mmd/animation/wave.vmd', location: 'user', size: 10 }];
    const modals = win.createModelManagerMmdDeleteModals({
        document: doc,
        window: win,
        requestHelper: {
            async fetchJson() {
                if (!animations) throw new Error('offline');
                return { success: true, animations };
            },
        },
        showConfirm: async () => true,
        showStatus() {},
        t: (key, fallback, params) => translate(key, params),
    });
    const spanish = localeTranslator('es');
    const loading = modals.loadMMDUserAnimations();
    retranslate(list, spanish);
    assert.equal(list.children[0].textContent, spanish('common.loading'));
    await loading;
    const checkbox = list.children[0].children[0];
    checkbox.checked = true;
    checkbox.dispatchEvent({ type: 'change' });
    assert.equal(confirmBtn.textContent, translate('live2d.mmdAnimation.deleteSelectedCount', { count: 1 }));
    retranslate(confirmBtn, spanish);
    assert.equal(confirmBtn.textContent, spanish('live2d.mmdAnimation.deleteSelectedCount', { count: 1 }));

    animations = [];
    await modals.loadMMDUserAnimations();
    retranslate(list, spanish);
    assert.equal(list.children[0].textContent, spanish('live2d.mmdAnimation.noUserAnimations'));
    animations = null;
    await modals.loadMMDUserAnimations();
    retranslate(list, spanish);
    assert.equal(list.children[0].textContent, spanish('common.loadFailed'));
});

test('upload progress keeps its locale key until the next message replaces it', () => {
    const source = fs.readFileSync(path.join(MODEL_MANAGER_DIR, 'page-controller.js'), 'utf8').replace(/\r\n/g, '\n');
    const start = source.indexOf('    const setUploadStatusMessage = (');
    const end = source.indexOf('\n    };\n', start);
    assert.ok(start > 0 && end > start);
    const uploadStatus = createFakeElement('div');
    uploadStatus.replaceChildren = () => { uploadStatus.children.length = 0; };
    const setMessage = vm.runInNewContext(`${source.slice(start, end)}\n    }; setUploadStatusMessage`, {
        uploadStatus, window: {}, document: createFakeDocument(),
    });

    setMessage('正在上传模型...', null, 'live2d.uploadingModel');
    assert.equal(uploadStatus.children[0].getAttribute('data-i18n'), 'live2d.uploadingModel');
    setMessage('✗ locked', 'x-circle');
    assert.equal(uploadStatus.children.length, 1);
    assert.equal(uploadStatus.children[0].textContent, 'locked');
    assert.equal(uploadStatus.children[0].getAttribute('data-i18n'), null);

    // 四条「进行中」提示都带键，没有哪条还在直接写文字
    for (const key of ['live2d.uploadingModel', 'live2d.pngtuberUploading', 'live2d.uploadingVRMModel', 'live2d.vrmUpload.detectingOrientation']) {
        assert.ok(source.includes(`null, '${key}');`), key);
    }
    assert.doesNotMatch(source, /uploadStatus\.textContent = t\(/);
});

test('vrm-expression-controls populates expressions and toggles play/stop state with live getters', () => {
    const win = loadSubmodulesInVm();
    const select = createFakeElement('select', { id: 'vrm-expression-select' });
    const selectBtn = createFakeElement('button', { id: 'vrm-expression-select-btn' });
    const dropdown = createFakeElement('div', { id: 'vrm-expression-dropdown' });
    const triggerBtn = createFakeElement('button', { id: 'trigger-vrm-expression-btn', disabled: true });
    const playIcon = createFakeElement('svg', { classes: ['vrm-expression-play-icon'] });
    playIcon.setAttribute('data-nk-icon', 'media-play');
    triggerBtn.appendChild(playIcon);
    // 登记表 NekoIcons.set 的桩：只记下换成了哪个名字
    const fakeNekoIcons = { set(svg, name) { svg.setAttribute('data-nk-icon', name); return svg; } };

    const doc = createFakeDocument({
        'vrm-expression-select': select,
        'vrm-expression-select-btn': selectBtn,
        'vrm-expression-dropdown': dropdown,
        'trigger-vrm-expression-btn': triggerBtn,
    });

    let isPlaying = false;
    const exprCalls = [];
    const vrmManager = {
        expression: {
            autoReturnToNeutral: true,
            getExpressionList: () => ['happy', 'sad'],
            setBaseExpression(name) { exprCalls.push(['set', name]); },
            resetBaseExpression() { exprCalls.push(['reset']); },
        },
    };
    let buttonTextUpdates = 0;

    const controls = win.createModelManagerVrmExpressionControls({
        document: doc,
        vrmExpressionSelect: select,
        vrmExpressionSelectBtn: selectBtn,
        vrmExpressionDropdown: dropdown,
        triggerVrmExpressionBtn: triggerBtn,
        getVrmManager: () => vrmManager,
        getVrmExpressionManager: () => ({ updateButtonText() { buttonTextUpdates += 1; } }),
        getIsVrmExpressionPlaying: () => isPlaying,
        setIsVrmExpressionPlaying: (val) => { isPlaying = val; },
        showStatus: () => {},
        t: (_k, fallback) => fallback,
        NekoIcons: fakeNekoIcons,
    });
    controls.bindEvents();
    controls.loadVRMExpressions();

    assert.equal(select.options.length, 3);
    assert.equal(select.value, '_no_expression_');
    assert.equal(triggerBtn.disabled, true);
    assert.ok(buttonTextUpdates >= 1);

    // Select an expression -> enables play button
    select.value = 'happy';
    select.dispatchEvent({ type: 'change' });
    assert.equal(triggerBtn.disabled, false);

    // Play expression
    triggerBtn.dispatchEvent({ type: 'click' });
    assert.equal(isPlaying, true);
    assert.equal(vrmManager.expression.autoReturnToNeutral, false);
    assert.deepEqual(exprCalls[0], ['set', 'happy']);
    assert.equal(playIcon.getAttribute('data-nk-icon'), 'media-pause');

    // Click again -> stop expression
    triggerBtn.dispatchEvent({ type: 'click' });
    assert.equal(isPlaying, false);
    assert.deepEqual(exprCalls[1], ['reset']);
    assert.equal(playIcon.getAttribute('data-nk-icon'), 'media-play');
});

test('lighting-mmd-controls guards non-VRM lighting apply, preserves popup-ui MMD storage fields, and deduplicates server loads', async () => {
    const win = loadSubmodulesInVm();
    const elements = {
        'ambient-light-slider': createFakeElement('input', { value: '0.5' }),
        'ambient-light-value': createFakeElement('span'),
        'main-light-slider': createFakeElement('input', { value: '1.0' }),
        'main-light-value': createFakeElement('span'),
        'exposure-slider': createFakeElement('input', { value: '1.0' }),
        'exposure-value': createFakeElement('span'),
        'tonemapping-select': createFakeElement('select', { value: '4' }),
        'vrm-outline-width-slider': createFakeElement('input', { value: '1.0' }),
        'vrm-outline-width-value': createFakeElement('span'),
        'mmd-ambient-intensity-slider': createFakeElement('input', { value: '3.5' }),
        'mmd-ambient-intensity-value': createFakeElement('span'),
        'mmd-ambient-color-picker': createFakeElement('input', { value: '#112233' }),
        'mmd-ambient-color-value': createFakeElement('span'),
        'mmd-directional-intensity-slider': createFakeElement('input', { value: '2.2' }),
        'mmd-directional-intensity-value': createFakeElement('span'),
        'mmd-directional-color-picker': createFakeElement('input', { value: '#445566' }),
        'mmd-directional-color-value': createFakeElement('span'),
        'mmd-tonemapping-select': createFakeElement('select', { value: '0' }),
        'mmd-exposure-slider': createFakeElement('input', { value: '1.25' }),
        'mmd-exposure-value': createFakeElement('span'),
        'mmd-outline-toggle': createFakeElement('input', { checked: false }),
    };
    const doc = createFakeDocument(elements);

    const store = new Map([
        ['mmdSettings', JSON.stringify({ physics: true, rendering: { pixelRatio: 2 } })],
    ]);
    const localStorage = {
        getItem: (k) => (store.has(k) ? store.get(k) : null),
        setItem: (k, v) => { store.set(k, String(v)); },
    };

    let currentModelType = 'live3d';
    let currentLive3dSubType = 'mmd';
    let pendingTimers = [];
    let rendered = 0;
    let appliedOutline = null;
    let sharedPromise = null;
    const fetchedUrls = [];

    const vrmManager = {
        ambientLight: { intensity: 0 },
        mainLight: { intensity: 0 },
        fillLight: { intensity: 0 },
        rimLight: { intensity: 0 },
        renderer: {
            toneMapping: 0,
            toneMappingExposure: 1,
            render() { rendered += 1; },
        },
        scene: {},
        camera: {},
        core: { applyOutlineWidth(scale) { appliedOutline = scale; } },
    };

    const controls = win.createModelManagerLightingMmdControls({
        document: doc,
        window: win,
        localStorage,
        setTimeout: (fn, ms) => { pendingTimers.push({ fn, ms }); return pendingTimers.length; },
        requestHelper: {
            async fetchJson(url) {
                fetchedUrls.push(url);
                return {
                    success: true,
                    settings: {
                        lighting: { ambientIntensity: 4.5, ambientColor: '#abcdef' },
                        rendering: { toneMapping: 4, exposure: 1.4, outline: true },
                    },
                };
            },
        },
        getVrmManager: () => vrmManager,
        getCurrentModelType: () => currentModelType,
        getCurrentLive3dSubType: () => currentLive3dSubType,
        getCharacterName: async () => 'TestCat',
        getMmdSettingsLoadPromise: () => sharedPromise,
        setMmdSettingsLoadPromise: (p) => { sharedPromise = p; },
    });

    // Guard: MMD subtype must skip VRM applyLightingValues completely without retry timer
    controls.applyLightingValues({ ambient: 0.9, main: 1.5, exposure: 1.2, toneMapping: 4, outlineWidthScale: 1.5 });
    assert.equal(rendered, 0);
    assert.equal(pendingTimers.length, 0);

    // Switch to VRM subtype: lighting, outline, and render apply immediately
    currentLive3dSubType = 'vrm';
    controls.applyLightingValues({ ambient: 0.9, main: 1.5, exposure: 1.2, toneMapping: 4, outlineWidthScale: 1.5 });
    assert.equal(vrmManager.ambientLight.intensity, 0.9);
    assert.equal(vrmManager.mainLight.intensity, 1.5);
    assert.equal(vrmManager.renderer.toneMappingExposure, 1.2);
    assert.equal(appliedOutline, 1.5);
    assert.equal(rendered, 1);

    // applyMmdSettings preserves popup-ui fields in localStorage
    controls.applyMmdSettings();
    const merged = JSON.parse(localStorage.getItem('mmdSettings'));
    assert.equal(merged.physics, true);
    assert.equal(merged.rendering.pixelRatio, 2);
    assert.equal(merged.lighting.ambientIntensity, 3.5);
    assert.equal(merged.rendering.outline, false);

    // loadMmdSettingsFromServer deduplicates concurrent requests and clears sharedPromise when done
    const p1 = controls.loadMmdSettingsFromServer();
    const p2 = controls.loadMmdSettingsFromServer();
    assert.equal(p1, p2);
    assert.equal(sharedPromise, p1);
    await p1;
    assert.equal(sharedPromise, null);
    assert.deepEqual(fetchedUrls, ['/api/characters/catgirl/TestCat/mmd_settings']);
    assert.equal(elements['mmd-ambient-intensity-slider'].value, 4.5);
    assert.equal(elements['mmd-tonemapping-select'].value, '4');
});

test('all page factories are available before the first asynchronous loading step', () => {
    const source = fs.readFileSync(PAGE_CONTROLLER_PATH, 'utf8');
    const pixiReady = source.indexOf('await window.live2dManager.ensurePIXIReady(');
    const firstSwitch = source.indexOf('await switchModelDisplay(savedModelType, savedSubType);');
    assert.ok(pixiReady > 0 && firstSwitch > pixiReady);
    for (const { exportName } of SUBMODULES) {
        const init = source.indexOf('window.' + exportName + '(');
        assert.ok(init > 0 && init < pixiReady, exportName + ' must be ready before loading starts');
    }
});

function timerWindow() {
    const timers = new Map();
    let sequence = 0;
    return {
        timers,
        setTimeout(callback, delay) {
            timers.set(++sequence, { callback, delay });
            return sequence;
        },
        clearTimeout(id) { timers.delete(id); },
        run() {
            for (const [id, { callback }] of [...timers]) {
                timers.delete(id);
                callback();
            }
        },
    };
}

test('status reset belongs to both the current message and its MMD canvas session', () => {
    const win = timerWindow();
    const text = createFakeElement('span');
    const status = createFakeElement('div');
    status.appendChild(createFakeElement('span', { classes: ['nk-status-dot'] }));
    const doc = createFakeDocument({ status, 'status-text': text });
    const controls = loadSubmodulesInVm().createModelManagerStatusNotifications({
        window: win, document: doc, t: (_k, _f, args) => args.model,
        getCurrentModelInfo: () => ({ name: 'current' }),
    });
    const canvas = createFakeElement('canvas');
    controls.markMMDCanvasLoadingSession(canvas, 1);
    assert.equal(canvas.style.visibility, 'hidden');
    assert.equal(controls.showStatusForMMDLoadingSession(canvas, 1, 'loading', 50), true);
    controls.markMMDCanvasLoadingSession(canvas, 2);
    assert.equal(controls.restoreMMDCanvasForLoadingSession(canvas, 1), false);
    assert.equal(controls.showStatusForMMDLoadingSession(canvas, 1, 'old', 50), false);
    win.run();
    assert.equal(text.textContent, 'loading');
    assert.equal(controls.restoreMMDCanvasForLoadingSession(canvas, 2), true);
    assert.equal(canvas.style.visibility, 'visible');
    controls.showStatus('busy', 50);
    controls.showStatus('failed', 0, 'error');
    assert.equal(status.dataset.tone, 'error');
    win.run();
    assert.equal(text.textContent, 'failed');
    controls.showStatus('notice', 50);
    win.run();
    assert.equal(text.textContent, 'current');
    assert.equal(status.dataset.tone, 'ok');
});

test('idle picker normalizes saved paths and closes the other picker before opening', () => {
    const item = { value: '/idle/1.vrma.gz', checked: false, closest: () => null };
    const header = createFakeElement('button', { classes: ['multiselect-header'] });
    const picker = createFakeElement('div');
    picker.appendChild(header);
    picker.getBoundingClientRect = () => ({ bottom: 480 });
    picker._querySelectorAllOverride = sel => sel.endsWith(':checked') && !item.checked ? [] : [item];
    const other = createFakeElement('div', { classes: ['active', 'open-down'] });
    const document = createFakeDocument({ idle: picker });
    document.querySelectorAll = () => [other, picker];
    const api = loadSubmodulesInVm().createModelManagerIdleAnimationPicker({
        window: { innerHeight: 600 }, document, t: key => key,
        normalizeBundledVrmAnimationUrl: (path, available) => available.has(path + '.gz') ? path + '.gz' : path,
    });
    api.setSelectedIdleAnimations('idle', ['/idle/1.vrma']);
    assert.deepEqual([...api.getSelectedIdleAnimations('idle')], [item.value]);
    assert.equal(header.children[0].textContent, '1.vrma.gz');
    api.toggleIdleMultiselect({ currentTarget: { closest: () => picker }, stopPropagation() {} });
    assert.equal(picker.classList.contains('open-up'), true);
    assert.equal(other.classList.contains('active'), false);
    assert.equal(header.getAttribute('aria-expanded'), 'true');
    api.closeIdleMultiselects();
    assert.equal(header.getAttribute('aria-expanded'), 'false');
});

test('material fade cancellation resolves its waiter and restores the original opacity and blending', async () => {
    const frames = new Map();
    const win = {
        performance: { now: () => 0 },
        requestAnimationFrame(cb) { frames.set(1, cb); return 1; },
        cancelAnimationFrame(id) { frames.delete(id); },
    };
    const mat = { opacity: 0.7, transparent: false };
    const scene = { uuid: 'one', traverse: cb => cb({ material: mat }) };
    const api = loadSubmodulesInVm().createModelManagerIdleMaterialFade({
        window: win, getVrmManager: () => ({ currentModel: { vrm: { scene } } }),
    });
    const faded = api.fadeAlpha('vrm', 0, 150);
    assert.equal(mat.transparent, true);
    frames.get(1)(75);
    assert.equal(mat.opacity, 0.35);
    api.restore('vrm');
    await faded;
    assert.equal(frames.size, 0);
    assert.deepEqual(mat, { opacity: 0.7, transparent: false });
});

function rotationFixture(type) {
    const win = timerWindow();
    const listeners = new Set();
    const mixer = {
        addEventListener: (_event, cb) => listeners.add(cb),
        removeEventListener: (_event, cb) => listeners.delete(cb),
    };
    const played = [];
    const vrm = {
        animation: { vrmaMixer: mixer }, currentModel: {},
        async playVRMAAnimation(url) { played.push(url); return true; },
    };
    win.mmdManager = {
        currentModel: {}, animationModule: { mixer }, async loadAnimation() {},
        playAnimation() { played.push('mmd'); },
    };
    const fade = { async fadeAlpha() {}, restore() {} };
    const state = { idle: false, manual: false, type };
    const api = loadSubmodulesInVm().createModelManagerIdleRotation({
        window: win, getVrmManager: () => vrm, getCurrentModelType: () => 'live3d',
        getCurrentLive3dSubType: () => state.type,
        isVrmAnimationPlaying: () => state.manual, isMmdAnimationPlaying: () => state.manual,
        getMmdIdlePlaying: () => state.idle, setMmdIdlePlaying: value => { state.idle = value; },
        getSelectedIdleAnimations: () => ['a', 'b'], materialFade: fade,
    });
    return { api, win, state, listeners, played, fade, vrm };
}

for (const fail of ['false', 'throw', 'all']) {
    test('VRM idle skips unavailable clips and bounds retries: ' + fail, async () => {
        const { api, vrm, played, listeners } = rotationFixture('vrm');
        vrm.playVRMAAnimation = async url => {
            played.push(url);
            if (fail === 'throw' && played.length === 1) throw Error('missing clip');
            return fail !== 'all' && played.length > 1;
        };
        api.startIdleRotation('vrm', ['a', 'b']);
        await new Promise(setImmediate);
        assert.deepEqual(played.slice().sort(), ['a', 'b']);
        assert.equal(listeners.size, fail === 'all' ? 0 : 1);
        for (const handler of [...listeners]) handler({});
        await new Promise(setImmediate);
        assert.equal(played.length, 2);
        api.stopIdleRotation('vrm');
    });
}

test('choosing an imported VRMA retires pending idle retries before the manual clip loads', async () => {
    const { api, vrm, listeners, played } = rotationFixture('vrm');
    const idle = Promise.withResolvers();
    const manual = Promise.withResolvers();
    vrm.playVRMAAnimation = (url, options) => {
        played.push(url);
        return options.isIdle ? idle.promise : manual.promise;
    };
    api.startIdleRotation('vrm', ['a', 'b']);
    await new Promise(setImmediate);
    const source = fs.readFileSync(PAGE_CONTROLLER_PATH, 'utf8');
    const ctx = { vrmManager: vrm, vrmMotionCatalogPlayer: null, stopIdleRotation: api.stopIdleRotation,
        ModelPathHelper: { vrmToUrl: url => url }, showStatus() {}, t: key => key };
    vm.runInNewContext(source.slice(source.indexOf('async function playSelectedVrmAnimationOption('),
        source.indexOf('// VRM动作选择按钮点击事件')), ctx);
    const pending = ctx.playSelectedVrmAnimationOption({ getAttribute: () => null, value: 'manual.vrma' });
    idle.resolve(false);
    await new Promise(setImmediate);
    manual.resolve(true);
    assert.equal(await pending, true);
    assert.equal(listeners.size, 0);
    assert.deepEqual(played.slice(1), ['manual.vrma']);
});

for (const stale of [false,true]) {
    test('failed imported VRMA resumes idle only while current, stale='+stale, async () => {
        const { api, vrm, played } = rotationFixture('vrm');
        const manual = Promise.withResolvers();
        vrm.playVRMAAnimation = (url, options) => {
            played.push(url);
            return options.isIdle ? true : manual.promise;
        };
        const source = fs.readFileSync(PAGE_CONTROLLER_PATH, 'utf8');
        const ctx = { vrmManager:vrm, vrmMotionCatalogPlayer:null, vrmAnimationPlaybackRequestId:1,
            currentModelType:'live3d', currentLive3dSubType:'vrm', isVrmAnimationPlaying:false,
            getSelectedIdleAnimations:()=>['a','bad'],isSupportedVrmIdlePath:url=>url==='a',
            stopIdleRotation:api.stopIdleRotation,startIdleRotation:api.startIdleRotation,
            ModelPathHelper:{vrmToUrl:url=>url} };
        vm.runInNewContext(source.slice(source.indexOf('async function playSelectedVrmAnimationOption('),
            source.indexOf('// VRM动作选择按钮点击事件')),ctx);
        const pending=ctx.playSelectedVrmAnimationOption({getAttribute:()=>null,value:'missing.vrma'},1);
        if (stale) ctx.vrmAnimationPlaybackRequestId++;
        manual.resolve(false);
        await assert.rejects(pending,/did not start/);
        await new Promise(setImmediate);
        assert.deepEqual(played,stale?['missing.vrma']:['missing.vrma','a']);
        api.stopIdleRotation('vrm');
    });
}

test('clearing the VRM idle list invalidates a clip still loading', async () => {
    const { api, vrm, listeners } = rotationFixture('vrm');
    const pending = Promise.withResolvers();
    let shouldStart;
    vrm.playVRMAAnimation = (_, options) => {
        shouldStart = options.shouldStart;
        return pending.promise;
    };
    api.startIdleRotation('vrm', ['a', 'b']);
    await new Promise(setImmediate);
    assert.equal(shouldStart(), true);
    api.stopIdleRotation('vrm');
    assert.equal(shouldStart(), false);
    pending.resolve(false);
    await new Promise(setImmediate);
    assert.equal(listeners.size, 0);
});

for (const type of ['vrm', 'mmd']) {
    test(type + ' idle playback keeps a single loop listener and clears its fallback timer on stop', async () => {
        const { api, win, listeners, played } = rotationFixture(type);
        api.startIdleRotation(type, ['a', 'b']);
        await new Promise(setImmediate);
        assert.equal(played.length, 1);
        assert.equal(listeners.size, 1);
        assert.equal([...win.timers.values()].filter(timer => timer.delay === 20000).length, 1);
        api.stopIdleRotation(type);
        assert.equal(listeners.size, 0);
        assert.equal(win.timers.size, 0);
    });

    test(type + ' retired idle work cannot start playback or reattach a listener after stop', async () => {
        const { api, win, listeners, played, fade } = rotationFixture(type);
        let complete;
        const blocked = () => new Promise(resolve => { complete = resolve; });
        if (type === 'mmd') win.mmdManager.loadAnimation = blocked;
        else fade.fadeAlpha = blocked;
        api.startIdleRotation(type, ['a']);
        api.stopIdleRotation(type);
        complete();
        await new Promise(setImmediate);
        assert.deepEqual(played, []);
        assert.equal(listeners.size, 0);
        assert.equal(win.timers.size, 0);
    });
}

test('retiring a VRM playback promise leaves the next fade and listener untouched', async () => {
    const { api, vrm, listeners, fade, win } = rotationFixture('vrm');
    let firstStarted;
    let finish;
    const started = new Promise(resolve => { firstStarted = resolve; });
    vrm.playVRMAAnimation = async url => {
        if (url === 'a') {
            firstStarted();
            return new Promise(resolve => { finish = resolve; });
        }
        return true;
    };
    const alphas = [];
    fade.fadeAlpha = async (_type, alpha) => { alphas.push(alpha); };
    api.startIdleRotation('vrm', ['a']);
    await started;
    api.startIdleRotation('vrm', ['b']);
    await new Promise(setImmediate);
    assert.equal(listeners.size, 1);
    assert.deepEqual(alphas, [0, 0, 1]);
    finish(true);
    await new Promise(setImmediate);
    assert.equal(listeners.size, 1);
    assert.deepEqual(alphas, [0, 0, 1]);
    assert.equal(win.timers.size, 1);
    api.stopIdleRotation('vrm');
    assert.equal(listeners.size, 0);
    assert.equal(win.timers.size, 0);
});

test('replacing the current MMD model invalidates its pending animation', async () => {
    const { api, win, played, state, listeners } = rotationFixture('mmd');
    let finish;
    win.mmdManager.loadAnimation = () => new Promise(resolve => { finish = resolve; });
    api.startIdleRotation('mmd', ['a']);
    win.mmdManager.currentModel = {};
    finish();
    await new Promise(setImmediate);
    assert.deepEqual(played, []);
    assert.equal(state.idle, false);
    assert.equal(listeners.size, 0);
    assert.equal(win.timers.size, 0);
});
