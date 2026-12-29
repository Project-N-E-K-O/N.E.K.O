const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const { readMigratedPartSource } = require('../../static/app-part-test-utils.cjs');
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');
const { runMigratedPartInContext } = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));
const APP_CHARACTER_SOURCE = flatDomainScript('static/app/app-character.js');
function mountGuideRelay(target, parts) {
    const relayMod = runMigratedPartInContext(
        'static/app/app-interpage/guide-message-relay.js',
        target.ctx,
        { repoRoot: ROOT }
    );
    relayMod.initGuideMessageRelay(parts);
    parts.nekoBroadcastChannel.onmessage = parts.handleNekoBroadcastMessage;
    if (target.win) {
        target.win.appInterpage = target.win.appInterpage || {};
        target.win.appInterpage.nekoBroadcastChannel = parts.nekoBroadcastChannel;
    }
    return parts;
}
const CARD_FORM_SOURCE = fs.readFileSync(path.join(ROOT, 'static/js/character_card_manager/card-form-and-actions.js'), 'utf8');
const CARD_LIST_SOURCE = fs.readFileSync(path.join(ROOT, 'static/js/character_card_manager/card-list-and-panel.js'), 'utf8');
const CARD_DATA_SOURCE = fs.readFileSync(path.join(ROOT, 'static/js/character_card_manager/character-data-and-transfer.js'), 'utf8');

function createClassList(initial = []) {
    const set = new Set(initial);
    return {
        add(...names) { names.forEach(n => set.add(n)); },
        remove(...names) { names.forEach(n => set.delete(n)); },
        contains(name) { return set.has(name); },
        toggle(name, force) {
            const next = force === undefined ? !set.has(name) : !!force;
            if (next) set.add(name);
            else set.delete(name);
            return next;
        },
        toString() { return Array.from(set).join(' '); },
    };
}

function createFakeElement(tag = 'div', id = '') {
    const attrs = new Map();
    const styleProps = new Map();
    const el = {
        tagName: String(tag).toUpperCase(),
        id,
        className: '',
        classList: createClassList(),
        dataset: {},
        style: {
            setProperty(k, v) { styleProps.set(k, v); this[k] = v; },
            removeProperty(k) { styleProps.delete(k); delete this[k]; },
            getPropertyValue(k) { return styleProps.get(k) || ''; },
        },
        children: [],
        childNodes: [],
        textContent: '',
        innerHTML: '',
        disabled: false,
        title: '',
        onclick: null,
        appendChild(child) {
            this.children.push(child);
            this.childNodes.push(child);
            child.parentNode = this;
            return child;
        },
        insertBefore(child, ref) {
            const idx = this.children.indexOf(ref);
            if (idx >= 0) {
                this.children.splice(idx, 0, child);
                this.childNodes.splice(idx, 0, child);
            } else {
                this.appendChild(child);
            }
            child.parentNode = this;
            return child;
        },
        remove() {
            if (!this.parentNode) return;
            const p = this.parentNode;
            p.children = p.children.filter(c => c !== this);
            p.childNodes = p.childNodes.filter(c => c !== this);
            this.parentNode = null;
        },
        removeAttribute(name) { attrs.delete(name); },
        setAttribute(name, val) { attrs.set(name, String(val)); },
        getAttribute(name) { return attrs.get(name) ?? null; },
        addEventListener() {},
        removeEventListener() {},
        querySelector(sel) {
            if (sel === '.card-panel-actions .switch-btn' || sel === '.switch-btn') {
                return findFirst(this, n => n.className.includes('switch-btn'));
            }
            if (sel === '.card-panel-actions .delete-btn' || sel === '.delete-btn') {
                return findFirst(this, n => n.className.includes('delete-btn'));
            }
            if (sel.startsWith('#')) {
                const targetId = sel.slice(1);
                return findFirst(this, n => n.id === targetId);
            }
            return null;
        },
        querySelectorAll(sel) {
            const results = [];
            const parts = sel.split(',').map(s => s.trim());
            const walk = node => {
                for (const child of node.children || []) {
                    const matched = parts.some(part => {
                        if (part.startsWith('.')) return child.className.split(/\s+/).includes(part.slice(1));
                        if (part.startsWith('#')) return child.id === part.slice(1);
                        return false;
                    });
                    if (matched) results.push(child);
                    walk(child);
                }
            };
            walk(this);
            return results;
        },
    };
    return el;
}

function findFirst(root, predicate) {
    for (const child of root.children || []) {
        if (predicate(child)) return child;
        const nested = findFirst(child, predicate);
        if (nested) return nested;
    }
    return null;
}

function createFakeBroadcastBus() {
    const channels = new Map();
    class FakeBroadcastChannel {
        constructor(name) {
            this.name = name;
            this.onmessage = null;
            this._listeners = [];
            if (!channels.has(name)) channels.set(name, new Set());
            channels.get(name).add(this);
        }
        addEventListener(type, fn) {
            if (type === 'message') this._listeners.push(fn);
        }
        removeEventListener(type, fn) {
            if (type === 'message') this._listeners = this._listeners.filter(x => x !== fn);
        }
        postMessage(data) {
            const peers = channels.get(this.name);
            if (!peers) return;
            const cloned = JSON.parse(JSON.stringify(data));
            for (const peer of peers) {
                if (peer === this) continue;
                const ev = { data: cloned };
                if (typeof peer.onmessage === 'function') peer.onmessage(ev);
                for (const fn of peer._listeners.slice()) fn(ev);
            }
        }
        close() {
            channels.get(this.name)?.delete(this);
        }
    }
    return FakeBroadcastChannel;
}

function createSwitchHarness(opts = {}) {
    const elements = new Map();
    const ensureEl = (id, tag = 'div') => {
        if (!elements.has(id)) elements.set(id, createFakeElement(tag, id));
        return elements.get(id);
    };
    const chatLegacy = ensureEl('chatContainer');
    const chatComposer = ensureEl('chat-container');
    chatComposer.classList.add('minimized');
    const textInputArea = ensureEl('text-input-area');
    textInputArea.classList.add('hidden');
    const doc = {
        title: `${opts.initialName || 'CatA'} Terminal - Project N.E.K.O.`,
        getElementById(id) { return elements.get(id) || null; },
        querySelectorAll() { return []; },
        createElement(tag) { return createFakeElement(tag); },
        addEventListener() {},
        removeEventListener() {},
    };

    const sockets = [];
    const oldSocket = {
        name: opts.initialName || 'CatA',
        url: `ws://127.0.0.1:48911/ws/${encodeURIComponent(opts.initialName || 'CatA')}`,
        readyState: 1,
        closed: false,
        close() { this.closed = true; this.readyState = 3; },
    };
    sockets.push(oldSocket);

    const appState = {
        isSwitchingCatgirl: false,
        _currentSwitchAttemptId: null,
        _switchAttemptCounter: 0,
        socket: opts.initialSocket === undefined ? oldSocket : opts.initialSocket,
        heartbeatInterval: null,
        autoReconnectTimeoutId: null,
        incomingAudioEpoch: 0,
        incomingAudioBlobQueue: [],
        pendingAudioChunkMetaQueue: [],
        isRecording: false,
        isTextSessionActive: false,
    };

    const scheduledTimers = [];
    let nextTimerId = 1;
    const toasts = [];
    const achievements = [];
    const composerCalls = [];
    const avatarCalls = [];
    const agentResets = [];
    let reactMessages = (opts.initialMessages || [
        { id: 'old-1', role: 'assistant', text: 'from CatA' },
    ]).slice();

    const win = {
        document: doc,
        location: { pathname: opts.pathname || '/' },
        appState,
        lanlan_config: Object.assign(
            { lanlan_name: opts.initialName || 'CatA', model_type: opts.initialModelType || 'live2d', live3d_sub_type: opts.initialSubType || '', switch_revision: 1 },
            opts.characterConfig || {}
        ),
        invalidatePendingMusicSearch() {},
        showStatusToast(msg, ms) { toasts.push({ msg, ms }); },
        clearAudioQueue: async () => {
            if (opts.onClearAudioQueue) return opts.onClearAudioQueue();
        },
        connectWebSocket() {
            if (opts.onConnectWebSocket) return opts.onConnectWebSocket(appState, sockets);
            const name = win.lanlan_config.lanlan_name;
            const s = {
                name,
                url: `ws://127.0.0.1:48911/ws/${encodeURIComponent(name)}`,
                readyState: 1,
                closed: false,
                close() { this.closed = true; this.readyState = 3; },
            };
            sockets.push(s);
            appState.socket = s;
            return s;
        },
        syncVoiceChatComposerHidden(hidden) { composerCalls.push(hidden); },
        resetAgentUiForCharacterSwitch: async (name) => { agentResets.push(name); },
        unlockAchievement: async (id) => { achievements.push(id); },
        appChatAvatarState: {
            beginCharacterSwitch(id) { avatarCalls.push(['begin', id]); },
            commitCharacterSwitch(id, info) { avatarCalls.push(['commit', id, info]); },
            rollbackCharacterSwitch(id) { avatarCalls.push(['rollback', id]); },
        },
        appChatAvatar: {
            onCharacterScopeCommitted(name, rev) { avatarCalls.push(['scope', name, rev]); },
            resumeRestoredOwnerAvatar() { avatarCalls.push(['resumeOwner']); },
            resumeRestoredFollowerAvatar() { avatarCalls.push(['resumeFollower']); },
        },
        reactChatWindowHost: {
            getState: () => ({ messages: reactMessages.slice() }),
            clearMessages: () => { reactMessages = []; },
            setMessages: (msgs) => { reactMessages = msgs.slice(); },
            appendMessage: (msg) => { reactMessages.push(msg); },
            setGoodbyeComposerHidden() {},
        },
        _resetReactChatSwitchState() {},
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent() { return true; },
        innerWidth: 1280,
    };
    win.window = win;

    const ctx = vm.createContext({
        window: win,
        document: doc,
        location: win.location,
        fetch: opts.fetchImpl || (async () => ({ ok: true, json: async () => ({ success: true }) })),
        WebSocket: { CONNECTING: 0, OPEN: 1, CLOSING: 2, CLOSED: 3 },
        Event: class { constructor(type) { this.type = type; } },
        CustomEvent: class { constructor(type, o = {}) { this.type = type; this.detail = o.detail; } },
        BroadcastChannel: opts.BroadcastChannel,
        console: { log() {}, info() {}, warn() {}, error() {} },
        setTimeout(fn, ms) {
            const id = nextTimerId++;
            if (ms === 100) {
                queueMicrotask(fn);
                return id;
            }
            scheduledTimers.push({ id, fn, ms, cleared: false });
            return id;
        },
        clearTimeout(id) {
            const t = scheduledTimers.find(x => x.id === id);
            if (t) t.cleared = true;
        },
        clearInterval() {},
        cancelAnimationFrame() {},
        encodeURIComponent,
        decodeURIComponent,
    });

    vm.runInContext(APP_CHARACTER_SOURCE, ctx);

    return {
        win,
        ctx,
        doc,
        appState,
        sockets,
        oldSocket,
        chatLegacy,
        chatComposer,
        textInputArea,
        scheduledTimers,
        toasts,
        achievements,
        composerCalls,
        avatarCalls,
        agentResets,
        getReactMessages: () => reactMessages,
        ensureEl,
    };
}

for (const outcome of ['success', 'failure', 'watchdog']) {
    test(`studio follows the live character socket through switch ${outcome}`, async () => {
        const audio = Promise.withResolvers();
        const h = createSwitchHarness({
            pathname: '/chat',
            onClearAudioQueue: () => audio.promise,
            fetchImpl: async () => ({ ok: true, json: async () => ({ 猫娘: { CatB: { model_type: 'live2d' } } }) }),
        });
        const { win, appState, oldSocket } = h;
        const requests = [];
        oldSocket.send = raw => requests.push(JSON.parse(raw));
        h.doc.documentElement = { getAttribute: key => key === 'data-neko-role-runtime' ? '1' : null };
        const { createLifeSurface } = runMigratedPartInContext('frontend/app-shell/src/websocket/life-surface.ts', h.ctx);
        win.appWebSocket = {};
        const studio = createLifeSurface({ window: win, S: appState, mod: win.appWebSocket }, () => win.lanlan_config.lanlan_name);
        const old = { lanlan_name: 'CatA', revision: 'old', mode: 'leisure', discover: true,
            work: { key: 'cover', title: 'Old cover', complete: true } };
        studio.receive(old, oldSocket);
        assert.equal(win.__nekoLifeSurface, old);

        const switching = win.handleCatgirlSwitch('CatB', 'CatA');
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(appState.socket, null);
        assert.equal(h.getReactMessages().length, 0);
        assert.equal(win.__nekoLifeSurface, null, 'clear before audio cleanup finishes');
        studio.receive(old, oldSocket);
        assert.equal(win.__nekoLifeSurface, null, 'late delivery from detached socket');
        if (outcome === 'watchdog') h.scheduledTimers.find(t => t.ms === 45000 && !t.cleared).fn();
        if (outcome === 'failure') audio.reject(new Error('audio cleanup failed'));
        else audio.resolve();
        await switching;
        assert.equal(win.__nekoLifeSurface, null);
        const committed = outcome === 'success';
        assert.equal(appState.socket === oldSocket, !committed);
        assert.deepEqual(requests, committed ? [] : [{ action: 'life_surface', op: 'sync' }]);
        const fresh = { ...old, revision: 'fresh', lanlan_name: committed ? 'CatB' : 'CatA', discover: false };
        studio.receive(fresh, appState.socket);
        if (committed) studio.receive(old, oldSocket);
        assert.equal(win.__nekoLifeSurface, fresh, 'old discovery does not carry over');
        assert.equal(win.appWebSocket.sendLifeAction(old, { op: 'show_work' }), false);
        if (!committed) {
            assert.equal(win.appWebSocket.sendLifeAction(fresh, { op: 'show_work' }), true);
            assert.deepEqual(requests.at(-1), { action: 'life_surface', op: 'show_work', revision: 'fresh' });
        }
    });
}

for (const phases of [['ending'], ['ended'], ['ending', 'ended']]) {
    test(`studio recovers after a visit returns input during switch preflight (${phases.join(', ')})`, async () => {
        const profiles = Promise.withResolvers();
        const h = createSwitchHarness({ pathname: '/chat', fetchImpl: () => profiles.promise });
        const { win, appState, oldSocket } = h;
        const requests = [];
        oldSocket.send = raw => requests.push(JSON.parse(raw));
        h.doc.documentElement = { getAttribute: key => key === 'data-neko-role-runtime' ? '1' : null };
        const listeners = new Map();
        win.addEventListener = (type, fn) => listeners.set(type, fn);
        win.dispatchEvent = event => listeners.get(event.type)?.(event);
        const { createLifeSurface } = runMigratedPartInContext('frontend/app-shell/src/websocket/life-surface.ts', h.ctx);
        const { createVisitAndSettingsHandlers } = runMigratedPartInContext('frontend/app-shell/src/websocket/handlers/visit-and-settings.ts', h.ctx);
        const services = { window: win, S: appState, mod: {}, assistant: {}, visit: { _isVisitChatFollowerWindow: () => true } };
        win.appWebSocket = services.mod;
        services.life = createLifeSurface(services, () => win.lanlan_config.lanlan_name);
        const handlers = createVisitAndSettingsHandlers(services);
        const handback = action => handlers.visit_state_change({ type: 'visit_state_change', action, visit_id: 'one' }, oldSocket);

        const switching = win.handleCatgirlSwitch('CatB', 'CatA');
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(appState.socket, oldSocket);
        assert.equal(appState.isSwitchingCatgirl, true);
        for (const phase of phases) handback(phase);
        assert.deepEqual(requests, []);
        profiles.reject(new Error('role unavailable'));
        assert.equal(await switching, false);
        assert.equal(appState.socket, oldSocket);
        assert.deepEqual(requests, [{ action: 'life_surface', op: 'sync' }]);
        handback('ended');
        assert.equal(requests.length, 1);
    });
}

function bindLocalWindow(h, search, enabled = true) {
    h.doc.documentElement = {dataset: enabled ? {nekoRoleRuntime: '1'} : {}};
    const index = fs.readFileSync(path.join(ROOT, 'static/js/index.js'), 'utf8');
    const end = index.indexOf('function pageNeedsModelSnapshotSettlement()');
    assert.ok(end > 0);
    h.win.location.search = search;
    h.ctx.URLSearchParams = URLSearchParams;
    vm.runInContext(index.slice(0, end), h.ctx);
    return h.win.nekoWindowRole;
}

test('window role opens a pinned card without switching the default in either layout', () => {
    const opened = [], switched = [];
    const window = { open: url => opened.push(url), document: {documentElement: {dataset: {}}} };
    const ctx = vm.createContext({
        window, URLSearchParams, document: { createElement: createFakeElement },
        workshopSwitchCatgirl: name => switched.push(name),
    });
    const start = CARD_LIST_SOURCE.indexOf('function appendPinnedCharacterWindowButton(');
    vm.runInContext(CARD_LIST_SOURCE.slice(start, CARD_LIST_SOURCE.indexOf('let _catgirlPanelOpen', start)), ctx);
    const initial = createFakeElement();
    ctx.renderCharaCardsGrid(initial, [{ name: 'A', originalName: 'A' }], 'A', []);
    assert.equal(initial.querySelectorAll('.open-window-btn').length, 0);
    window.document.documentElement.dataset.nekoRoleRuntime = '1';
    const name = '猫 + A&B#%2B';
    for (const render of [ctx.renderCharaCardsGrid, ctx.renderCharaCardsList]) {
        const root = createFakeElement();
        render(root, [
            { name: 'A', originalName: 'A', rawData: { _reserved: { character_uid: 'a'.repeat(32) } } },
            { name: 'Alias', originalName: name, rawData: { _reserved: { character_uid: 'b'.repeat(32) } } },
            { name: 'A' }, { name },
        ], 'A', []);
        const buttons = root.querySelectorAll('.open-window-btn');
        assert.equal(buttons.length, 2);
        for (const button of buttons) button.onclick({ stopPropagation() {} });
        assert.deepEqual(opened.splice(0), ['A', name].map(role =>
            '/?' + new URLSearchParams({ lanlan_name: role, pin_role: '1', character_uid: (role === 'A' ? 'a' : 'b').repeat(32) })));
        assert.deepEqual(switched, []);
        // The grid leaves the current card without the buttons it cannot use; the list still shows a disabled one.
        const switches = root.querySelectorAll('.switch-btn');
        const usable = switches.filter(button => !button.disabled);
        assert.equal(switches.length, render === ctx.renderCharaCardsGrid ? 3 : 4);
        for (const disabled of switches.filter(button => button.disabled)) {
            disabled.onclick({ stopPropagation() {} });
        }
        assert.deepEqual(switched, [], 'neither file can switch the saved card, even on a dispatched click');
        assert.equal(usable.length, 1);
        usable[0].onclick({ stopPropagation() {} });
        assert.deepEqual(switched.splice(0), [name]);
    }
});

test('the card grid leads with the current character and gives it a switch button only while a failed switch can be retried', () => {
    const switched = [];
    let retryable = '';
    const ctx = vm.createContext({
        window: { document: {documentElement: {dataset: {}}} }, document: { createElement: createFakeElement },
        workshopSwitchCatgirl: name => switched.push(name), isCatgirlSwitchRetryable: name => name === retryable,
    });
    const start = CARD_LIST_SOURCE.indexOf('function appendPinnedCharacterWindowButton(');
    vm.runInContext(CARD_LIST_SOURCE.slice(start, CARD_LIST_SOURCE.indexOf('let _catgirlPanelOpen', start)), ctx);
    const render = () => {
        const root = createFakeElement();
        ctx.renderCharaCardsGrid(root, ['A', 'B', 'C'].map(name => ({ name, originalName: name })), 'B', []);
        return root;
    };
    const names = root => root.querySelectorAll('.card-name').map(node => node.textContent);
    assert.deepEqual(names(render()), ['B', 'A', 'C']);
    assert.equal(render().querySelectorAll('.card-crown').length, 1);
    assert.equal(render().querySelectorAll('.card-frame').length, 3);

    const lead = root => root.querySelectorAll('.chara-card-item')[0];
    assert.equal(lead(render()).querySelectorAll('.card-action-btn').length, 0);
    retryable = 'B';
    const buttons = lead(render()).querySelectorAll('.card-action-btn');
    assert.equal(buttons.length, 1, 'retry only: the character in use cannot be deleted');
    assert.equal(buttons[0].disabled, false);
    buttons[0].onclick({ stopPropagation() {} });
    assert.deepEqual(switched, ['B']);

    for (const target of ['B', '']) {
        retryable = target;
        const list = createFakeElement();
        ctx.renderCharaCardsList(list, ['A', 'B'].map(name => ({ name, originalName: name })), 'B', []);
        assert.deepEqual(list.querySelectorAll('.list-name').map(node => node.textContent), ['A', 'B'], 'the list keeps its own order');
        assert.equal(list.querySelectorAll('.switch-btn')[1].disabled, target !== 'B', 'the list button comes alive for a retry too');
    }
});

test('window role follows the default unless a named window explicitly pins it', () => {
    for (const [pathname, search, expected] of [
        ['/', '?lanlan_name=A', ''],
        ['/A', '', ''],
        ['/chat', '?pin_role=1', ''],
        ['/chat_full', '?lanlan_name=&pin_role=1', ''],
        ['/chat', '?lanlan_name=A&pin_role=0', ''],
        ['/A', '?pin_role=1', 'A'],
        ['/A', '?lanlan_name=B&pin_role=1', 'B'],
        ['/chat_full', '?lanlan_name=%E7%8C%AB&pin_role=1', '猫'],
    ]) {
        const h = createSwitchHarness({pathname});
        const role = bindLocalWindow(h, search);
        assert.equal(role.pinnedName, expected);
        assert.equal(role.accepts('C'), !expected);
        assert.equal(role.accepts(expected || 'A'), true);
    }
});

for (const [label, pathname, search, name, pinned] of [
    ['encoded separators', '/chat', '?pin_role=1&lanlan_name=猫+%2B+A%26B%23%252B', '猫 + A&B#%2B', true],
    ['unpinned preview', '/chat_full', '?lanlan_name=猫%2B+猫', '猫+ 猫', false],
    ['blank query', '/chat', '?pin_role=1&lanlan_name=+%E3%80%80', '', false],
    ['padded query', '/chat_full', '?pin_role=1&lanlan_name=+猫+咪+', '猫 咪', true],
    ['padded path', '/%20猫+咪%20', '?pin_role=1', '猫+咪', true],
]) {
    test(`window role keeps display and binding consistent for ${label}`, () => {
        const h = createSwitchHarness({pathname});
        const role = bindLocalWindow(h, search);
        assert.equal(role.pinnedName, pinned ? name : '');
        assert.equal(role.accepts('C'), !pinned);
        assert.equal(h.ctx.explicitPageCharacterName(), name);
    });
}

test('window role keeps root page titles distinct across default and language changes', async () => {
    const i18n = fs.readFileSync(path.join(ROOT, 'static/i18n-i18next.js'), 'utf8');
    const update = i18n.slice(i18n.indexOf('function updatePageTexts()'), i18n.indexOf('function updateLive2DDynamicTexts()'));
    const titles = [];
    for (const name of ['A', 'B', '']) {
        const h = createSwitchHarness({initialName: name || 'C', pathname: '/'});
        const title = createFakeElement('title');
        title.setAttribute('data-i18n', 'app.title');
        title.hasAttribute = key => title.getAttribute(key) !== null;
        h.doc.querySelectorAll = selector => selector === '[data-i18n]' && title.hasAttribute('data-i18n') ? [title] : [];
        h.doc.querySelector = selector => selector === 'title[data-i18n="app.title"]' ? title : null;
        bindLocalWindow(h, name ? '?pin_role=1&lanlan_name=' + name : '');
        if (name) assert.equal(await h.win.handleCatgirlSwitch('C', name, {switchRevision: 18}), false);
        h.ctx.i18next = {isInitialized: true, hasResourceBundle: () => true, t: () => 'Proyecto N.E.K.O.'};
        h.ctx.resolveProviderName = () => {};
        vm.runInContext(update + '\nupdatePageTexts();', h.ctx);
        titles.push(h.doc.title);
    }
    assert.deepEqual(titles, ['A Terminal - Project N.E.K.O.', 'B Terminal - Project N.E.K.O.', 'Proyecto N.E.K.O.']);
});

test('window role keeps two independent chats intact when the default changes', async () => {
    const chats = ['A', 'B'].map((name, i) => {
        const initialMessages = [{id: name, role: 'assistant', text: 'local ' + name}];
        const h = createSwitchHarness({initialName: name, initialMessages, pathname: i ? '/chat_full' : '/chat'});
        const role = bindLocalWindow(h, '?pin_role=1&lanlan_name=' + name);
        return {h, name, role, initialMessages};
    });
    for (const next of ['C', 'D']) {
        await Promise.all(chats.map(async ({h, name, role, initialMessages}) => {
            const before = {...h.win.lanlan_config};
            const changed = await h.win.handleCatgirlSwitch(next, name, {switchRevision: 18});
            assert.equal(changed, false);
            assert.equal(role.pinnedName, name);
            assert.deepEqual(h.win.lanlan_config, before);
            assert.equal(h.appState._switchAttemptCounter, 0);
            assert.ok(!h.appState._pendingCatgirlSwitch);
            assert.deepEqual(h.getReactMessages(), initialMessages);
            assert.equal(h.agentResets.length, 0);
            assert.equal(h.scheduledTimers.length, 0);
        }));
    }
});


test('window role reopens a named chat without borrowing the new default', async () => {
    const query = '?pin_role=1&lanlan_name=B';
    const opened = createSwitchHarness({initialName: 'B', pathname: '/chat_full'});
    const first = bindLocalWindow(opened, query);
    assert.equal(await opened.win.handleCatgirlSwitch('C', 'B', {switchRevision: 19}), false);
    const reopened = createSwitchHarness({initialName: 'B', pathname: '/chat_full'});
    const again = bindLocalWindow(reopened, query);
    assert.notEqual(first, again);
    assert.equal(again.pinnedName, 'B');
    assert.equal(again.accepts('B'), true);
    assert.equal(await reopened.win.handleCatgirlSwitch('C', 'B', {switchRevision: 20}), false);
    assert.equal(reopened.appState._switchAttemptCounter, 0);
});


function pinnedRenameWindow(pathname, revision, scenario) {
    const uid = 'a'.repeat(32);
    const profiles = { CatB: { model_type: 'live2d', _reserved: { character_uid: scenario === 'replacement' ? 'c'.repeat(32) : uid } } };
    const BroadcastChannel = createFakeBroadcastBus();
    const h = createSwitchHarness({
        pathname, initialName: 'CatA', BroadcastChannel, characterConfig: { switch_revision: revision ? 1 : 0 },
        fetchImpl: async () => ({
            ok: true, json: async () => ({
                '猫娘': profiles,
                success: true, model_info: { path: '/static/live2d/CatB/CatB.model3.json' },
            }),
        }),
    });
    const role = bindLocalWindow(h, (pathname === '/CatA' ? '?pin_role=1&layout=custom' : '?pin_role=1&lanlan_name=CatA&layout=custom')
        + '&character_uid=' + uid);
    h.win.appChatAvatarState.getIdentity = () => h.appState.isSwitchingCatgirl
        ? null : { name: h.win.lanlan_config.lanlan_name, uid };
    h.win.location.hash = '#keep';
    const urls = [];
    h.win.history = { state: 41, replaceState(state, _, url) { assert.equal(state, 41); urls.push(url); } };
    h.win.live2dManager = {
        clearEmotion() {}, setModelVisible() {}, initPIXI: async () => {}, loadUserPreferences: async () => [],
        getCurrentModel() { return this.currentModel; }, removeModel: async () => {},
        loadModel: async function () {
            if (scenario === 'rollforward') throw new Error('avatar not available');
            return this.currentModel = { name: 'CatB' };
        },
        pixi_app: { renderer: {}, ticker: { started: true, stop() {}, start() {}, update() {} } },
    };
    const seen = new Set();
    const parts = {
        isIcebreakerBridgeAction: () => false, shouldBypassYuiGuideMessageDedup: () => false,
        isDuplicateMessage(action, timestamp) {
            const key = action + '_' + timestamp;
            if (seen.has(key)) return true;
            seen.add(key);
            return false;
        },
        isYuiGuideLifecycleStartAction: () => false,
        isYuiGuideLifecycleScopedAction: () => false, isYuiGuideMessageForCurrentLifecycle: () => true,
        isHighVolumeBroadcastChannelAction: () => false, drainPendingYuiGuideChatBridgeQueue() {},
    };
    mountGuideRelay(h, parts);
    const card = vm.createContext({ window: {}, BroadcastChannel, console });
    const start = CARD_FORM_SOURCE.indexOf('let _nekoPageChannelForCharaSwitch = null;');
    vm.runInContext(CARD_FORM_SOURCE.slice(start, CARD_FORM_SOURCE.indexOf('function _broadcastCatgirlRecoveryRetry', start)), card);
    const renamed_role = { old_catgirl: 'CatA', new_catgirl: 'CatB', character_uid: uid, switch_revision: revision };
    return { h, uid, role, card, profiles, urls, renamed_role };
}

for (const [revision, finish, lastRevision, otherUid] of [
    [12, 'CatC'], [0, 'CatD'], [0, 'replacement'],
    [0, 'CatD', 15], [12, 'CatD', 0], [12, 'CatC', 0, true],
]) {
    const middleRevision = revision && revision + 1;
    const suffix = lastRevision === undefined ? '' : ' (' + middleRevision + ' -> ' + lastRevision + (otherUid ? ', other UID' : '') + ')';
    test('window role accepts only same-ID rename chains during display and rechecks ' + finish + suffix, async () => {
        const { h, uid, role, card, profiles, urls, renamed_role } = pinnedRenameWindow('/', revision);
        // Two edits can share the timestamp used by generic UI deduplication.
        card.Date = { now: () => 12345 };
        let resumeDisplay;
        const wait = new Promise(resolve => { resumeDisplay = resolve; });
        let draws = 0;
        h.win.live2dManager.loadModel = async function () {
            if (++draws === 1) await wait;
            return this.currentModel = { name: h.win.lanlan_config.lanlan_name };
        };
        const rename = (from, to, id = uid, stamp = middleRevision) => card._broadcastCommittedRename({
            success: true,
            renamed_role: { old_catgirl: from, new_catgirl: to, character_uid: id, switch_revision: stamp },
        });
        card._broadcastCommittedRename({ success: true, renamed_role });
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(draws, 1);
        assert.equal(h.win.appChatAvatarState.getIdentity(), null);
        const target = finish === 'CatD' ? 'CatD' : 'CatC';
        profiles[target] = { model_type: 'live2d', _reserved: { character_uid: finish === 'replacement' ? 'd'.repeat(32) : uid } };
        rename('CatB', 'CatC');
        if (lastRevision !== undefined) {
            // A change of default between edits changes whether the rename is stamped.
            card._broadcastCatgirlSwitched(lastRevision ? 'CatC' : 'Elsewhere', lastRevision ? 'Elsewhere' : 'CatC', 14);
        }
        if (finish === 'CatD' || otherUid) rename('CatC', 'CatD', otherUid ? 'f'.repeat(32) : uid, lastRevision);
        rename(target, 'Stranger', 'e'.repeat(32));
        rename('Unrelated', 'Stranger');
        card._broadcastCatgirlSwitched('CatA', 'Unrelated', 99);
        assert.equal(role.pinnedName, 'CatA');
        assert.deepEqual(urls, []);
        resumeDisplay();
        await new Promise(resolve => setImmediate(resolve));
        const expected = finish === 'replacement' ? 'CatB' : target;
        assert.equal(role.pinnedName, expected);
        assert.equal(h.win.lanlan_config.lanlan_name, expected);
        assert.equal(h.appState._switchAttemptCounter, 2);
        assert.deepEqual(h.agentResets, finish === 'replacement' ? ['CatB'] : ['CatB', target]);
        assert.equal(new URL(urls.at(-1), 'https://example.invalid').searchParams.get('lanlan_name'), expected);
        if (lastRevision !== undefined) {
            // Match the current pin so the stale receipt must be stopped by commit order.
            const previous = h.win.lanlan_config.switch_revision;
            const stale = Math.max(middleRevision, lastRevision) - 1;
            assert.equal(await h.win.handleCatgirlSwitch(expected, 'Elsewhere', { switchRevision: stale }), false);
            assert.equal(h.win.lanlan_config.switch_revision, previous);
            assert.equal(h.appState._switchAttemptCounter, 2);
            assert.equal(role.pinnedName, expected);
        }
    });
}

test('window role drops the rename chain if its initial display rolls back', async () => {
    const {h, role, card, profiles, urls, renamed_role} = pinnedRenameWindow('/chat_full', 0);
    profiles.CatC = profiles.CatB;
    h.win.reactChatWindowHost.clearMessages = () => {
        card._broadcastCommittedRename({ success: true, renamed_role: { ...renamed_role, old_catgirl: 'CatB', new_catgirl: 'CatC' } });
        throw new Error('local UI reset failed');
    };
    card._broadcastCommittedRename({ success: true, renamed_role });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(h.appState._switchAttemptCounter, 1);
    assert.equal(h.win.lanlan_config.lanlan_name, 'CatA');
    assert.equal(role.pinnedName, 'CatA');
    assert.deepEqual(urls, []);
});

for (const [pathname, revision, scenario] of [
    ['/', 12], ['/CatA', 0], ['/chat', 0], ['/chat_full', 0],
    ['/chat', 0, 'replacement'], ['/chat_full', 12, 'rollback'], ['/', 12, 'rollforward'],
]) {
    const replaced = scenario === 'replacement';
    const action = ({
        replacement: 'rejects a replacement with the same target name',
        rollback: 'retains the original pin and URL through UI rollback and allows a rename retry',
        rollforward: 'keeps the renamed pin when only the avatar needs recovery',
    })[scenario] || 'follows a confirmed rename once and reopens the same role';
    test('window role ' + action + ' on ' + pathname, async () => {
        const { h, role, card, urls, renamed_role } = pinnedRenameWindow(pathname, revision, scenario);
        card._broadcastCommittedRename({ success: false, renamed_role });
        card._broadcastCommittedRename({ success: true, renamed_role: { ...renamed_role, character_uid: 'b'.repeat(32) } });
        card._broadcastCatgirlSwitched('CatB', 'CatA', 21);
        assert.equal(role.pinnedName, 'CatA');
        assert.equal(h.win.lanlan_config.switch_revision, revision ? 1 : 0);
        assert.equal(h.appState._switchAttemptCounter, 0);
        assert.deepEqual(urls, []);
        if (scenario === 'rollback') {
            const chat = h.win.reactChatWindowHost;
            const clear = chat.clearMessages;
            const originalSearch = h.win.location.search;
            chat.clearMessages = () => { throw new Error('local UI reset failed'); };
            card._broadcastCommittedRename({ success: true, renamed_role });
            await new Promise(resolve => setImmediate(resolve));
            assert.equal(h.appState._switchAttemptCounter, 1);
            assert.equal(h.win.lanlan_config.lanlan_name, 'CatA');
            assert.equal(role.pinnedName, 'CatA');
            assert.equal(h.win.location.search, originalSearch);
            assert.deepEqual(urls, []);
            assert.deepEqual(h.agentResets, []);
            chat.clearMessages = clear;
        }
        card._broadcastCommittedRename({ success: true, renamed_role });
        card._broadcastCommittedRename({ success: true, renamed_role });
        if (revision) card._broadcastCatgirlSwitched('CatB', 'CatA', revision);
        await new Promise(resolve => setImmediate(resolve));
        if (replaced) {
            assert.equal(role.pinnedName, 'CatA');
            assert.equal(h.win.lanlan_config.lanlan_name, 'CatA');
            assert.deepEqual(h.agentResets, []);
            assert.deepEqual(urls, []);
            return;
        }
        assert.equal(role.pinnedName, 'CatB');
        assert.equal(h.win.lanlan_config.lanlan_name, 'CatB');
        if (scenario === 'rollforward') {
            assert.equal(h.win.appCharacter.needsModelRecovery('CatB'), true);
        } else {
            assert.deepEqual(h.agentResets, ['CatB']);
        }
        assert.equal(h.appState._switchAttemptCounter, scenario === 'rollback' ? 2 : 1);
        assert.equal(urls.length, 1);
        const reopened = new URL(urls[0], 'https://example.invalid');
        assert.equal(reopened.pathname, pathname === '/CatA' ? '/' : pathname);
        assert.equal(reopened.hash, '#keep');
        assert.equal(reopened.searchParams.get('layout'), 'custom');
        const again = bindLocalWindow(createSwitchHarness({ pathname: reopened.pathname }), reopened.search);
        assert.equal(again.pinnedName, 'CatB');
        assert.equal(again.pinnedUid, 'a'.repeat(32));
        assert.equal(again.accepts('CatA'), false);
    });
}

test('window role detects a rename on a committed card refresh without replaying direct edits', async () => {
    const changes = [];
    const document = { documentElement: { dataset: { nekoRoleRuntime: '1' } }, getElementById: () => null };
    const noop = () => {};
    const card = vm.createContext({
        window: { document }, document, console,
        BroadcastChannel: class {
            postMessage(m) {
                if (m.action === 'catgirl_renamed') changes.push([m.old_catgirl, m.new_catgirl, m.character_uid]);
            }
        },
        scanModels: noop, buildCharacterCardEntry: noop, fetch: async () => ({ ok: false }),
        refreshCharacterCardSelectOptions: noop, loadCardFaceNames: noop, loadCardMetas: noop,
        renderCharaCardsView: noop, loadMasterProfile: noop, renderHiddenCatgirls: noop,
        waitForCharacterCardModelScanBudget: async () => ({ inTime: false, eventual: Promise.resolve(false) }),
    });
    const start = CARD_FORM_SOURCE.indexOf('let _nekoPageChannelForCharaSwitch = null;');
    vm.runInContext(CARD_FORM_SOURCE.slice(start, CARD_FORM_SOURCE.indexOf('function _broadcastCatgirlRecoveryRetry', start)), card);
    vm.runInContext('let characterCardLoadSequence = 0;\n' + CARD_DATA_SOURCE.match(/async function loadCharacterCards\(\) \{[\s\S]*?\n\}/)[0], card);
    const uid = 'a'.repeat(32);
    const role = { _reserved: { character_uid: uid } };
    const refresh = roles => {
        card.loadCharacterData = async () => ({ 猫娘: roles });
        return card.loadCharacterCards();
    };
    await refresh({ A: role });
    let release;
    card.loadCharacterData = () => new Promise(resolve => { release = resolve; });
    const stale = card.loadCharacterCards();
    await refresh({ B: role });
    release({ 猫娘: { A: role } });
    await stale;
    await refresh({ B: role });
    assert.deepEqual(changes, [['A', 'B', uid]]);
    card._broadcastCommittedRename({
        success: true, renamed_role: { old_catgirl: 'B', new_catgirl: 'C', character_uid: uid },
    });
    await refresh({ C: role });
    await refresh({ D: role, E: role });
    await refresh({ F: role });
    await refresh({ G: { _reserved: { character_uid: 'b'.repeat(32) } } });
    document.documentElement.dataset.nekoRoleRuntime = '0';
    await refresh({ H: { _reserved: { character_uid: 'b'.repeat(32) } } });
    assert.deepEqual(changes, [['A', 'B', uid], ['B', 'C', uid]]);
});

test('window role rejects a rename with no verified identity, stale revision, or no pin', async () => {
    for (const [enabled, query, identity, switchRevision] of [
        [true, '?pin_role=1&lanlan_name=CatA', null, 6],
        [true, '?pin_role=1&lanlan_name=CatA', 'CatB', 6],
        [true, '?pin_role=1&lanlan_name=CatA', 'CatA', 3],
        [true, '?lanlan_name=CatA', 'CatA', 6],
        [false, '?pin_role=1&lanlan_name=CatA', 'CatA', 6],
    ]) {
        const h = createSwitchHarness({ initialName: 'CatA', characterConfig: { switch_revision: 5 } });
        const role = bindLocalWindow(h, query + '&character_uid=' + 'a'.repeat(32), enabled);
        const before = role.pinnedName;
        const uid = 'a'.repeat(32);
        h.win.appChatAvatarState.getIdentity = () => identity && { name: identity, uid };
        assert.equal(await h.win.handleCatgirlSwitch('CatB', 'CatA', { switchRevision, rename: { character_uid: uid } }), false);
        assert.equal(role.pinnedName, before);
        assert.equal(h.appState._switchAttemptCounter, 0);
    }
});

test('window role ignores explicit pinning when the host is disabled', () => {
    const h = createSwitchHarness({pathname: '/chat_full'});
    const role = bindLocalWindow(h, '?lanlan_name=A&pin_role=1', false);
    assert.equal(role.pinnedName, '');
    assert.equal(role.accepts('B'), true);
    assert.equal(h.ctx.explicitPageCharacterName(), 'A');
});

for (const rendererSpec of [
    {
        label: 'live2d',
        config: { model_type: 'live2d', live2d: 'CatB', _reserved: { character_uid: 'uid-b' } },
        attach(h, state) {
            h.win.live2dManager = {
                currentModel: null,
                clearEmotion() {},
                setModelVisible() {},
                initPIXI: async () => {},
                loadUserPreferences: async () => [],
                getCurrentModel() { return this.currentModel; },
                removeModel: async function () { this.currentModel = null; },
                loadModel: async function () {
                    // Simulate live CatB greeting arriving on the new WebSocket during model load.
                    h.win.reactChatWindowHost.appendMessage({ id: 'catb-greeting', role: 'assistant', text: 'hi from CatB' });
                    if (state.fail) throw new Error('live2d asset missing');
                    this.currentModel = { name: 'CatB' };
                    return this.currentModel;
                },
                pixi_app: { renderer: {}, ticker: { started: true, stop() {}, start() {}, update() {} } },
            };
        },
        extraFetch(url) {
            if (String(url).startsWith('/api/characters/current_live2d_model')) {
                return { ok: true, json: async () => ({ success: true, model_info: { path: '/static/live2d/CatB/CatB.model3.json', name: 'CatB' } }) };
            }
            return null;
        },
    },
    {
        label: 'vrm',
        config: { model_type: 'live3d', live3d_sub_type: 'vrm', vrm: '/static/vrm/CatB.vrm', _reserved: { character_uid: 'uid-b' } },
        attach(h, state) {
            h.win.VRMManager = function VRMManager() {};
            h.win.VRMCore = function VRMCore() {};
            h.win.vrmManager = {
                currentModel: null,
                _activeLoadToken: 0,
                scene: {},
                renderer: { clear() {} },
                pauseRendering() {},
                resumeRendering() {},
                cleanupUI() {},
                disposeVRM() {},
                initThreeJS: async () => {},
                loadModel: async function (url) {
                    this._activeLoadToken += 1;
                    h.win.reactChatWindowHost.appendMessage({ id: 'catb-greeting', role: 'assistant', text: 'hi from CatB' });
                    if (state.fail) throw new Error('vrm download failed');
                    this.currentModel = { url, vrm: { scene: {} } };
                    return this.currentModel;
                },
            };
        },
    },
    {
        label: 'mmd',
        config: { model_type: 'live3d', live3d_sub_type: 'mmd', mmd: '/static/mmd/CatB/CatB.pmx', _reserved: { character_uid: 'uid-b' } },
        attach(h, state) {
            h.win.initMMDModel = async () => {
                h.win.mmdManager = {
                    currentModel: null,
                    scene: {},
                    renderer: {},
                    core: { _clearModel() {}, setLocked() {} },
                    dispose() { this._isDisposed = true; this.currentModel = null; },
                    loadModel: async function (url) {
                        h.win.reactChatWindowHost.appendMessage({ id: 'catb-greeting', role: 'assistant', text: 'hi from CatB' });
                        if (state.fail) throw new Error('mmd pmx missing');
                        this.currentModel = { url, mesh: { name: 'CatB' } };
                        return this.currentModel;
                    },
                };
                return h.win.mmdManager;
            };
        },
    },
    {
        label: 'pngtuber',
        config: { model_type: 'pngtuber', pngtuber: { idle_image: '/static/png/CatB.png' }, _reserved: { character_uid: 'uid-b' } },
        attach(h, state) {
            h.win.PNGTuberManager = function PNGTuberManager() {};
            h.win.loadPNGTuberAvatar = async () => {
                h.win.reactChatWindowHost.appendMessage({ id: 'catb-greeting', role: 'assistant', text: 'hi from CatB' });
                if (state.fail) throw new Error('pngtuber image 404');
                h.win.pngtuberManager = { image: { style: {} }, _goodbyeClicked: false, hide() {}, show() {} };
                return h.win.pngtuberManager;
            };
        },
    },
]) {
    test(`3A-甲: post-WS ${rendererSpec.label} model failure rolls forward to CatB without split-brain and recovers on retry`, async () => {
        const state = { fail: true };
        let deferredMmdDisposed = false;
        const h = createSwitchHarness({
            initialName: 'CatA',
            initialModelType: 'live3d',
            initialSubType: 'mmd',
            fetchImpl: async (url) => {
                if (String(url) === '/api/characters') {
                    return {
                        ok: true,
                        json: async () => ({
                            '猫娘': {
                                CatA: { model_type: 'live3d', live3d_sub_type: 'mmd', mmd: '/static/mmd/CatA.pmx', _reserved: { character_uid: 'uid-a' } },
                                CatB: rendererSpec.config,
                            },
                        }),
                    };
                }
                const extra = rendererSpec.extraFetch?.(url);
                if (extra) return extra;
                return { ok: true, json: async () => ({ success: false }) };
            },
        });
        // Seed an outgoing MMD instance when switching to non-MMD to verify deferred MMD disposal on roll-forward.
        if (rendererSpec.label !== 'mmd') {
            h.win.mmdManager = {
                currentModel: { mesh: {} },
                dispose() { deferredMmdDisposed = true; this.currentModel = null; },
            };
        }
        rendererSpec.attach(h, state);

        const firstResult = await h.win.handleCatgirlSwitch('CatB', 'CatA', { switchRevision: 10 });
        assert.equal(firstResult, false, 'failed model load returns false');
        assert.equal(h.win.lanlan_config.lanlan_name, 'CatB', 'must stay on CatB matching switched socket');
        assert.equal(h.win.lanlan_config.switch_revision, 10, 'revision must advance on roll-forward');
        assert.equal(h.doc.title, 'CatB Terminal - Project N.E.K.O.');
        assert.equal(h.appState.socket.name, 'CatB');
        assert.equal(h.oldSocket.closed, true, 'old socket must be closed');
        assert.deepEqual(
            h.getReactMessages().map(m => m.id),
            ['catb-greeting'],
            'must preserve new-character greeting without mixing old CatA messages'
        );
        assert.equal(h.win.appCharacter.needsCurrentCharacterRecovery('CatB'), true);
        assert.equal(h.win.appCharacter.needsModelRecovery('CatB'), true);
        assert.equal(h.achievements.length, 0, 'must not unlock achievement on incomplete switch');
        assert.equal(h.toasts.some(t => String(t.msg).includes('已切换到')), false, 'must not show switched success toast');
        assert.deepEqual(h.composerCalls, [false], 'chat composer must stay usable after roll-forward');
        assert.ok(h.agentResets.includes('CatB'), 'agent UI must reset for CatB on roll-forward');
        assert.ok(h.avatarCalls.some(c => c[0] === 'commit' && c[2]?.name === 'CatB'), 'avatar state must commit to CatB');
        if (rendererSpec.label !== 'mmd') {
            assert.equal(deferredMmdDisposed, true, 'deferred old MMD must be disposed on roll-forward');
        }

        // Retry same target with same revision: must bypass same-name dedupe and recover cleanly.
        state.fail = false;
        const retryResult = await h.win.handleCatgirlSwitch('CatB', 'CatB', { switchRevision: 10 });
        assert.equal(retryResult, true, 'retry must succeed and commit');
        assert.equal(h.win.lanlan_config.lanlan_name, 'CatB');
        assert.equal(h.win.appCharacter.needsModelRecovery('CatB'), false, 'recovery flag must clear after commit');
        assert.equal(h.win.appCharacter.needsCurrentCharacterRecovery('CatB'), false);
        assert.ok(h.achievements.includes('ACH_CHANGE_SKIN'), 'achievement unlocks once switch commits');
    });
}

test('G5: socket closed while isSwitchingCatgirl=true schedules 3s auto-reconnect after commit, roll-forward, and watchdog', async () => {
    for (const mode of ['commit', 'rollforward', 'watchdog']) {
        let connectCalls = 0;
        let modelCallCount = 0;
        const h = createSwitchHarness({
            initialName: 'CatA',
            onConnectWebSocket(appState, sockets) {
                connectCalls += 1;
                const s = {
                    name: 'CatB',
                    url: 'ws://127.0.0.1:48911/ws/CatB',
                    readyState: 1,
                    close() { this.readyState = 3; },
                };
                sockets.push(s);
                appState.socket = s;
                return s;
            },
            fetchImpl: async (url) => {
                if (String(url) === '/api/characters') {
                    return { ok: true, json: async () => ({ '猫娘': { CatB: { model_type: 'live2d', _reserved: { character_uid: 'uid-b' } } } }) };
                }
                if (String(url).startsWith('/api/characters/current_live2d_model')) {
                    return { ok: true, json: async () => ({ success: true, model_info: { path: '/static/live2d/CatB/CatB.model3.json' } }) };
                }
                return { ok: true, json: async () => ({ success: true }) };
            },
        });
        h.win.live2dManager = {
            currentModel: null,
            clearEmotion() {},
            setModelVisible() {},
            initPIXI: async () => {},
            loadUserPreferences: async () => [],
            getCurrentModel() { return this.currentModel; },
            removeModel: async () => {},
            loadModel: async function () {
                modelCallCount += 1;
                // Simulate new WS dropping (readyState = CLOSED) while isSwitchingCatgirl is still true.
                h.appState.socket.readyState = 3;
                if (mode === 'rollforward') throw new Error('model failed after socket drop');
                if (mode === 'watchdog') return new Promise(() => {});
                this.currentModel = { name: 'CatB' };
                return this.currentModel;
            },
            pixi_app: { renderer: {}, ticker: { started: true, stop() {}, start() {}, update() {} } },
        };

        if (mode === 'watchdog') {
            const hungPromise = h.win.handleCatgirlSwitch('CatB', 'CatA', { switchRevision: 20 });
            await new Promise(r => setImmediate(r));
            await new Promise(r => setImmediate(r));
            const watchdog = h.scheduledTimers.find(t => !t.cleared && t.ms === 45000);
            assert.ok(watchdog, 'watchdog timer must be armed');
            watchdog.fn();
            assert.equal(await hungPromise, false, 'watchdog roll-forward settles returned promise to false');
        } else {
            await h.win.handleCatgirlSwitch('CatB', 'CatA', { switchRevision: 20 });
        }

        assert.equal(modelCallCount, 1);
        assert.equal(h.appState.isSwitchingCatgirl, false);
        const reconnectTimer = h.scheduledTimers.find(t => !t.cleared && t.ms === 3000);
        assert.ok(reconnectTimer, `G5 (${mode}): must schedule 3s reconnect when socket closed mid-switch`);
        assert.equal(h.appState.autoReconnectTimeoutId, reconnectTimer.id);
        const beforeReconnect = connectCalls;
        reconnectTimer.fn();
        assert.equal(connectCalls, beforeReconnect + 1, `G5 (${mode}): firing timer reconnects socket`);
        assert.equal(h.appState.autoReconnectTimeoutId, null);
    }
});

test('G5: healthy OPEN or CLOSING socket does not schedule duplicate reconnect; closed old socket on pre-WS rollback does', async () => {
    for (const readyState of [1, 2]) {
        const h = createSwitchHarness({
            initialName: 'CatA',
            fetchImpl: async (url) => {
                if (String(url) === '/api/characters') {
                    return { ok: true, json: async () => ({ '猫娘': { CatB: { model_type: 'live2d' } } }) };
                }
                if (String(url).startsWith('/api/characters/current_live2d_model')) {
                    return { ok: true, json: async () => ({ success: true, model_info: { path: '/static/live2d/CatB/CatB.model3.json' } }) };
                }
                return { ok: true, json: async () => ({ success: true }) };
            },
        });
        h.win.live2dManager = {
            currentModel: null,
            clearEmotion() {},
            setModelVisible() {},
            initPIXI: async () => {},
            loadUserPreferences: async () => [],
            getCurrentModel() { return this.currentModel; },
            removeModel: async () => {},
            loadModel: async function () {
                h.appState.socket.readyState = readyState;
                this.currentModel = { name: 'CatB' };
                return this.currentModel;
            },
            pixi_app: { renderer: {}, ticker: { started: true, stop() {}, start() {}, update() {} } },
        };
        await h.win.handleCatgirlSwitch('CatB', 'CatA');
        assert.equal(
            h.scheduledTimers.some(t => !t.cleared && t.ms === 3000),
            false,
            `readyState=${readyState} must not schedule duplicate reconnect`
        );
    }

    // Pre-WS rollback where old socket closed while retired (S.socket === null) must also reconnect.
    const hRollback = createSwitchHarness({
        initialName: 'CatA',
        onClearAudioQueue: async () => {
            hRollback.oldSocket.readyState = 3;
            throw new Error('pre-ws abort');
        },
        fetchImpl: async (url) => {
            if (String(url) === '/api/characters') {
                return { ok: true, json: async () => ({ '猫娘': { CatB: { model_type: 'live2d' } } }) };
            }
            return { ok: true, json: async () => ({ success: true }) };
        },
    });
    await hRollback.win.handleCatgirlSwitch('CatB', 'CatA');
    assert.equal(hRollback.win.lanlan_config.lanlan_name, 'CatA');
    assert.equal(hRollback.appState.socket, null);
    assert.ok(hRollback.scheduledTimers.some(t => !t.cleared && t.ms === 3000), 'closed old socket on pre-WS rollback must schedule reconnect');
});

test('G9: PNGTuber switch restores chat composer symmetrically unless model manager hides main UI', async () => {
    for (const hiddenByModelManager of [false, true]) {
        const h = createSwitchHarness({
            initialName: 'CatA',
            fetchImpl: async (url) => {
                if (String(url) === '/api/characters') {
                    return {
                        ok: true,
                        json: async () => ({
                            '猫娘': {
                                CatB: { model_type: 'pngtuber', pngtuber: { idle_image: '/static/png/CatB.png' } },
                            },
                        }),
                    };
                }
                return { ok: true, json: async () => ({ success: true }) };
            },
        });
        h.win.__NEKO_MAIN_UI_HIDDEN_BY_MODEL_MANAGER = hiddenByModelManager;
        h.win.PNGTuberManager = function PNGTuberManager() {};
        h.win.loadPNGTuberAvatar = async () => {
            h.win.pngtuberManager = { image: { style: {} }, _goodbyeClicked: false, hide() {}, show() {} };
            return h.win.pngtuberManager;
        };

        const ok = await h.win.handleCatgirlSwitch('CatB', 'CatA', { switchRevision: 5 });
        assert.equal(ok, true);
        if (hiddenByModelManager) {
            assert.deepEqual(h.composerCalls, []);
        } else {
            assert.deepEqual(h.composerCalls, [false], 'G9: syncVoiceChatComposerHidden(false) invoked');
        }
    }
});

test('3A-甲 card manager: same-window and cross-window retry unlock button on model failure and re-lock on recovery', async () => {
    const FakeBC = createFakeBroadcastBus();
    let failModel = true;

    // 1. Main (pet) window with app-character.js + guide-message-relay.js
    const pet = createSwitchHarness({
        initialName: 'CatA',
        BroadcastChannel: FakeBC,
        fetchImpl: async (url) => {
            if (String(url) === '/api/characters') {
                return { ok: true, json: async () => ({ '猫娘': { CatB: { model_type: 'live2d', _reserved: { character_uid: 'uid-b' } } } }) };
            }
            if (String(url).startsWith('/api/characters/current_live2d_model')) {
                return { ok: true, json: async () => ({ success: true, model_info: { path: '/static/live2d/CatB/CatB.model3.json' } }) };
            }
            return { ok: true, json: async () => ({ success: true }) };
        },
    });
    pet.win.live2dManager = {
        currentModel: null,
        clearEmotion() {},
        setModelVisible() {},
        initPIXI: async () => {},
        loadUserPreferences: async () => [],
        getCurrentModel() { return this.currentModel; },
        removeModel: async () => {},
        loadModel: async function () {
            if (failModel) throw new Error('network error loading CatB');
            this.currentModel = { name: 'CatB' };
            return this.currentModel;
        },
        pixi_app: { renderer: {}, ticker: { started: true, stop() {}, start() {}, update() {} } },
    };
    mountGuideRelay(pet, {
        isIcebreakerBridgeAction: () => false,
        shouldBypassYuiGuideMessageDedup: () => false,
        isDuplicateMessage: () => false,
        isYuiGuideLifecycleStartAction: () => false,
        isYuiGuideLifecycleScopedAction: () => false,
        isYuiGuideMessageForCurrentLifecycle: () => true,
        isHighVolumeBroadcastChannelAction: () => false,
        getCurrentCharacterName: () => pet.win.lanlan_config.lanlan_name,
        drainPendingYuiGuideChatBridgeQueue: () => {},
    });

    // Also attach a /chat follower window to ensure it NEVER clobbers pet window's recovery flag!
    const follower = createSwitchHarness({
        initialName: 'CatB',
        pathname: '/chat',
        BroadcastChannel: FakeBC,
    });
    mountGuideRelay(follower, {
        isIcebreakerBridgeAction: () => false,
        shouldBypassYuiGuideMessageDedup: () => false,
        isDuplicateMessage: () => false,
        isYuiGuideLifecycleStartAction: () => false,
        isYuiGuideLifecycleScopedAction: () => false,
        isYuiGuideMessageForCurrentLifecycle: () => true,
        isHighVolumeBroadcastChannelAction: () => false,
        getCurrentCharacterName: () => follower.win.lanlan_config.lanlan_name,
        drainPendingYuiGuideChatBridgeQueue: () => {},
    });

    // 2. Separate Character Card Manager window
    const panelWrapper = createFakeElement('div', 'catgirl-panel-wrapper');
    panelWrapper.dataset.catgirlName = 'CatB';
    const panelActions = createFakeElement('div');
    panelActions.className = 'card-panel-actions';
    const panelSwitchBtn = createFakeElement('button');
    panelSwitchBtn.className = 'card-panel-action-btn switch-btn';
    const panelDeleteBtn = createFakeElement('button');
    panelDeleteBtn.className = 'card-panel-action-btn delete-btn';
    panelActions.appendChild(panelSwitchBtn);
    panelActions.appendChild(panelDeleteBtn);
    panelWrapper.appendChild(panelActions);

    const cardDoc = {
        getElementById(id) { return id === 'catgirl-panel-wrapper' ? panelWrapper : null; },
        querySelectorAll() { return []; },
        createElement(tag) { return createFakeElement(tag); },
    };
    let postSwitchCount = 0;
    let renderCalls = 0;
    const cardWin = {
        document: cardDoc,
        _workshopCurrentCatgirl: 'CatA',
        _workshopCurrentCatgirlRevision: 1,
        t: (k) => k,
    };
    cardWin.window = cardWin;
    const cardMessages = [];
    const cardCtx = vm.createContext({
        window: cardWin,
        document: cardDoc,
        BroadcastChannel: FakeBC,
        console: { log() {}, info() {}, warn() {}, error() {} },
        showMessage(msg, type) { cardMessages.push({ msg, type }); },
        renderCharaCardsView() { renderCalls += 1; },
        fetch: async (url, init = {}) => {
            if (url === '/api/characters/current_catgirl' && init.method === 'POST') {
                postSwitchCount += 1;
                return { ok: true, json: async () => ({ success: true, switch_revision: 12 }) };
            }
            return { ok: true, json: async () => ({ current_catgirl: cardWin._workshopCurrentCatgirl, switch_revision: 12 }) };
        },
        Number,
        String,
        Date,
        Promise,
        JSON,
        setTimeout,
        clearTimeout,
    });
    // Load the real snapshot + switch producer helpers from card manager files.
    const snapshotMatch = CARD_DATA_SOURCE.match(/function applyWorkshopCurrentCatgirlSnapshot[\s\S]*?\n\}/);
    assert.ok(snapshotMatch, 'applyWorkshopCurrentCatgirlSnapshot must exist');
    vm.runInContext(snapshotMatch[0], cardCtx);

    const startIdx = CARD_FORM_SOURCE.indexOf('let _nekoPageChannelForCharaSwitch = null;');
    const endIdx = CARD_FORM_SOURCE.indexOf('// 删除猫娘', startIdx);
    assert.ok(startIdx >= 0 && endIdx > startIdx, 'card switch helpers block must exist');
    vm.runInContext(CARD_FORM_SOURCE.slice(startIdx, endIdx), cardCtx);

    // Step A: Card manager switches CatA -> CatB. Backend commits rev 12; pet window fails model load & rolls forward.
    await cardCtx.applyCurrentCatgirlSelection('CatB', { oldCatgirl: 'CatA', oldRevision: 1 });
    assert.equal(postSwitchCount, 1);
    assert.equal(cardWin._workshopCurrentCatgirl, 'CatB');
    // Wait for pet window's BroadcastChannel handler + handleCatgirlSwitch to settle.
    for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r));

    assert.equal(pet.win.lanlan_config.lanlan_name, 'CatB');
    assert.equal(pet.win.appCharacter.needsModelRecovery('CatB'), true);
    assert.equal(cardWin._workshopSwitchRecoveryTarget, 'CatB', 'pet roll-forward broadcasts recovery state to card manager');
    assert.equal(cardCtx.isCatgirlSwitchRetryable('CatB'), true);
    assert.equal(panelSwitchBtn.disabled, false, 'panel switch button must be re-enabled for retry');

    // Step B: Even if a newly opened card manager asks for current recovery state, follower /chat must not overwrite pet!
    cardWin._workshopSwitchRecoveryTarget = '';
    const probeChannel = new FakeBC('neko_page_channel');
    probeChannel.postMessage({ action: 'request_catgirl_switch_recovery_state', timestamp: Date.now() });
    assert.equal(cardWin._workshopSwitchRecoveryTarget, 'CatB', 'late request recovers true state without /chat clobber');
    probeChannel.close();

    // Step C: User clicks retry on CatB (oldCatgirl === targetName === 'CatB'). Must NOT POST again!
    // Cross-window retry returns 'requested' (not premature true), shows switching info notice,
    // and confirms success only once the broken renderer recovers.
    failModel = false;
    cardMessages.length = 0;
    const retryOk = await cardCtx.applyCurrentCatgirlSelection('CatB', { oldCatgirl: 'CatB', oldRevision: 12 });
    assert.equal(retryOk, 'requested', 'cross-window retry must report requested instead of premature success');
    assert.equal(postSwitchCount, 1, 'same-target recovery retry must not POST /api/characters/current_catgirl again');
    assert.equal(cardMessages.some(m => m.type === 'info'), true, 'must show switching info message on request');
    for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r));

    assert.equal(pet.win.appCharacter.needsModelRecovery('CatB'), false);
    assert.equal(cardWin._workshopSwitchRecoveryTarget, '', 'successful recovery clears card manager recovery target');
    assert.equal(cardCtx.isCatgirlSwitchRetryable('CatB'), false);
    assert.equal(panelSwitchBtn.disabled, true, 'panel switch button disables again once model recovers');
    assert.equal(cardMessages.some(m => m.type === 'success'), true, 'must show success once recovery completes');
    assert.ok(renderCalls >= 2);
});

test('G5 review fix: reconnect timer skips connectWebSocket if another switch is now in progress', async () => {
    let connectCalls = 0;
    const h = createSwitchHarness({
        initialName: 'CatA',
        onConnectWebSocket(appState, sockets) {
            connectCalls += 1;
            const s = { name: 'CatB', url: 'ws://127.0.0.1:48911/ws/CatB', readyState: 1, close() { this.readyState = 3; } };
            sockets.push(s);
            appState.socket = s;
            return s;
        },
        fetchImpl: async (url) => {
            if (String(url) === '/api/characters') {
                return { ok: true, json: async () => ({ '猫娘': { CatB: { model_type: 'live2d' } } }) };
            }
            if (String(url).startsWith('/api/characters/current_live2d_model')) {
                return { ok: true, json: async () => ({ success: true, model_info: { path: '/static/live2d/CatB/CatB.model3.json' } }) };
            }
            return { ok: true, json: async () => ({ success: true }) };
        },
    });
    h.win.live2dManager = {
        currentModel: null,
        clearEmotion() {},
        setModelVisible() {},
        initPIXI: async () => {},
        loadUserPreferences: async () => [],
        getCurrentModel() { return this.currentModel; },
        removeModel: async () => {},
        loadModel: async function () {
            h.appState.socket.readyState = 3;
            this.currentModel = { name: 'CatB' };
            return this.currentModel;
        },
        pixi_app: { renderer: {}, ticker: { started: true, stop() {}, start() {}, update() {} } },
    };
    await h.win.handleCatgirlSwitch('CatB', 'CatA', { switchRevision: 20 });
    const reconnectTimer = h.scheduledTimers.find(t => !t.cleared && t.ms === 3000);
    assert.ok(reconnectTimer);

    // Simulate a new switch C starting before the 3s reconnect timer fires.
    h.appState.isSwitchingCatgirl = true;
    const beforeCalls = connectCalls;
    reconnectTimer.fn();
    assert.equal(connectCalls, beforeCalls, 'must not call connectWebSocket while a new switch is active');
    assert.equal(h.appState.autoReconnectTimeoutId, null, 'must still clear autoReconnectTimeoutId');
});

test('Card manager review fixes: per-source recovery isolation, revision-safe snapshot pruning, and superseded retry guard', async () => {
    const FakeBC = createFakeBroadcastBus();
    const cardMessages = [];
    const sentBroadcasts = [];
    const observer = new FakeBC('neko_page_channel');
    observer.addEventListener('message', (ev) => sentBroadcasts.push(ev.data));

    const cardDoc = {
        getElementById() { return null; },
        querySelectorAll() { return []; },
        createElement(tag) { return createFakeElement(tag); },
    };
    const cardWin = {
        document: cardDoc,
        _workshopCurrentCatgirl: 'CatC',
        _workshopCurrentCatgirlRevision: 10,
        t: (k) => k,
    };
    cardWin.window = cardWin;
    const cardCtx = vm.createContext({
        window: cardWin,
        document: cardDoc,
        BroadcastChannel: FakeBC,
        console: { log() {}, info() {}, warn() {}, error() {} },
        showMessage(msg, type) { cardMessages.push({ msg, type }); },
        renderCharaCardsView() {},
        fetch: async () => ({ ok: true, json: async () => ({ success: true }) }),
        Number,
        String,
        Date,
        Promise,
        JSON,
        setTimeout,
        clearTimeout,
    });
    const snapshotMatch = CARD_DATA_SOURCE.match(/function applyWorkshopCurrentCatgirlSnapshot[\s\S]*?\n\}/);
    vm.runInContext(snapshotMatch[0], cardCtx);
    const startIdx = CARD_FORM_SOURCE.indexOf('let _nekoPageChannelForCharaSwitch = null;');
    const endIdx = CARD_FORM_SOURCE.indexOf('// 删除猫娘', startIdx);
    vm.runInContext(CARD_FORM_SOURCE.slice(startIdx, endIdx), cardCtx);

    // 1. Multi-tab isolation: broken tab-1 reports true for CatB/12, healthy tab-2 reports false for CatB/12.
    const tab1 = new FakeBC('neko_page_channel');
    const tab2 = new FakeBC('neko_page_channel');
    tab1.postMessage({ action: 'catgirl_switch_recovery_state', source_id: 'tab-1', catgirl_name: 'CatB', needs_recovery: true, switch_revision: 12 });
    tab2.postMessage({ action: 'catgirl_switch_recovery_state', source_id: 'tab-2', catgirl_name: 'CatB', needs_recovery: false, switch_revision: 12 });
    assert.equal(cardCtx.isCatgirlSwitchRetryable('CatB'), true, 'healthy tab-2 must not clear broken tab-1 recovery');

    // 2. Older snapshot A/11 must NOT clear newer recovery B/12; and authoritative B/12 retry
    // advances stale cache A/11 and broadcasts retry cleanly!
    assert.equal(cardCtx.applyWorkshopCurrentCatgirlSnapshot('CatA', 11), true);
    assert.equal(cardCtx.isCatgirlSwitchRetryable('CatB'), true, 'older snapshot A/11 must not prune newer recovery B/12');
    sentBroadcasts.length = 0;
    const retryAdvancesStaleCache = await cardCtx.applyCurrentCatgirlSelection('CatB', { oldCatgirl: 'CatB', oldRevision: 12 });
    assert.equal(retryAdvancesStaleCache, 'requested', 'authoritative B/12 retry must advance stale cache A/11');
    assert.equal(cardWin._workshopCurrentCatgirl, 'CatB');
    assert.equal(cardWin._workshopCurrentCatgirlRevision, 12);
    assert.equal(
        sentBroadcasts.some(m => m.action === 'catgirl_switch_recovery_retry' && m.catgirl_name === 'CatB' && !!m.retry_id),
        true,
        'same-target retry must broadcast dedicated catgirl_switch_recovery_retry with retry_id'
    );
    assert.equal(
        sentBroadcasts.some(m => m.action === 'catgirl_switched'),
        false,
        'same-target retry must not broadcast catgirl_switched (which clears active theater)'
    );

    // 3. Pagehide exit of the broken tab clears pending retry WITHOUT showing false 'success' toast!
    cardMessages.length = 0;
    tab1.postMessage({ action: 'catgirl_switch_recovery_state', source_id: 'tab-1', catgirl_name: 'CatB', needs_recovery: false, switch_revision: 12, reason: 'pagehide' });
    assert.equal(cardCtx.isCatgirlSwitchRetryable('CatB'), false);
    assert.equal(cardMessages.some(m => m.type === 'success'), false, 'pagehide must not claim model recovery succeeded');

    // 4. Superseded same-target retry (B/12 after C/13 already committed) must NOT broadcast stale switch.
    tab1.postMessage({ action: 'catgirl_switch_recovery_state', source_id: 'tab-1', catgirl_name: 'CatB', needs_recovery: true, switch_revision: 12 });
    assert.equal(cardCtx.applyWorkshopCurrentCatgirlSnapshot('CatC', 13), true);
    assert.equal(cardCtx.isCatgirlSwitchRetryable('CatB'), false, 'newer snapshot C/13 prunes older recovery B/12');
    tab1.postMessage({ action: 'catgirl_switch_recovery_state', source_id: 'tab-1', catgirl_name: 'CatB', needs_recovery: true, switch_revision: 12 });
    sentBroadcasts.length = 0;
    const supersededRes = await cardCtx.applyCurrentCatgirlSelection('CatB', { oldCatgirl: 'CatB', oldRevision: 12 });
    assert.equal(supersededRes, false, 'stale B/12 retry must be rejected against C/13');
    assert.equal(sentBroadcasts.some(m => m.action === 'catgirl_switch_recovery_retry' || m.action === 'catgirl_switched'), false, 'must not broadcast superseded retry');

    tab1.close();
    tab2.close();
    observer.close();
});

test('3A-甲 card manager: same-window model failure returns false, keeps button retryable, and clears on retry', async () => {
    let failModel = true;
    const h = createSwitchHarness({
        initialName: 'CatA',
        fetchImpl: async (url) => {
            if (String(url) === '/api/characters') {
                return { ok: true, json: async () => ({ '猫娘': { CatB: { model_type: 'live2d', _reserved: { character_uid: 'uid-b' } } } }) };
            }
            if (String(url).startsWith('/api/characters/current_live2d_model')) {
                return { ok: true, json: async () => ({ success: true, model_info: { path: '/static/live2d/CatB/CatB.model3.json' } }) };
            }
            return { ok: true, json: async () => ({ success: true }) };
        },
    });
    h.win.live2dManager = {
        currentModel: null,
        clearEmotion() {},
        setModelVisible() {},
        initPIXI: async () => {},
        loadUserPreferences: async () => [],
        getCurrentModel() { return this.currentModel; },
        removeModel: async () => {},
        loadModel: async function () {
            if (failModel) throw new Error('local asset load error');
            this.currentModel = { name: 'CatB' };
            return this.currentModel;
        },
        pixi_app: { renderer: {}, ticker: { started: true, stop() {}, start() {}, update() {} } },
    };

    const panelWrapper = createFakeElement('div', 'catgirl-panel-wrapper');
    panelWrapper.dataset.catgirlName = 'CatB';
    const panelActions = createFakeElement('div');
    panelActions.className = 'card-panel-actions';
    const panelSwitchBtn = createFakeElement('button');
    panelSwitchBtn.className = 'card-panel-action-btn switch-btn';
    panelActions.appendChild(panelSwitchBtn);
    panelWrapper.appendChild(panelActions);

    const origGetById = h.doc.getElementById;
    h.doc.getElementById = (id) => (id === 'catgirl-panel-wrapper' ? panelWrapper : origGetById.call(h.doc, id));

    let postCount = 0;
    const origFetch = h.ctx.fetch;
    h.ctx.fetch = async (url, init = {}) => {
        if (url === '/api/characters/current_catgirl' && init.method === 'POST') {
            postCount += 1;
            return { ok: true, json: async () => ({ success: true, switch_revision: 15 }) };
        }
        return origFetch(url, init);
    };
    h.win._workshopCurrentCatgirl = 'CatA';
    h.win._workshopCurrentCatgirlRevision = 1;
    h.ctx.showMessage = () => {};
    h.ctx.renderCharaCardsView = () => {};

    const snapshotMatch = CARD_DATA_SOURCE.match(/function applyWorkshopCurrentCatgirlSnapshot[\s\S]*?\n\}/);
    vm.runInContext(snapshotMatch[0], h.ctx);
    const startIdx = CARD_FORM_SOURCE.indexOf('let _nekoPageChannelForCharaSwitch = null;');
    const endIdx = CARD_FORM_SOURCE.indexOf('// 删除猫娘', startIdx);
    vm.runInContext(CARD_FORM_SOURCE.slice(startIdx, endIdx), h.ctx);

    const firstOk = await h.ctx.applyCurrentCatgirlSelection('CatB', { oldCatgirl: 'CatA', oldRevision: 1 });
    assert.equal(firstOk, false, 'same-window model failure must return false so workshopSwitchCatgirl skips success toast');
    assert.equal(postCount, 1);
    assert.equal(h.win.lanlan_config.lanlan_name, 'CatB');
    assert.equal(h.win._workshopCurrentCatgirl, 'CatB');
    assert.equal(h.ctx.isCatgirlSwitchRetryable('CatB'), true);
    assert.equal(panelSwitchBtn.disabled, false, 'same-window panel switch button must stay retryable');

    failModel = false;
    const retryOk = await h.ctx.applyCurrentCatgirlSelection('CatB', { oldCatgirl: 'CatB', oldRevision: 15 });
    assert.equal(retryOk, true);
    assert.equal(postCount, 1, 'same-window retry must not re-POST /api/characters/current_catgirl');
    assert.equal(h.win.appCharacter.needsModelRecovery('CatB'), false);
    assert.equal(h.ctx.isCatgirlSwitchRetryable('CatB'), false);
    assert.equal(panelSwitchBtn.disabled, true);
});

test('cloud-pr-review #1: recovery retry uses catgirl_switch_recovery_retry and never triggers theater clear', async () => {
    const theaterRuntimeSrc = readMigratedPartSource('static/app/app-theater-runtime.js', { transpile: false });
    const theaterSelectorSrc = fs.readFileSync(path.join(ROOT, 'static/js/theater_selector.js'), 'utf8');
    assert.ok(theaterRuntimeSrc.includes("else if (message.action === 'catgirl_switched')"));
    assert.ok(theaterSelectorSrc.includes("else if (message.action === 'catgirl_switched')"));
    assert.equal(theaterRuntimeSrc.includes('catgirl_switch_recovery_retry'), false);
    assert.equal(theaterSelectorSrc.includes('catgirl_switch_recovery_retry'), false);

    // Simulate a live theater listener on neko_page_channel alongside card manager retry.
    const FakeBC = createFakeBroadcastBus();
    let theaterCleared = false;
    const theaterCh = new FakeBC('neko_page_channel');
    theaterCh.addEventListener('message', (ev) => {
        if (ev.data && ev.data.action === 'catgirl_switched') {
            theaterCleared = true;
        }
    });

    const cardDoc = { getElementById() { return null; }, querySelectorAll() { return []; }, createElement(tag) { return createFakeElement(tag); } };
    const cardWin = { document: cardDoc, _workshopCurrentCatgirl: 'CatB', _workshopCurrentCatgirlRevision: 20, t: (k) => k };
    cardWin.window = cardWin;
    const cardCtx = vm.createContext({
        window: cardWin,
        document: cardDoc,
        BroadcastChannel: FakeBC,
        console: { log() {}, info() {}, warn() {}, error() {} },
        showMessage() {},
        renderCharaCardsView() {},
        fetch: async () => ({ ok: true, json: async () => ({ success: true }) }),
        Number,
        String,
        Date,
        Promise,
        JSON,
        setTimeout,
        clearTimeout,
    });
    const snapshotMatch = CARD_DATA_SOURCE.match(/function applyWorkshopCurrentCatgirlSnapshot[\s\S]*?\n\}/);
    vm.runInContext(snapshotMatch[0], cardCtx);
    const startIdx = CARD_FORM_SOURCE.indexOf('let _nekoPageChannelForCharaSwitch = null;');
    const endIdx = CARD_FORM_SOURCE.indexOf('// 删除猫娘', startIdx);
    vm.runInContext(CARD_FORM_SOURCE.slice(startIdx, endIdx), cardCtx);

    const petCh = new FakeBC('neko_page_channel');
    petCh.postMessage({ action: 'catgirl_switch_recovery_state', source_id: 'pet-1', catgirl_name: 'CatB', needs_recovery: true, switch_revision: 20, reason: 'roll_forward' });
    const res = await cardCtx.applyCurrentCatgirlSelection('CatB', { oldCatgirl: 'CatB', oldRevision: 20 });
    assert.equal(res, 'requested');
    assert.equal(theaterCleared, false, 'same-character recovery retry must not emit catgirl_switched or clear active theater');
    if (cardWin._workshopPendingCrossWindowRetry?.timeoutId) {
        clearTimeout(cardWin._workshopPendingCrossWindowRetry.timeoutId);
    }
    petCh.close();
    theaterCh.close();
});

test('cloud-pr-review #2: cross-window retry ignores snapshot probes, reports pre-WS rollback failure, and times out when unanswered', async () => {
    const FakeBC = createFakeBroadcastBus();
    let failCharactersFetch = false;
    let holdModelLoad = false;
    let releaseModelLoad = null;

    const pet = createSwitchHarness({
        initialName: 'CatA',
        BroadcastChannel: FakeBC,
        fetchImpl: async (url) => {
            if (String(url) === '/api/characters') {
                if (failCharactersFetch) throw new Error('network hiccup');
                return { ok: true, json: async () => ({ '猫娘': { CatB: { model_type: 'live2d', _reserved: { character_uid: 'uid-b' } } } }) };
            }
            if (String(url).startsWith('/api/characters/current_live2d_model')) {
                return { ok: true, json: async () => ({ success: true, model_info: { path: '/static/live2d/CatB/CatB.model3.json' } }) };
            }
            return { ok: true, json: async () => ({ success: true }) };
        },
    });
    let failModel = true;
    pet.win.live2dManager = {
        currentModel: null,
        clearEmotion() {},
        setModelVisible() {},
        initPIXI: async () => {},
        loadUserPreferences: async () => [],
        getCurrentModel() { return this.currentModel; },
        removeModel: async () => {},
        loadModel: async function () {
            if (holdModelLoad) {
                await new Promise(resolve => { releaseModelLoad = resolve; });
            }
            if (failModel) throw new Error('initial model load failed');
            this.currentModel = { name: 'CatB' };
            return this.currentModel;
        },
        pixi_app: { renderer: {}, ticker: { started: true, stop() {}, start() {}, update() {} } },
    };
    mountGuideRelay(pet, {
        isIcebreakerBridgeAction: () => false,
        shouldBypassYuiGuideMessageDedup: () => false,
        isDuplicateMessage: () => false,
        isYuiGuideLifecycleStartAction: () => false,
        isYuiGuideLifecycleScopedAction: () => false,
        isYuiGuideMessageForCurrentLifecycle: () => true,
        isHighVolumeBroadcastChannelAction: () => false,
        getCurrentCharacterName: () => pet.win.lanlan_config.lanlan_name,
        drainPendingYuiGuideChatBridgeQueue: () => {},
    });

    // Also attach a /chat follower to ensure recovery retry never clears its chat or reconnects.
    let followerConnects = 0;
    const follower = createSwitchHarness({
        initialName: 'CatB',
        pathname: '/chat',
        BroadcastChannel: FakeBC,
        onConnectWebSocket() { followerConnects += 1; },
    });
    mountGuideRelay(follower, {
        isIcebreakerBridgeAction: () => false,
        shouldBypassYuiGuideMessageDedup: () => false,
        isDuplicateMessage: () => false,
        isYuiGuideLifecycleStartAction: () => false,
        isYuiGuideLifecycleScopedAction: () => false,
        isYuiGuideMessageForCurrentLifecycle: () => true,
        isHighVolumeBroadcastChannelAction: () => false,
        getCurrentCharacterName: () => follower.win.lanlan_config.lanlan_name,
        drainPendingYuiGuideChatBridgeQueue: () => {},
    });

    const cardMessages = [];
    const cardTimers = [];
    let cardTimerSeq = 1;
    const cardDoc = { getElementById() { return null; }, querySelectorAll() { return []; }, createElement(tag) { return createFakeElement(tag); } };
    const cardWin = {
        document: cardDoc,
        _workshopCurrentCatgirl: '',
        _workshopCurrentCatgirlRevision: 0,
        _workshopCrossWindowRetryTimeoutMs: 60000,
        t: (k) => k,
    };
    cardWin.window = cardWin;
    const cardCtx = vm.createContext({
        window: cardWin,
        document: cardDoc,
        BroadcastChannel: FakeBC,
        console: { log() {}, info() {}, warn() {}, error() {} },
        showMessage(msg, type) { cardMessages.push({ msg, type }); },
        renderCharaCardsView() {},
        fetch: async () => ({ ok: true, json: async () => ({ success: true, switch_revision: 30 }) }),
        Number,
        String,
        Date,
        Promise,
        JSON,
        setTimeout(fn, ms) {
            const entry = { id: cardTimerSeq++, fn, ms, cleared: false };
            cardTimers.push(entry);
            return entry.id;
        },
        clearTimeout(id) {
            const entry = cardTimers.find(t => t.id === id);
            if (entry) entry.cleared = true;
        },
    });
    const snapshotMatch = CARD_DATA_SOURCE.match(/function applyWorkshopCurrentCatgirlSnapshot[\s\S]*?\n\}/);
    vm.runInContext(snapshotMatch[0], cardCtx);
    const startIdx = CARD_FORM_SOURCE.indexOf('let _nekoPageChannelForCharaSwitch = null;');
    const endIdx = CARD_FORM_SOURCE.indexOf('// 删除猫娘', startIdx);
    vm.runInContext(CARD_FORM_SOURCE.slice(startIdx, endIdx), cardCtx);

    // Optional #4: Even while _workshopCurrentCatgirl is still empty '', recovery summary must populate!
    await pet.win.handleCatgirlSwitch('CatB', 'CatA', { switchRevision: 30 });
    assert.equal(pet.win.appCharacter.needsModelRecovery('CatB'), true);
    assert.equal(cardWin._workshopSwitchRecoveryTarget, 'CatB', '_syncWorkshopRecoverySummary must pick target even when _workshopCurrentCatgirl is empty');
    assert.equal(cardCtx.isCatgirlSwitchRetryable('CatB'), true);

    // Sync card manager snapshot to CatB/30.
    cardCtx.applyWorkshopCurrentCatgirlSnapshot('CatB', 30);

    // Case 2a: Pre-WS failure during cross-window retry must explicitly broadcast retry_failed and settle card manager as error!
    failCharactersFetch = true;
    cardMessages.length = 0;
    const resPreWs = await cardCtx.applyCurrentCatgirlSelection('CatB', { oldCatgirl: 'CatB', oldRevision: 30 });
    assert.equal(resPreWs, 'requested');
    for (let i = 0; i < 12; i++) await new Promise(r => setImmediate(r));
    assert.equal(cardWin._workshopPendingCrossWindowRetry, null, 'pre-WS retry failure must clear pending retry');
    assert.equal(cardMessages.some(m => m.type === 'error'), true, 'pre-WS retry failure must show error message');

    // Case 2b: While retry is in-flight, another card manager's request_catgirl_switch_recovery_state ('snapshot')
    // must NOT prematurely report failure; subsequent recovery confirms success!
    failCharactersFetch = false;
    failModel = false;
    holdModelLoad = true;
    cardMessages.length = 0;
    const resInFlight = await cardCtx.applyCurrentCatgirlSelection('CatB', { oldCatgirl: 'CatB', oldRevision: 30 });
    assert.equal(resInFlight, 'requested');
    for (let i = 0; i < 8; i++) await new Promise(r => setImmediate(r));
    assert.equal(typeof releaseModelLoad, 'function', 'pet retry should be paused inside loadModel');

    const secondCardCh = new FakeBC('neko_page_channel');
    secondCardCh.postMessage({ action: 'request_catgirl_switch_recovery_state', timestamp: Date.now() });
    for (let i = 0; i < 4; i++) await new Promise(r => setImmediate(r));
    assert.notEqual(cardWin._workshopPendingCrossWindowRetry, null, 'snapshot reply must not clear pending retry');
    assert.equal(cardMessages.some(m => m.type === 'error'), false, 'snapshot reply must not trigger premature switchFailed');

    releaseModelLoad();
    holdModelLoad = false;
    for (let i = 0; i < 12; i++) await new Promise(r => setImmediate(r));
    assert.equal(cardWin._workshopPendingCrossWindowRetry, null, 'recovered receipt clears pending retry');
    assert.equal(cardMessages.some(m => m.type === 'success'), true, 'recovered receipt shows switchSuccess');
    assert.equal(followerConnects, 0, '/chat follower must ignore catgirl_switch_recovery_retry');
    secondCardCh.close();

    // Case 2c: When no renderer responds, 60s timeout clears pending retry and reports error!
    const ghostCh = new FakeBC('neko_page_channel');
    ghostCh.postMessage({ action: 'catgirl_switch_recovery_state', source_id: 'gone-tab', catgirl_name: 'CatB', needs_recovery: true, switch_revision: 30, reason: 'roll_forward' });
    cardMessages.length = 0;
    cardTimers.length = 0;
    pet.win.appInterpage.nekoBroadcastChannel.close();
    follower.win.appInterpage.nekoBroadcastChannel.close();
    const resUnanswered = await cardCtx.applyCurrentCatgirlSelection('CatB', { oldCatgirl: 'CatB', oldRevision: 30 });
    assert.equal(resUnanswered, 'requested');
    const timeoutEntry = cardTimers.find(t => !t.cleared && t.ms === 60000);
    assert.ok(timeoutEntry, 'cross-window retry must arm 60s timeout');
    timeoutEntry.fn();
    assert.equal(cardWin._workshopPendingCrossWindowRetry, null, 'timeout must clear pending retry');
    assert.equal(cardMessages.some(m => m.type === 'error'), true, 'timeout must show switchFailed');
    ghostCh.close();
});

test('cloud-pr-review optional #3: watchdog settles returned Promise in post-commit branch while preserving rollback drain contract', async () => {
    // 1. Pre-WS rollback branch: watchdog clears lock immediately while letting callers await retired drain.
    let releaseFetch = null;
    const hRollback = createSwitchHarness({
        initialName: 'CatA',
        fetchImpl: () => new Promise((resolve) => {
            releaseFetch = () => resolve({ ok: true, json: async () => ({ '猫娘': { CatB: { model_type: 'live2d' } } }) });
        }),
    });
    const rollbackPromise = hRollback.win.handleCatgirlSwitch('CatB', 'CatA', { switchRevision: 40 });
    await new Promise(r => setImmediate(r));
    const rollbackWatchdog = hRollback.scheduledTimers.find(t => !t.cleared && t.ms === 45000);
    assert.ok(rollbackWatchdog);
    rollbackWatchdog.fn();
    assert.equal(hRollback.appState.isSwitchingCatgirl, false);
    assert.equal(hRollback.win.lanlan_config.lanlan_name, 'CatA');
    releaseFetch();
    assert.equal(await rollbackPromise, false, 'pre-WS watchdog rollback settles false after retired fetch drains');

    // 2. Post-commit branch (hung unlockAchievement after switchHasCommitted = true)
    const hCommitted = createSwitchHarness({
        initialName: 'CatA',
        fetchImpl: async (url) => {
            if (String(url) === '/api/characters') {
                return { ok: true, json: async () => ({ '猫娘': { CatB: { model_type: 'live2d', _reserved: { character_uid: 'uid-b' } } } }) };
            }
            if (String(url).startsWith('/api/characters/current_live2d_model')) {
                return { ok: true, json: async () => ({ success: true, model_info: { path: '/static/live2d/CatB/CatB.model3.json' } }) };
            }
            return { ok: true, json: async () => ({ success: true }) };
        },
    });
    hCommitted.win.live2dManager = {
        currentModel: null,
        clearEmotion() {},
        setModelVisible() {},
        initPIXI: async () => {},
        loadUserPreferences: async () => [],
        getCurrentModel() { return this.currentModel; },
        removeModel: async () => {},
        loadModel: async function () {
            this.currentModel = { name: 'CatB' };
            return this.currentModel;
        },
        pixi_app: { renderer: {}, ticker: { started: true, stop() {}, start() {}, update() {} } },
    };
    let achievementCalled = false;
    hCommitted.win.unlockAchievement = () => {
        achievementCalled = true;
        return new Promise(() => {});
    };
    const commitPromise = hCommitted.win.handleCatgirlSwitch('CatB', 'CatA', { switchRevision: 41 });
    for (let i = 0; i < 12; i++) await new Promise(r => setImmediate(r));
    assert.equal(achievementCalled, true, 'switch should be paused inside unlockAchievement after P8 commit');
    const commitWatchdog = hCommitted.scheduledTimers.find(t => !t.cleared && t.ms === 45000);
    assert.ok(commitWatchdog);
    commitWatchdog.fn();
    assert.equal(await commitPromise, true, 'post-commit watchdog must immediately settle outer Promise to true');
});

test('Codex P2 & CodeRabbit: rejecting a stale retry clears only pending retry and preserves active recovery state', async () => {
    const FakeBC = createFakeBroadcastBus();
    const pet = createSwitchHarness({
        initialName: 'CatA',
        BroadcastChannel: FakeBC,
        fetchImpl: async (url) => {
            if (String(url) === '/api/characters') {
                return {
                    ok: true,
                    json: async () => ({
                        '猫娘': {
                            CatB: { model_type: 'live2d', _reserved: { character_uid: 'uid-b' } },
                            CatC: { model_type: 'live2d', _reserved: { character_uid: 'uid-c' } },
                        },
                    }),
                };
            }
            if (String(url).startsWith('/api/characters/current_live2d_model')) {
                return { ok: true, json: async () => ({ success: true, model_info: { path: '/static/live2d/x.model3.json' } }) };
            }
            return { ok: true, json: async () => ({ success: true }) };
        },
    });
    pet.win.live2dManager = {
        currentModel: null,
        clearEmotion() {},
        setModelVisible() {},
        initPIXI: async () => {},
        loadUserPreferences: async () => [],
        getCurrentModel() { return this.currentModel; },
        removeModel: async () => {},
        loadModel: async () => { throw new Error('model failed'); },
        pixi_app: { renderer: {}, ticker: { started: true, stop() {}, start() {}, update() {} } },
    };
    mountGuideRelay(pet, {
        isIcebreakerBridgeAction: () => false,
        shouldBypassYuiGuideMessageDedup: () => false,
        isDuplicateMessage: () => false,
        isYuiGuideLifecycleStartAction: () => false,
        isYuiGuideLifecycleScopedAction: () => false,
        isYuiGuideMessageForCurrentLifecycle: () => true,
        isHighVolumeBroadcastChannelAction: () => false,
        getCurrentCharacterName: () => pet.win.lanlan_config.lanlan_name,
        drainPendingYuiGuideChatBridgeQueue: () => {},
    });

    const cardMessages = [];
    const cardDoc = { getElementById() { return null; }, querySelectorAll() { return []; }, createElement(tag) { return createFakeElement(tag); } };
    const cardWin = {
        document: cardDoc,
        _workshopCurrentCatgirl: 'CatB',
        _workshopCurrentCatgirlRevision: 10,
        t: (k) => k,
    };
    cardWin.window = cardWin;
    const cardCtx = vm.createContext({
        window: cardWin,
        document: cardDoc,
        BroadcastChannel: FakeBC,
        console: { log() {}, info() {}, warn() {}, error() {} },
        showMessage(msg, type) { cardMessages.push({ msg, type }); },
        renderCharaCardsView() {},
        fetch: async () => ({ ok: true, json: async () => ({ success: true }) }),
        Number,
        String,
        Date,
        Promise,
        JSON,
        setTimeout,
        clearTimeout,
    });
    const snapshotMatch = CARD_DATA_SOURCE.match(/function applyWorkshopCurrentCatgirlSnapshot[\s\S]*?\n\}/);
    vm.runInContext(snapshotMatch[0], cardCtx);
    const startIdx = CARD_FORM_SOURCE.indexOf('let _nekoPageChannelForCharaSwitch = null;');
    const endIdx = CARD_FORM_SOURCE.indexOf('// 删除猫娘', startIdx);
    vm.runInContext(CARD_FORM_SOURCE.slice(startIdx, endIdx), cardCtx);

    // Case 1 (CodeRabbit): Pet fails on CatB at rev 12; stale preflight retry for CatB at rev 10 arrives.
    // Must end pending retry cleanly WITHOUT clearing Pet's CatB/12 recovery state!
    await pet.win.handleCatgirlSwitch('CatB', 'CatA', { switchRevision: 12 });
    assert.equal(pet.win.appCharacter.needsModelRecovery('CatB'), true);
    assert.equal(cardCtx.isCatgirlSwitchRetryable('CatB'), true);
    cardMessages.length = 0;
    const resStaleSame = await cardCtx.applyCurrentCatgirlSelection('CatB', { oldCatgirl: 'CatB', oldRevision: 10 });
    assert.equal(resStaleSame, 'requested');
    for (let i = 0; i < 6; i++) await new Promise(r => setImmediate(r));
    assert.equal(cardWin._workshopPendingCrossWindowRetry, null, 'superseded retry must clear pending retry');
    assert.equal(cardMessages.some(m => m.type === 'success'), false, 'superseded retry must not show false success');
    assert.equal(cardCtx.isCatgirlSwitchRetryable('CatB'), true, 'CatB/12 recovery state must remain retryable');

    // Case 2 (Codex P2): Pet fails on CatC at rev 13; delayed retry for CatB at rev 12 arrives.
    // Must end CatB pending retry WITHOUT deleting Pet's CatC/13 recovery entry!
    await pet.win.handleCatgirlSwitch('CatC', 'CatB', { switchRevision: 13 });
    assert.equal(pet.win.appCharacter.needsModelRecovery('CatC'), true);
    assert.equal(cardCtx.isCatgirlSwitchRetryable('CatC'), true);
    cardMessages.length = 0;
    const staleSender = new FakeBC('neko_page_channel');
    cardWin._workshopPendingCrossWindowRetry = { name: 'CatB', revision: 12, retryId: 'stale-b-12', timeoutId: null };
    staleSender.postMessage({
        action: 'catgirl_switch_recovery_retry',
        catgirl_name: 'CatB',
        new_catgirl: 'CatB',
        old_catgirl: 'CatB',
        switch_revision: 12,
        retry_id: 'stale-b-12',
        timestamp: Date.now(),
    });
    for (let i = 0; i < 6; i++) await new Promise(r => setImmediate(r));
    assert.equal(cardWin._workshopPendingCrossWindowRetry, null, 'superseded CatB/12 retry clears its pending state');
    assert.equal(cardMessages.some(m => m.type === 'success'), false, 'must not show false success');
    assert.equal(cardCtx.isCatgirlSwitchRetryable('CatC'), true, 'CatC/13 recovery state must NOT be deleted by CatB/12 rejection');
    staleSender.close();
});
