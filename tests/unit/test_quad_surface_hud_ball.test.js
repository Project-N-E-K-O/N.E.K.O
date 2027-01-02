'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

// PR 2 (quad-surface frontend):
//   1. HUD 4C/3B three-tier ask layering (light / words / heavy) & sub_questions child deep links
//   2. HUD reshape (doing / outcome_brief / sticky terminal / dismiss / 5x 25s linger / cross-origin openPowerWindow / plugin views waiting_user)
//   3. Yarn-ball 14px 4-color single-char badge aggregator + hover preview with tasks-only open + goodbye decoupling
//   4. WebSocket forwarding (task_outcome_stage/commit, assistant_response routing, agent_notification merge & content filter modal) + geometry spokenStreamText + 8-locale sync

const { readWebSocketSource, handlerBody } = require('../support/websocket-source.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');

const ASK_SOURCE = flatDomainScript('static/app/app-nekopower-ask.js');
const HUD_SOURCE = fs.readFileSync(path.join(ROOT, 'static/common-ui-hud.js'), 'utf8');
const PLUGIN_VIEWS_SOURCE = fs.readFileSync(path.join(ROOT, 'frontend/app-shell/src/features/app-plugin-views.ts'), 'utf8');
const { readMigratedPartSource, chatHostContext, runMigratedPartInContext } = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));
const AGENT_SOURCE = flatDomainScript('static/app/app-agent.js');
const WS_SOURCE = readWebSocketSource();
const DOCK_SOURCE = readMigratedPartSource('static/app/app-react-chat-window/minimize-and-idle-dock.js', { repoRoot: ROOT });
const GEOMETRY_SOURCE = readMigratedPartSource('static/app/app-react-chat-window/geometry-and-messages.js', { repoRoot: ROOT });
const INDEX_CSS = fs.readFileSync(path.join(ROOT, 'static/css/index.css'), 'utf8');

class MiniNode {
    constructor(tagName) {
        this.tagName = String(tagName || 'div').toUpperCase();
        this.id = '';
        this.className = '';
        this.type = '';
        this.textContent = '';
        this.value = '';
        this.title = '';
        this.hidden = false;
        this.disabled = false;
        this.inert = false;
        this.scrollTop = 0;
        this.offsetHeight = 24;
        this.offsetWidth = 240;
        this.style = {
            setProperty(k, v) { this[k] = String(v); },
            removeProperty(k) { delete this[k]; },
        };
        this.dataset = {};
        this.attributes = new Map();
        this.children = [];
        this.listeners = new Map();
        this.parentNode = null;
        this.isConnected = true;
        const classes = new Set();
        this.classList = {
            add: (c) => classes.add(c),
            remove: (c) => classes.delete(c),
            toggle: (c, force) => {
                if (force === undefined) {
                    if (classes.has(c)) classes.delete(c); else classes.add(c);
                } else if (force) classes.add(c); else classes.delete(c);
            },
            contains: (c) => classes.has(c),
        };
    }
    get childNodes() { return this.children; }
    get firstChild() { return this.children[0] || null; }
    get firstElementChild() { return this.children[0] || null; }
    get nextSibling() {
        if (!this.parentNode) return null;
        const idx = this.parentNode.children.indexOf(this);
        return idx >= 0 ? (this.parentNode.children[idx + 1] || null) : null;
    }
    set innerHTML(html) {
        // Minimal parser for static view template snippets
        this.children = [];
        if (String(html).includes('neko-minimized-tasks')) {
            const close = new MiniNode('button');
            close.className = 'icon-button neko-minimized-message-close';
            const tasks = new MiniNode('div');
            tasks.className = 'neko-minimized-tasks';
            tasks.hidden = true;
            const copy = new MiniNode('div');
            copy.className = 'neko-minimized-message-copy';
            const textBlock = new MiniNode('div');
            textBlock.className = 'message-block-text';
            copy.appendChild(textBlock);
            this.appendChild(close);
            this.appendChild(tasks);
            this.appendChild(copy);
        } else {
            this.textContent = String(html);
        }
    }
    appendChild(child) {
        if (child.parentNode) child.remove();
        child.parentNode = this;
        this.children.push(child);
        return child;
    }
    append(...nodes) {
        for (const n of nodes) this.appendChild(n);
    }
    insertBefore(child, before) {
        if (child.parentNode) child.remove();
        child.parentNode = this;
        const idx = before ? this.children.indexOf(before) : -1;
        if (idx < 0) this.children.push(child);
        else this.children.splice(idx, 0, child);
        return child;
    }
    replaceChild(next, old) {
        const idx = this.children.indexOf(old);
        if (idx >= 0) {
            old.parentNode = null;
            next.parentNode = this;
            this.children[idx] = next;
        }
        return old;
    }
    remove() {
        if (this.parentNode) {
            this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
            this.parentNode = null;
        }
    }
    setAttribute(name, val) {
        const str = String(val);
        this.attributes.set(name, str);
        if (name.startsWith('data-')) {
            const camel = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
            this.dataset[camel] = str;
        }
    }
    getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
    removeAttribute(name) {
        this.attributes.delete(name);
        if (name.startsWith('data-')) {
            const camel = name.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
            delete this.dataset[camel];
        }
    }
    hasAttribute(name) { return this.attributes.has(name); }
    toggleAttribute(name, force) {
        const next = force === undefined ? !this.hasAttribute(name) : Boolean(force);
        if (next) this.setAttribute(name, '');
        else this.removeAttribute(name);
        return next;
    }
    addEventListener(type, fn) {
        if (!this.listeners.has(type)) this.listeners.set(type, []);
        this.listeners.get(type).push(fn);
    }
    removeEventListener(type, fn) {
        if (!this.listeners.has(type)) return;
        this.listeners.set(type, this.listeners.get(type).filter((f) => f !== fn));
    }
    dispatchEvent(event) {
        const list = this.listeners.get(event.type) || [];
        for (const fn of list) fn(event);
        return true;
    }
    click() {
        if (this.disabled) return;
        this.dispatchEvent({ type: 'click', stopPropagation() {}, preventDefault() {} });
    }
    contains(target) {
        if (target === this) return true;
        return this.children.some((c) => c.contains(target));
    }
    matches() { return false; }
    getBoundingClientRect() { return { left: 100, right: 151, top: 200, bottom: 251, width: 51, height: 51 }; }
    all() {
        return this.children.flatMap((c) => [c].concat(c.all()));
    }
    _matchesSimple(selector) {
        if (selector.startsWith('#')) return this.id === selector.slice(1);
        if (selector.startsWith('.')) {
            const cls = selector.slice(1);
            return String(this.className).split(/\s+/).includes(cls);
        }
        if (selector.startsWith('[')) {
            const m = selector.match(/^\[([^=\]]+)(?:="([^"]*)")?\]$/);
            if (!m) return false;
            const [, attr, expected] = m;
            if (attr.startsWith('data-')) {
                const camel = attr.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
                const val = this.dataset[camel] !== undefined ? this.dataset[camel] : this.getAttribute(attr);
                return expected === undefined ? val != null : String(val) === expected;
            }
            return expected === undefined ? this.hasAttribute(attr) : this.getAttribute(attr) === expected;
        }
        return this.tagName === selector.toUpperCase();
    }
    querySelectorAll(selector) {
        return this.all().filter((node) => node._matchesSimple(selector));
    }
    querySelector(selector) {
        return this.querySelectorAll(selector)[0] || null;
    }
}

class FakeCustomEvent {
    constructor(type, init = {}) {
        this.type = type;
        this.detail = init.detail;
    }
}

function loadAskModule(extraWindow = {}) {
    const fetchCalls = [];
    const timers = [];
    const windowListeners = new Map();
    const document = {
        createElement: (tag) => new MiniNode(tag),
        querySelector: () => null,
        querySelectorAll: () => [],
    };
    const win = Object.assign({
        addEventListener(type, fn) {
            if (!windowListeners.has(type)) windowListeners.set(type, []);
            windowListeners.get(type).push(fn);
        },
        dispatchEvent() { return true; },
        safeT: (key, fallback) => fallback,
        i18next: { language: 'zh-CN' },
    }, extraWindow);
    const ctx = vm.createContext({
        window: win,
        document,
        console,
        Promise,
        Date,
        Map,
        Set,
        Object,
        Array,
        String,
        Boolean,
        Number,
        JSON,
        setTimeout(fn, ms) {
            const id = timers.length + 1;
            timers.push({ id, fn, ms, cleared: false });
            return id;
        },
        clearTimeout(id) {
            const t = timers.find((x) => x.id === id);
            if (t) t.cleared = true;
        },
        fetch: async (url, init) => {
            fetchCalls.push({ url, init, body: init && init.body ? JSON.parse(init.body) : null });
            return { ok: true, status: 200, json: async () => ({ ok: true }) };
        },
    });
    vm.runInContext(ASK_SOURCE, ctx, { filename: 'app-nekopower-ask.js' });
    return { ask: win.NekoPowerAsk, win, fetchCalls, timers };
}

function loadHudAndAsk(extraWindow = {}) {
    const body = new MiniNode('body');
    const head = new MiniNode('head');
    const windowListeners = new Map();
    const dispatchedEvents = [];
    const openedCalls = [];
    const timers = [];
    const document = {
        baseURI: 'http://127.0.0.1:48911/',
        body,
        head,
        addEventListener() {},
        removeEventListener() {},
        createElement: (tag) => new MiniNode(tag),
        createTextNode: (txt) => ({ nodeType: 3, textContent: txt, parentNode: null, remove() {} }),
        getElementById: (id) => body.querySelector('#' + id),
        querySelector: (sel) => body.querySelector(sel),
        querySelectorAll: (sel) => body.querySelectorAll(sel),
    };
    const makePopupWin = () => ({
        closed: false,
        focused: 0,
        posted: [],
        location: { href: '' },
        focus() { this.focused += 1; },
        postMessage(msg, origin) { this.posted.push({ msg, origin }); },
    });
    const win = Object.assign({
        innerWidth: 1600,
        innerHeight: 900,
        location: { href: 'http://127.0.0.1:48911/', origin: 'http://127.0.0.1:48911' },
        localStorage: { getItem: () => null, setItem() {} },
        addEventListener(type, fn) {
            if (!windowListeners.has(type)) windowListeners.set(type, []);
            windowListeners.get(type).push(fn);
        },
        removeEventListener() {},
        dispatchEvent(ev) {
            dispatchedEvents.push(ev);
            for (const fn of windowListeners.get(ev.type) || []) fn(ev);
            return true;
        },
        open(url, name, features) {
            const w = makePopupWin();
            openedCalls.push({ how: 'open', url, name, features, win: w });
            return w;
        },
        openOrFocusWindow(url, name, features, options) {
            const w = makePopupWin();
            openedCalls.push({ how: 'openOrFocusWindow', url, name, features, options, win: w });
            return w;
        },
        safeT: (key, fallback) => fallback,
        t: (key) => key,
        i18next: { language: 'zh-CN' },
    }, extraWindow);
    const ctx = vm.createContext({
        window: win,
        document,
        localStorage: win.localStorage,
        URL,
        CustomEvent: FakeCustomEvent,
        console,
        Promise,
        Date,
        Map,
        Set,
        Object,
        Array,
        String,
        Boolean,
        Number,
        Math,
        JSON,
        screen: { width: 1920, height: 1080 },
        navigator: { userAgent: 'node' },
        performance: { now: () => 0 },
        requestAnimationFrame: (fn) => { fn(); return 0; },
        cancelAnimationFrame: () => {},
        setTimeout(fn, ms) {
            const id = timers.length + 1;
            timers.push({ id, fn, ms, cleared: false });
            return id;
        },
        clearTimeout(id) {
            const t = timers.find((x) => x.id === id);
            if (t) t.cleared = true;
        },
        fetch: async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) }),
    });
    vm.runInContext(ASK_SOURCE, ctx, { filename: 'app-nekopower-ask.js' });
    vm.runInContext(HUD_SOURCE, ctx, { filename: 'common-ui-hud.js' });
    return { win, body, document, dispatchedEvents, openedCalls, timers, windowListeners };
}

// =========================================================================
// 1. HUD 4C + 3B Three-Tier Ask Layering
// =========================================================================

test('4C/3B tier classification cleanly separates light, words, and heavy questions', () => {
    const { ask } = loadAskModule();

    // Tier 1: light
    assert.equal(ask.classifyHudTier({
        id: 'q1', options: ['once', 'deny'], line: 'Run ls -la', detail: { command: 'ls -la' }
    }), 'light');
    assert.equal(ask.classifyHudTier({
        id: 'q2', kind: 'confirmation', question: 'Confirm delete temp file?'
    }), 'light');
    assert.equal(ask.classifyHudTier({
        id: 'q3', kind: 'questions', questions: [{ question: 'Pick env?', options: [{ label: 'dev' }, { label: 'prod' }], multi_select: false }]
    }), 'light');

    // Tier 2: words exception
    assert.equal(ask.classifyHudTier({
        id: 'q4', kind: 'report', question: 'What API key alias should I use?'
    }), 'words');
    assert.equal(ask.classifyHudTier({
        id: 'q5', kind: 'questions', questions: [{ question: 'Describe desired color', options: [] }]
    }), 'words');

    // Tier 3: heavy
    assert.equal(ask.classifyHudTier({
        id: 'q6', kind: 'questions', plan_approval: true, plan_text: '# Plan\n1. Step A',
        questions: [{ question: 'Approve plan?', options: [{ label: 'Approve', role: 'approve' }, { label: 'Revise', role: 'revise' }] }]
    }), 'heavy');
    assert.equal(ask.classifyHudTier({
        id: 'q7', options: ['always', 'once', 'deny'], line: 'Install packages', category: 'plugin_dependencies',
        detail: { command: 'pip install httpx' }
    }), 'heavy');
    assert.equal(ask.classifyHudTier({
        id: 'q8', options: ['once', 'deny'], line: 'Schedule cron', category: 'cron_schedule',
        detail: { command: 'echo hi' }
    }), 'heavy');
    assert.equal(ask.classifyHudTier({
        id: 'q9', options: ['always', 'once', 'deny'], line: 'Run long script',
        detail: { command: 'a'.repeat(90) }
    }), 'heavy');
    assert.equal(ask.classifyHudTier({
        id: 'q10', options: ['always', 'once', 'deny'], line: 'Cut line', line_cut: true, detail: {}
    }), 'heavy');
    assert.equal(ask.classifyHudTier({
        id: 'q11', kind: 'questions', questions: [{ question: 'Pick features', options: [{ label: 'A' }, { label: 'B' }], multi_select: true }]
    }), 'heavy');
    assert.equal(ask.classifyHudTier({
        id: 'q12', kind: 'questions', questions: [
            { question: 'Q1', options: [{ label: 'A' }] },
            { question: 'Q2', options: [{ label: 'B' }] },
        ]
    }), 'heavy');
});

test('4C/3B render: light has zero input, words has input+send+detail and NO deny, heavy collapses with focusChat & detail', async () => {
    const openedRefs = [];
    const focusedCalls = [];
    const webOpened = [];
    const { ask, win, fetchCalls } = loadAskModule({
        AgentHUD: { openPowerWindow(ref) { openedRefs.push(ref); } },
        nekoPet: { focusChatWindow(opts) { focusedCalls.push(opts); } },
        reactChatWindowHost: { openWindow(opts) { webOpened.push(opts); } },
    });

    // Tier 1: light confirmation -> zero input, yes/no buttons submit directly
    const lightBox = ask.render({
        taskId: 'c_light',
        question: { id: 'ql', kind: 'confirmation', question: 'Proceed?' },
    });
    assert.equal(lightBox.dataset.tier, 'light');
    assert.equal(lightBox.querySelector('.task-ask-input'), null);
    assert.equal(typeof lightBox.settle, 'function');
    lightBox.querySelector('[data-confirm="yes"]').click();
    await new Promise((r) => setImmediate(r));
    assert.equal(fetchCalls.length, 1);
    assert.equal(fetchCalls[0].body.choice, 'yes');

    // Tier 2: words -> 1-line input + [Send] + [Details], NEVER [Deny]
    const wordsBox = ask.render({
        taskId: 'c_words',
        question: { id: 'qw', kind: 'report', question: 'Which branch?' },
    });
    assert.equal(wordsBox.dataset.tier, 'words');
    assert.ok(wordsBox.querySelector('.task-ask-input'));
    assert.ok(wordsBox.querySelector('[data-ask-send="true"]'));
    assert.ok(wordsBox.querySelector('[data-ask-action="open-detail"]'));
    assert.equal(wordsBox.querySelector('[data-choice="deny"]'), null);
    assert.equal(wordsBox.querySelector('[data-confirm="no"]'), null);
    wordsBox.querySelector('[data-ask-action="open-detail"]').click();
    assert.deepEqual(JSON.parse(JSON.stringify(openedRefs.at(-1))), { page: 'commission', commission: 'c_words', tab: 'overview' });

    // Tier 3: heavy planApproval -> no <pre>, no input, [focus-chat] prefers nekoPet.focusChatWindow, [open-detail] uses plan tab
    const planBox = ask.render({
        taskId: 'c_plan',
        question: {
            id: 'qp', kind: 'questions', plan_approval: true, plan_summary: 'Refactor auth',
            plan_text: '# Full Plan\n1. Step one\n2. Step two',
            questions: [{ question: 'Approve?', options: [{ label: 'Approve', role: 'approve' }, { label: 'Revise', role: 'revise' }] }]
        },
    });
    assert.equal(planBox.dataset.tier, 'heavy');
    assert.equal(planBox.querySelector('pre'), null);
    assert.equal(planBox.querySelector('.task-ask-input'), null);
    planBox.querySelector('[data-ask-action="focus-chat"]').click();
    assert.equal(focusedCalls.length, 1);
    assert.equal(focusedCalls[0].taskId, 'c_plan');
    assert.equal(focusedCalls[0].reason, 'heavy_ask');
    planBox.querySelector('[data-ask-action="open-detail"]').click();
    assert.deepEqual(JSON.parse(JSON.stringify(openedRefs.at(-1))), { page: 'commission', commission: 'c_plan', tab: 'plan' });

    // Fallback to Web reactChatWindowHost.openWindow when nekoPet.focusChatWindow is absent
    delete win.nekoPet;
    planBox.querySelector('[data-ask-action="focus-chat"]').click();
    assert.deepEqual(JSON.parse(JSON.stringify(webOpened)), [{ source: 'user' }]);

    // Heavy permission includes optional [Deny], protected by settle()
    const heavyPermBox = ask.render({
        taskId: 'c_perm',
        settle: true,
        question: {
            id: 'qhp', options: ['always', 'once', 'deny'], category: 'plugin_dependencies',
            line: 'Install deps', detail: { command: 'pip install foo' }
        },
    });
    assert.equal(heavyPermBox.dataset.tier, 'heavy');
    assert.equal(heavyPermBox.querySelector('pre'), null);
    const denyBtn = heavyPermBox.querySelector('[data-choice="deny"]');
    assert.ok(denyBtn);
    assert.equal(denyBtn.disabled, true, 'deny button waits during settle');
    assert.equal(heavyPermBox.querySelector('[data-ask-action="focus-chat"]').disabled, false, 'navigation stays clickable');
    // Tier 1: light permission MUST wrap full command & cwd without ellipsis/line-clamp truncation (security P2)
    const lightPermBox = ask.render({
        taskId: 'c_light_perm',
        question: {
            id: 'qlp',
            kind: 'permission',
            category: 'run_command',
            options: ['always', 'session', 'once', 'deny'],
            line: 'run the command npm test && curl https://example.com/ok',
            detail: { command: 'npm test && curl https://example.com/ok', cwd: '/workspace/very/deep/project/directory' },
        },
    });
    assert.equal(lightPermBox.dataset.tier, 'light');
    assert.equal(lightPermBox.querySelector('.task-ask-input'), null);
    const permLine = lightPermBox.querySelector('.task-ask-line');
    assert.equal(permLine.style.overflowWrap, 'anywhere');
    assert.equal(permLine.style.overflow, undefined);
    assert.equal(permLine.style.webkitLineClamp, undefined);
    assert.equal(permLine.style.whiteSpace, undefined);
    assert.equal(permLine.style.textOverflow, undefined);
    const permCwd = lightPermBox.querySelector('.task-ask-cwd');
    assert.ok(permCwd);
    assert.equal(permCwd.style.overflowWrap, 'anywhere');
    assert.equal(permCwd.style.overflow, undefined);
    assert.equal(permCwd.style.whiteSpace, undefined);
    assert.equal(permCwd.style.textOverflow, undefined);

    // Legacy Electron Pet multi-window shell without nekoPet.focusChatWindow hides dead [Open chat] button
    const legacyPet = loadAskModule({
        __NEKO_MULTI_WINDOW__: true,
        location: { pathname: '/' },
        nekoPet: {},
        reactChatWindowHost: { openWindow() { throw new Error('must not open in-page chat on Pet'); } },
    });
    const legacyHeavyBox = legacyPet.ask.render({
        taskId: 'c_legacy_pet',
        question: {
            id: 'ql_heavy',
            kind: 'permission',
            category: 'plugin_dependencies',
            options: ['once', 'deny'],
            line: 'Install deps',
            detail: { command: 'pip install foo' },
        },
    });
    assert.equal(legacyHeavyBox.dataset.tier, 'heavy');
    assert.equal(legacyHeavyBox.querySelector('[data-ask-action="focus-chat"]'), null, 'no dead focus-chat button on legacy Pet');
    assert.ok(legacyHeavyBox.querySelector('[data-ask-action="open-detail"]'), 'detail link still offered');
    assert.ok(legacyHeavyBox.querySelector('[data-choice="deny"]'), 'deny still offered');
});

// =========================================================================
// 2. HUD Reshape, Sub-Questions Child Deep Link, OpenPowerWindow, 25s Linger
// =========================================================================

test('AgentHUD.openPowerWindow replays pending ref on verified ready handshake, uses postMessage on ready handle, and preserves no-arg reuse', () => {
    const { win, openedCalls, windowListeners } = loadHudAndAsk();

    // Unopened deep link constructs trailing-slash-free redirect URL with ref query params
    const opened = win.AgentHUD.openPowerWindow({
        page: 'commission', commission: 'c_99', familiar: 's_1', project: 'demo', tab: 'diff'
    });
    assert.equal(openedCalls.length, 1);
    const firstUrl = new URL(openedCalls[0].url);
    assert.equal(firstUrl.pathname, '/api/agent/user_plugin/dashboard');
    assert.equal(firstUrl.searchParams.get('page'), 'commission');
    assert.equal(firstUrl.searchParams.get('commission'), 'c_99');
    assert.equal(firstUrl.searchParams.get('familiar'), 's_1');
    assert.equal(firstUrl.searchParams.get('project'), 'demo');
    assert.equal(firstUrl.searchParams.get('tab'), 'diff');
    assert.equal(firstUrl.searchParams.get('yui_opener_origin'), 'http://127.0.0.1:48911');

    // Spoofed ready message from another source is ignored and does not leak pending ref
    for (const fn of windowListeners.get('message') || []) {
        fn({ source: {}, origin: 'http://evil.invalid', data: { type: 'neko:power_dashboard_ready' } });
    }
    assert.equal(opened.posted.length, 0);

    // Updating target while newly opened window is still booting replaces pending ref without reloading
    const stillBooting = win.AgentHUD.openPowerWindow({
        page: 'commission', commission: 'c_99b', tab: 'trace'
    });
    assert.equal(stillBooting, opened);
    assert.equal(openedCalls.length, 1);
    assert.equal(opened.posted.length, 0);

    // Authentic ready handshake from opened console caches dashboardOrigin AND immediately flushes pending ref
    for (const fn of windowListeners.get('message') || []) {
        fn({ source: opened, origin: 'http://127.0.0.1:48916', data: { type: 'neko:power_dashboard_ready' } });
    }
    assert.deepEqual(JSON.parse(JSON.stringify(opened.posted)), [{
        msg: { type: 'neko:navigate_power', ref: { page: 'commission', commission: 'c_99b', tab: 'trace' } },
        origin: 'http://127.0.0.1:48916',
    }]);

    // A duplicate ready message after pending ref is flushed does NOT replay it again
    for (const fn of windowListeners.get('message') || []) {
        fn({ source: opened, origin: 'http://127.0.0.1:48916', data: { type: 'neko:power_dashboard_ready' } });
    }
    assert.equal(opened.posted.length, 1);

    // Subsequent deep link reuses window via cross-origin postMessage without reload
    const reused = win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c_100', tab: 'plan' });
    assert.equal(reused, opened);
    assert.equal(openedCalls.length, 1, 'no new window.open/openOrFocusWindow call');
    assert.deepEqual(JSON.parse(JSON.stringify(opened.posted)), [
        {
            msg: { type: 'neko:navigate_power', ref: { page: 'commission', commission: 'c_99b', tab: 'trace' } },
            origin: 'http://127.0.0.1:48916',
        },
        {
            msg: { type: 'neko:navigate_power', ref: { page: 'commission', commission: 'c_100', tab: 'plan' } },
            origin: 'http://127.0.0.1:48916',
        },
    ]);

    // No-arg call still preserves navigateOnReuse: false
    win.AgentHUD.openPowerWindow();
    assert.equal(openedCalls.length, 2);
    assert.equal(openedCalls[1].options.navigateOnReuse, false);

    // Pre-existing console handle (e.g. from side panel) WITHOUT verified ready handshake must NOT drop postMessage:
    // even if same-origin location.origin or NEKO_USER_PLUGIN_BASE is readable, it takes URL navigation + ready replay.
    const unreadyExisting = { closed: false, posted: [], focus() {}, location: { origin: 'http://127.0.0.1:48911' }, postMessage(msg, origin) { this.posted.push({ msg, origin }); } };
    win._openedWindows.neko_plugin_dashboard = unreadyExisting;
    win.NEKO_USER_PLUGIN_BASE = 'http://127.0.0.1:48916';
    const beforeCount = openedCalls.length;
    const navigated = win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c_unready', tab: 'overview' });
    assert.equal(unreadyExisting.posted.length, 0, 'must not postMessage before matching window completes ready handshake');
    assert.equal(openedCalls.length, beforeCount + 1, 'falls back to URL navigation when handle is not ready');
    for (const fn of windowListeners.get('message') || []) {
        fn({ source: navigated, origin: 'http://127.0.0.1:48916', data: { type: 'neko:power_dashboard_ready' } });
    }
    assert.deepEqual(JSON.parse(JSON.stringify(navigated.posted)), [{
        msg: { type: 'neko:navigate_power', ref: { page: 'commission', commission: 'c_unready', tab: 'overview' } },
        origin: 'http://127.0.0.1:48916',
    }]);
});

test('AgentHUD invalidates dashboard ready handshake on forceReloadOnReuse and replays pending detail ref after reload ready', () => {
    const { win, body, document, openedCalls, windowListeners } = loadHudAndAsk();
    win.AgentHUD._createToggleItem = () => document.createElement('div');
    win.AgentHUD._createSidePanelContainer = () => document.createElement('div');
    win.AgentHUD._attachSidePanelHover = () => {};
    const popup = document.createElement('div');
    body.appendChild(popup);
    win.AgentHUD._createAgentPopupContent(popup);

    // 1. Open dashboard via detail ref and complete initial ready handshake
    const handle = win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c_before', tab: 'overview' });
    const replacedUrls = [];
    handle.location = {
        replace(url) { replacedUrls.push(url); },
        href: '',
    };
    for (const fn of windowListeners.get('message') || []) {
        fn({ source: handle, origin: 'http://127.0.0.1:48916', data: { type: 'neko:power_dashboard_ready' } });
    }
    assert.equal(handle.posted.length, 1);

    // 2. Click side-panel management button (forceReloadOnReuse: true -> location.replace on same handle)
    const mgmtBtn = body.querySelector('#neko-sidepanel-action-agent-user-plugin-management-panel');
    assert.ok(mgmtBtn, 'management panel side button rendered');
    mgmtBtn.click();
    assert.equal(replacedUrls.length, 1, 'forceReloadOnReuse called location.replace on existing handle');

    // 3. Before the reloaded document sends a fresh ready event, click a detail link:
    //    must NOT use stale handshake to postMessage, must navigate & queue pending ref instead.
    const openedBefore = openedCalls.length;
    const postedBefore = handle.posted.length;
    const reopened = win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c_after_reload', tab: 'diff' });
    assert.equal(handle.posted.length, postedBefore, 'must not drop postMessage against stale pre-reload handshake');
    assert.equal(openedCalls.length, openedBefore + 1, 'falls back to URL navigation while reloaded window is booting');

    // 4. New ready handshake arrives -> pending ref is immediately replayed to the reloaded window
    for (const fn of windowListeners.get('message') || []) {
        fn({ source: reopened, origin: 'http://127.0.0.1:48916', data: { type: 'neko:power_dashboard_ready' } });
    }
    assert.deepEqual(JSON.parse(JSON.stringify(reopened.posted)), [{
        msg: { type: 'neko:navigate_power', ref: { page: 'commission', commission: 'c_after_reload', tab: 'diff' } },
        origin: 'http://127.0.0.1:48916',
    }]);
});

test('AgentHUD invalidates dashboard ready handshake on authentic neko:power_dashboard_unloading and replays pending detail ref after reload ready', () => {
    const { win, openedCalls, windowListeners } = loadHudAndAsk();

    // 1. Open dashboard and complete initial ready handshake
    const handle = win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c_init', tab: 'overview' });
    for (const fn of windowListeners.get('message') || []) {
        fn({ source: handle, origin: 'http://127.0.0.1:48916', data: { type: 'neko:power_dashboard_ready' } });
    }
    assert.equal(handle.posted.length, 1);

    // 2. Spoofed unloading message (wrong source or wrong origin) is ignored -> ready handle still reuses postMessage
    for (const fn of windowListeners.get('message') || []) {
        fn({ source: {}, origin: 'http://127.0.0.1:48916', data: { type: 'neko:power_dashboard_unloading' } });
        fn({ source: handle, origin: 'http://evil.invalid', data: { type: 'neko:power_dashboard_unloading' } });
    }
    win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c_still_ready', tab: 'trace' });
    assert.equal(handle.posted.length, 2, 'spoofed unloading did not clear verified handshake');

    // 3. Authentic unloading message (console self-refresh / pagehide) clears verified handshake
    for (const fn of windowListeners.get('message') || []) {
        fn({ source: handle, origin: 'http://127.0.0.1:48916', data: { type: 'neko:power_dashboard_unloading' } });
    }

    // 4. Click detail link before new ready arrives -> must NOT postMessage against stale handshake, caches pending ref
    const openedBefore = openedCalls.length;
    const postedBefore = handle.posted.length;
    const reloaded = win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c_self_reloaded', tab: 'plan' });
    assert.equal(handle.posted.length, postedBefore, 'no stale postMessage during console self-refresh');
    assert.equal(openedCalls.length, openedBefore + 1, 'navigates and caches pending detail ref');

    // 5. Fresh ready arrives after reload -> pending detail ref is immediately replayed
    for (const fn of windowListeners.get('message') || []) {
        fn({ source: reloaded, origin: 'http://127.0.0.1:48916', data: { type: 'neko:power_dashboard_ready' } });
    }
    assert.deepEqual(JSON.parse(JSON.stringify(reloaded.posted)), [{
        msg: { type: 'neko:navigate_power', ref: { page: 'commission', commission: 'c_self_reloaded', tab: 'plan' } },
        origin: 'http://127.0.0.1:48916',
    }]);
});

test('AgentHUD.openPowerWindow falls back to URL navigation once booting handshake exceeds 8s timeout', () => {
    const originalNow = Date.now;
    let fakeNow = 1_700_000_000_000;
    Date.now = () => fakeNow;
    try {
        const { win, openedCalls, windowListeners } = loadHudAndAsk();

        // 1. Open dashboard (never sends neko:power_dashboard_ready, e.g. error page or non-loopback host)
        const handle = win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c_t1', tab: 'overview' });
        assert.equal(openedCalls.length, 1);

        // 2. Within 8s (e.g. +3s), second click coalesces pending ref without reopening/reloading URL
        fakeNow += 3000;
        const coalesced = win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c_t2', tab: 'trace' });
        assert.equal(coalesced, handle);
        assert.equal(openedCalls.length, 1, 'within 8s timeout, second click updates pending ref without reloading');

        // 3. Past 8s timeout (total +8000ms since initial open), click falls back to fresh URL navigation
        fakeNow += 5000;
        const recovered = win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c_t3', tab: 'diff' });
        assert.equal(openedCalls.length, 2, 'past 8s timeout, falls back to URL navigation to self-heal');
        const retryUrl = new URL(openedCalls[1].url);
        assert.equal(retryUrl.pathname, '/api/agent/user_plugin/dashboard');
        assert.equal(retryUrl.searchParams.get('commission'), 'c_t3');
        assert.equal(retryUrl.searchParams.get('tab'), 'diff');
        assert.equal(openedCalls[1].options.navigateOnReuse, true);

        // 4. If the recovered window later completes ready handshake, it delivers c_t3 (not stale c_t2)
        for (const fn of windowListeners.get('message') || []) {
            fn({ source: recovered, origin: 'http://127.0.0.1:48916', data: { type: 'neko:power_dashboard_ready' } });
        }
        assert.deepEqual(JSON.parse(JSON.stringify(recovered.posted)), [{
            msg: { type: 'neko:navigate_power', ref: { page: 'commission', commission: 'c_t3', tab: 'diff' } },
            origin: 'http://127.0.0.1:48916',
        }]);
    } finally {
        Date.now = originalNow;
    }
});

test('AgentHUD.openPowerWindow supports plugin page deep link via redirect URL and ready postMessage', () => {
    const { win, openedCalls, windowListeners } = loadHudAndAsk();

    const opened = win.AgentHUD.openPowerWindow({ page: 'plugin', plugin: '  lifekit  ' });
    assert.equal(openedCalls.length, 1);
    const url = new URL(openedCalls[0].url);
    assert.equal(url.pathname, '/api/agent/user_plugin/dashboard');
    assert.equal(url.searchParams.get('page'), 'plugin');
    assert.equal(url.searchParams.get('plugin'), 'lifekit');

    for (const fn of windowListeners.get('message') || []) {
        fn({ source: opened, origin: 'http://127.0.0.1:48916', data: { type: 'neko:power_dashboard_ready' } });
    }
    assert.deepEqual(JSON.parse(JSON.stringify(opened.posted)), [{
        msg: { type: 'neko:navigate_power', ref: { page: 'plugin', plugin: 'lifekit' } },
        origin: 'http://127.0.0.1:48916',
    }]);

    win.AgentHUD.openPowerWindow({ page: 'plugin', plugin: 'mcp_adapter' });
    assert.equal(openedCalls.length, 1);
    assert.deepEqual(JSON.parse(JSON.stringify(opened.posted[1])), {
        msg: { type: 'neko:navigate_power', ref: { page: 'plugin', plugin: 'mcp_adapter' } },
        origin: 'http://127.0.0.1:48916',
    });
});

test('AgentHUD.openPowerWindow has a window of its own for the agency, beside the one of the console', () => {
    const { win, openedCalls, windowListeners } = loadHudAndAsk();
    const tell = (source, type) => {
        for (const fn of windowListeners.get('message') || []) fn({ source, origin: 'http://127.0.0.1:48916', data: { type } });
    };
    const sent = (each) => JSON.parse(JSON.stringify(each.posted.map(({ msg }) => msg.ref)));
    const asked = ({ url }) => {
        const { pathname, searchParams } = new URL(url);
        return [pathname, ...[...searchParams.keys()].filter((key) => key !== 'yui_opener_origin').map((key) => `${key}=${searchParams.get(key)}`)];
    };

    const agency = win.AgentHUD.openPowerWindow({ page: 'agency', familiar: ' s1 ' });
    assert.equal(openedCalls[0].name, 'neko_agency');
    assert.deepEqual(asked(openedCalls[0]), ['/api/agent/user_plugin/dashboard', 'page=agency', 'familiar=s1']);
    const consoleWindow = win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c1', tab: 'overview' });
    assert.equal(openedCalls[1].name, 'neko_plugin_dashboard');

    // Each is told where to go once it is there itself; the other's word does not count for it.
    tell(consoleWindow, 'neko:power_dashboard_ready');
    assert.deepEqual(sent(agency), []);
    tell(agency, 'neko:power_dashboard_ready');
    assert.deepEqual(sent(agency), [{ page: 'agency', familiar: 's1' }]);
    assert.deepEqual(sent(consoleWindow), [{ page: 'commission', commission: 'c1', tab: 'overview' }]);

    // Another familiar: it goes there by itself, without being loaded anew. What was typed there stays.
    win.AgentHUD.openPowerWindow({ page: 'agency', familiar: 's2' });
    assert.deepEqual(sent(agency).at(-1), { page: 'agency', familiar: 's2' });
    assert.equal(openedCalls.length, 2);

    // Nobody named: it only comes to the front, and stays at what it shows. The shell goes by `page` standing alone.
    win.AgentHUD.openPowerWindow({ page: 'agency' });
    assert.equal(sent(agency).length, 2);
    assert.deepEqual([openedCalls[2].name, openedCalls[2].options.navigateOnReuse], ['neko_agency', false]);
    assert.deepEqual(asked(openedCalls[2]), ['/api/agent/user_plugin/dashboard', 'page=agency']);

    // The console is loaded anew: nothing is lost of the other.
    tell(consoleWindow, 'neko:power_dashboard_unloading');
    win._openedWindows.neko_agency = agency;
    win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c2', tab: 'overview' });
    assert.equal(openedCalls.length, 4);
    assert.equal(consoleWindow.posted.length, 1);
});

test('HUD rows show doing / outcome_brief, sticky terminal tasks persist until dismissed, and sub_questions bind child ID', async () => {
    const { win } = loadHudAndAsk();
    const openedRefs = [];
    win.AgentHUD.openPowerWindow = (ref) => { openedRefs.push(ref); return {}; };

    win._agentTaskMap = new Map([
        ['c_parent', {
            id: 'c_parent',
            type: 'task_agent',
            status: 'running',
            doing: '运行 pytest · test_auth.py',
            params: { description: '修复登录校验' },
            familiar: { session_id: 's1', preset: 'worker', title: '小码', level: 4, leveled: false, reached: null },
            sub_questions: [{
                id: 'c_child_01',
                name: '小测',
                title: '跑回归单测',
                question: { id: 'q_sub', kind: 'report', question: '继续吗？' },
                commission_ref: { page: 'commission', commission: 'c_child_01', tab: 'overview' },
            }],
        }],
        ['c_failed', {
            id: 'c_failed',
            type: 'task_agent',
            status: 'failed',
            outcome_brief: '单测 2 处断言失败',
            params: { description: '回归验证' },
            familiar: { session_id: 's2', preset: 'inspector', title: '监工', level: 3, leveled: false, reached: null },
        }],
    ]);

    win.AgentHUD.updateAgentTaskHUD({
        tasks: Array.from(win._agentTaskMap.values()),
        running_count: 1,
        queued_count: 0,
    });

    // The HUD (static/agent-hud/agent-hud-view.js) draws what AgentHUD hands it: one row a task.
    const rows = () => win.AgentHUD._hudTasksNow();
    const parent = rows().find((r) => r.id === 'c_parent');
    assert.ok(parent);
    assert.equal(parent.status, 'running');
    assert.equal(parent.doing, '运行 pytest · test_auth.py');
    assert.equal(parent.detail, true);
    // The row leads to what was said with the familiar that works on it, in the agency.
    win.AgentHUD._hudViewOptions().onOpenDetail(parent);
    assert.deepEqual(JSON.parse(JSON.stringify(openedRefs.at(-1))), { page: 'agency', familiar: 's1' });
    // Nobody works on it yet, or a plugin does: there is no conversation, and the console has its page.
    for (const [id, more] of [['c_filed', { type: 'task' }], ['c_plugin', { type: 'user_plugin' }]]) {
        const ref = { page: 'commission', commission: id, tab: 'overview' };
        win._agentTaskMap.set(id, { id, status: 'running', params: {}, commission_ref: ref, ...more });
        win.AgentHUD._hudViewOptions().onOpenDetail({ id });
        assert.deepEqual(JSON.parse(JSON.stringify(openedRefs.at(-1))), ref);
        win._agentTaskMap.delete(id);
    }

    // Sub-question deep link binds child commission c_child_01, NEVER outer c_parent!
    assert.equal(parent.subs.length, 1);
    const sub = parent.subs[0];
    assert.equal(sub.ask.taskId, 'c_child_01');
    const subBox = win.AgentHUD._makeHudAsk({ key: 'c_parent/c_child_01', ask: sub.ask });
    assert.equal(subBox.dataset.tier, 'words');
    assert.equal(typeof subBox.settle, 'function');
    subBox.querySelector('[data-ask-action="open-detail"]').click();
    assert.deepEqual(JSON.parse(JSON.stringify(openedRefs.at(-1))), { page: 'commission', commission: 'c_child_01', tab: 'overview' });

    // Failed row is sticky and shows outcome_brief; 「知道了，收走」 takes it away
    const failed = rows().find((r) => r.id === 'c_failed');
    assert.ok(failed);
    assert.equal(failed.status, 'failed');
    assert.equal(failed.note, '单测 2 处断言失败');
    assert.equal(win.AgentHUD.isStickyTerminalTask(win._agentTaskMap.get('c_failed')), true);
    assert.equal(win.AgentHUD.isStickyTerminalTask({ status: 'completed', familiar: { leveled: true } }), true);
    assert.equal(win.AgentHUD.isStickyTerminalTask({ status: 'completed', has_artifacts: true }), true);
    assert.equal(win.AgentHUD.isStickyTerminalTask({ status: 'completed' }), false);

    assert.equal(await win.AgentHUD._stopHudTask(failed), true);
    assert.equal(win._agentTaskMap.has('c_failed'), false);
    assert.equal(rows().some((r) => r.id === 'c_failed'), false);
});

test('all 5 terminal auto-remove linger points are updated from 10s to 25s', () => {
    assert.match(HUD_SOURCE, /const MIN_DISPLAY_MS = 25000;/);
    assert.match(HUD_SOURCE, /TERMINAL_LINGER_MS = 25000;/);
    assert.doesNotMatch(HUD_SOURCE, /const MIN_DISPLAY_MS = 10000;/);
    assert.doesNotMatch(HUD_SOURCE, /\}, 10000\)\);/);

    assert.match(WS_SOURCE, /const AGENT_TASK_TERMINAL_LINGER_MS = 25000;/);
    assert.equal((WS_SOURCE.match(/AGENT_TASK_TERMINAL_LINGER_MS/g) || []).length >= 4, true);
    assert.doesNotMatch(WS_SOURCE, /window\._agentTaskRemoveTimers\.delete\(id\);\s*\}, 10000\)/);
    assert.doesNotMatch(WS_SOURCE, /var LINGER_MS = 10000;/);

    // esbuild can print the numeric literal as 25e3. Check the source spelling here.
    const agentSource = readMigratedPartSource('static/app/app-agent.js', { repoRoot: ROOT, transpile: false });
    assert.match(agentSource, /const LINGER_MS = 25000;/);
    assert.doesNotMatch(agentSource, /const LINGER_MS = 10000;/);
});

test('app-plugin-views.js counts waiting_user tasks in the Tasks tab badge', () => {
    assert.match(
        PLUGIN_VIEWS_SOURCE,
        /task\.status === 'running' \|\| task\.status === 'queued' \|\| task\.status === 'waiting_user'/
    );
});

// =========================================================================
// 3. Yarn-Ball 14px 4-Color Single-Char Badge + Hover Preview + Goodbye Decoupling
// =========================================================================

function loadBallAndPreview({ electron = false, desktopApi = null, sameWindowApi = null, requestFrame = null } = {}) {
    const shell = new MiniNode('div');
    const header = new MiniNode('div');
    const overlay = new MiniNode('div');
    shell.appendChild(header);
    const emitted = [];
    const openedRefs = [];
    const openWindowCalls = [];
    const windowListeners = new Map();
    const timers = [];
    const parts = {
        minimized: true,
        EVENT_PREFIX: 'react-chat-window:',
        lastRestorableChatSurfaceMode: 'compact',
        idleCatPlaygroundYarnSkinActive: false,
        getShell: () => shell,
        getHeader: () => header,
        getOverlay: () => overlay,
        getMinimizeButton: () => null,
        getMinimizeIcon: () => null,
        getCurrentChatSurfaceMode: () => 'minimized',
        getCurrentCompactChatState: () => 'input',
        coerceChatSurfaceModeForHost: (mode) => mode,
        scheduleCompactMinimizeBallTracking() {},
        isElectronChatWindow: () => electron,
        isYuiGuideDragLocked: () => false,
        openWindow() { openWindowCalls.push('openWindow'); },
        toggleMinimized() { openWindowCalls.push('toggleMinimized'); },
        getI18nText: (key, fallback) => fallback,
        dispatchHostEvent(name, detail) { emitted.push({ type: 'react-chat-window:' + name, detail }); },
    };
    if (sameWindowApi) {
        parts.usesPageMinimizedBall = () => true;
        parts.getSameWindowChatApi = () => sameWindowApi;
    }
    const win = {
        reactChatWindowHost: {},
        AgentHUD: { openPowerWindow(ref) { openedRefs.push(ref); } },
        nekoMinimizedMessagePreview: desktopApi,
        visualViewport: { offsetLeft: 0, offsetTop: 0, width: 1280, height: 720, addEventListener() {} },
        matchMedia: () => ({ matches: true }),
        addEventListener(type, fn) {
            if (!windowListeners.has(type)) windowListeners.set(type, []);
            windowListeners.get(type).push(fn);
        },
        dispatchEvent(ev) {
            for (const fn of windowListeners.get(ev.type) || []) fn(ev);
            return true;
        },
        setTimeout(fn, ms) {
            const id = timers.length + 1;
            timers.push({ id, fn, ms, cleared: false });
            return id;
        },
        clearTimeout(id) {
            const t = timers.find((x) => x.id === id);
            if (t) t.cleared = true;
        },
    };
    const document = {
        documentElement: { clientWidth: 1280, clientHeight: 720, dataset: { theme: 'light' } },
        body: new MiniNode('body'),
        activeElement: null,
        createElement: (tag) => new MiniNode(tag),
        addEventListener() {},
        querySelector: () => null,
        querySelectorAll: () => [],
        elementFromPoint: () => null,
    };
    const ctx = vm.createContext({
        window: win,
        document,
        Node: MiniNode,
        ResizeObserver: class { observe() {} disconnect() {} },
        getComputedStyle: () => ({ opacity: '1', transform: 'none', paddingTop: '6px', paddingBottom: '8px', borderTopWidth: '1px', borderBottomWidth: '1px', maxHeight: '280px' }),
        requestAnimationFrame: requestFrame || ((fn) => { fn(); return 1; }),
        CustomEvent: FakeCustomEvent,
        console,
        Promise,
        Date,
        Map,
        Set,
        Object,
        Array,
        String,
        Boolean,
        Number,
        Math,
        JSON,
    });
    chatHostContext(ctx, parts);
    runMigratedPartInContext('frontend/app-shell/src/chat-host/minimized-message-view.ts', ctx).initMinimizedMessageView();
    runMigratedPartInContext('static/app/app-react-chat-window/minimize-and-idle-dock.js', ctx, { repoRoot: ROOT }).initMinimizeAndIdleDock();
    parts.openWindow = () => { openWindowCalls.push('openWindow'); };
    parts.toggleMinimized = () => { openWindowCalls.push('toggleMinimized'); };
    runMigratedPartInContext('static/app/app-react-chat-window/minimized-message-preview.js', ctx, { repoRoot: ROOT }).initMinimizedMessagePreview();
    return { parts, win, document, shell, header, overlay, emitted, openedRefs, openWindowCalls, timers };
}

test('yarn-ball badge aggregates priority P1>P2>P3>P4, counts sub_questions, enforces single char, and caps tasks_preview at 3', () => {
    const h = loadBallAndPreview();

    // P4: recent_done -> '✓'
    h.parts.syncAgentTaskBadge([
        { id: 'c_done', type: 'task_agent', status: 'completed', terminal_at: Date.now(), outcome_brief: '全部完成', familiar: { title: '小码' } },
    ]);
    assert.equal(h.shell.getAttribute('data-neko-ball-badge-mode'), 'done');
    assert.equal(h.shell.querySelector('.react-chat-minimized-ask-badge').getAttribute('data-kind'), 'done');
    assert.equal(h.emitted.at(-1).detail.waiting, false);
    assert.equal(h.emitted.at(-1).detail.badge_text, '✓');

    // P3: running overrides done -> count char '2'
    h.parts.syncAgentTaskBadge([
        { id: 'c_r1', type: 'task_agent', status: 'running', doing: '检索代码', familiar: { title: '侦察' } },
        { id: 'c_r2', type: 'task_agent', status: 'queued', familiar: { title: '监工' } },
        { id: 'c_done', type: 'task_agent', status: 'completed', terminal_at: Date.now(), outcome_brief: '完成', familiar: { title: '小码' } },
    ]);
    assert.equal(h.shell.getAttribute('data-neko-ball-badge-mode'), 'running');
    assert.equal(h.shell.querySelector('.react-chat-minimized-ask-badge').getAttribute('data-kind'), '');

    // P2: failed_unread overrides running -> '!'
    h.parts.syncAgentTaskBadge([
        { id: 'c_r1', type: 'task_agent', status: 'running', doing: '检索代码', familiar: { title: '侦察' } },
        { id: 'c_f1', type: 'task_agent', status: 'failed', terminal_at: Date.now(), outcome_brief: '编译失败', familiar: { title: '小码' } },
    ]);
    assert.equal(h.shell.getAttribute('data-neko-ball-badge-mode'), 'failed');
    assert.equal(h.shell.querySelector('.react-chat-minimized-ask-badge').getAttribute('data-kind'), 'failed');

    // P1: waiting (including sub_questions.length!) overrides failed -> single digit '3'
    h.parts.syncAgentTaskBadge([
        {
            id: 'c_w1', type: 'task_agent', status: 'waiting_user',
            question: { id: 'qw1', kind: 'confirmation', question: '合并分支？' },
            familiar: { title: '老大' },
            sub_questions: [
                { id: 'c_sub1', name: '子1', title: '子任务1', question: { id: 'qs1', kind: 'report', question: '确认路径' } },
                { id: 'c_sub2', name: '子2', title: '子任务2', question: { id: 'qs2', kind: 'report', question: '确认端口' } },
            ],
        },
        { id: 'c_f1', type: 'task_agent', status: 'failed', terminal_at: Date.now(), outcome_brief: '失败', familiar: { title: '小码' } },
    ]);
    const p1 = h.emitted.at(-1).detail;
    assert.equal(p1.mode, 'waiting');
    assert.equal(p1.waiting, true);
    assert.equal(p1.badge_text, '3');
    assert.equal(p1.counts.waiting, 3);
    assert.equal(p1.counts.failed_unread, 1);
    assert.equal(p1.tasks_preview.length, 3, 'tasks_preview capped at 3');
    assert.ok(p1.tasks_preview.every((item) => item.status === 'waiting_user'));
    assert.equal(p1.tasks_preview[1].detail_ref.commission, 'c_sub1');

    // >= 10 waiting collapses to single '+' character
    const tenWaiting = Array.from({ length: 10 }, (_, i) => ({
        id: `c_many_${i}`, type: 'task_agent', status: 'waiting_user', question: { id: `q_${i}`, kind: 'confirmation', question: '?' },
    }));
    h.parts.syncAgentTaskBadge(tenWaiting);
    assert.equal(h.emitted.at(-1).detail.badge_text, '+');
    assert.equal(h.emitted.at(-1).detail.badge_text.length, 1);
});

test('hover preview opens with zero chat text when tasks_preview is non-empty and wires Web + Electron actions safely', () => {
    // Web mode: hover opens preview with tasks only, [Reply] restores chat, [Details] opens power window
    const web = loadBallAndPreview({ electron: false });
    web.parts.syncMinimizedChatMessage();
    web.parts.syncAgentTaskBadge([
        {
            id: 'c_wait', type: 'task_agent', status: 'waiting_user',
            question: { id: 'qw', kind: 'confirmation', question: '允许写入？' },
            familiar: { title: '小码' },
            commission_ref: { page: 'commission', commission: 'c_wait', tab: 'overview' },
        },
    ]);
    assert.equal(web.shell.hasAttribute('data-minimized-message-available'), true);
    web.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    const frame = web.overlay.querySelector('.neko-minimized-message-frame');
    assert.ok(frame);
    assert.equal(frame.hidden, false);
    assert.equal(frame.getAttribute('data-has-tasks'), 'true');
    assert.equal(frame.querySelector('.neko-minimized-message-copy').hidden, true);
    frame.querySelector('[data-preview-action="focus_chat"]').click();
    assert.deepEqual(web.openWindowCalls, ['openWindow']);

    web.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    frame.querySelector('[data-preview-action="open_power_detail"]').click();
    assert.deepEqual(JSON.parse(JSON.stringify(web.openedRefs)), [{ page: 'commission', commission: 'c_wait', tab: 'overview' }]);

    // Electron preview page: gracefully checks typeof desktop.action === 'function'
    const actions = [];
    let onMsgCb = null;
    const desktopMock = {
        gesture() {},
        onMessage(cb) { onMsgCb = cb; },
        action(payload) { actions.push(payload); },
    };
    const elec = loadBallAndPreview({ electron: true, desktopApi: desktopMock });
    onMsgCb({
        key: '',
        text: '',
        previewSide: 'above',
        tailOffset: 40,
        tasks_preview: [{
            id: 'c_e1', status: 'waiting_user', familiar_title: '小码', title: '审批', line: '请确认',
            detail_ref: { page: 'commission', commission: 'c_e1', tab: 'plan' },
        }],
        replyLabel: '回复',
        detailLabel: '详文',
        tasksLabel: '使魔动态',
    });
    const elecFrame = elec.document.body.querySelector('.neko-minimized-message-frame');
    elecFrame.querySelector('[data-preview-action="focus_chat"]').click();
    elecFrame.querySelector('[data-preview-action="open_power_detail"]').click();
    assert.deepEqual(JSON.parse(JSON.stringify(actions)), [
        { kind: 'focus_chat', taskId: 'c_e1' },
        { kind: 'open_power_detail', detailRef: { page: 'commission', commission: 'c_e1', tab: 'plan' } },
    ]);

    // Old desktop shell without desktop.action() does not render non-functional action buttons
    let oldOnMsg = null;
    const oldElec = loadBallAndPreview({
        electron: true,
        desktopApi: { gesture() {}, onMessage(cb) { oldOnMsg = cb; } },
    });
    oldOnMsg({
        key: '', text: '', previewSide: 'above', tailOffset: 40,
        tasks_preview: [
            { id: 'c_old_run', status: 'running', familiar_title: '小码', title: '相同标题', line: '', detail_ref: { page: 'commission', commission: 'c_old_run' } },
            { id: 'c_old_done', status: 'completed', familiar_title: '小码', title: '相同标题', line: '', detail_ref: { page: 'commission', commission: 'c_old_done' } },
        ],
    });
    const oldFrame = oldElec.document.body.querySelector('.neko-minimized-message-frame');
    assert.equal(oldFrame.querySelector('[data-preview-action="focus_chat"]'), null, 'legacy desktop shell omits dead reply button');
    assert.equal(oldFrame.querySelector('[data-preview-action="open_power_detail"]'), null, 'legacy desktop shell omits dead detail button');

    // Screen-reader accessible status distinguishes running vs completed even when line is empty
    const rows = oldFrame.querySelectorAll('.neko-minimized-task-item');
    assert.equal(rows.length, 2);
    assert.equal(rows[0].querySelector('.neko-minimized-task-mark').getAttribute('aria-hidden'), 'true');
    assert.equal(rows[1].querySelector('.neko-minimized-task-mark').getAttribute('aria-hidden'), 'true');
    // With nothing to add, the second line says the state itself, so the two rows read differently on screen too.
    assert.notEqual(rows[0].querySelector('.neko-minimized-task-detail').textContent, rows[1].querySelector('.neko-minimized-task-detail').textContent);
    const runSr = rows[0].querySelector('.neko-minimized-task-status-sr').textContent;
    const doneSr = rows[1].querySelector('.neko-minimized-task-status-sr').textContent;
    assert.ok(runSr && doneSr && runSr !== doneSr, 'sr status labels must be non-empty and distinct');
    assert.notEqual(rows[0].getAttribute('aria-label'), rows[1].getAttribute('aria-label'));
});

test('markBallBadgeSeen only marks failed/completed tasks for the active character', () => {
    const h = loadBallAndPreview();
    h.win.lanlan_config = { lanlan_name: 'CharA' };
    const now = Date.now();
    const tasks = [
        { id: 'fail_a', type: 'task_agent', status: 'failed', lanlan_name: 'CharA', terminal_at: now, outcome_brief: 'A failed' },
        { id: 'fail_b', type: 'task_agent', status: 'failed', lanlan_name: 'CharB', terminal_at: now, outcome_brief: 'B failed' },
    ];
    h.parts.syncAgentTaskBadge(tasks);
    assert.equal(h.shell.getAttribute('data-neko-ball-badge-mode'), 'failed');
    h.parts.markBallBadgeSeen();
    assert.equal(h.shell.getAttribute('data-neko-ball-badge-mode'), null, 'CharA failed badge cleared after seen');

    // Switching to CharB must still surface CharB unread failure badge
    h.win.lanlan_config = { lanlan_name: 'CharB' };
    h.parts.syncAgentTaskBadge(tasks);
    assert.equal(h.shell.getAttribute('data-neko-ball-badge-mode'), 'failed');
    assert.equal(h.shell.querySelector('.react-chat-minimized-ask-badge').getAttribute('data-kind'), 'failed');
});

test('closing ball hover preview with >3 failed tasks only marks the 3 displayed failures read and promotes the 4th unread failure first', () => {
    const web = loadBallAndPreview({ electron: false });
    const now = Date.now();
    web.parts.syncMinimizedChatMessage();
    web.parts.syncAgentTaskBadge([
        { id: 'fail_1', type: 'task_agent', status: 'failed', terminal_at: now - 4000, outcome_brief: '失败 1', familiar: { title: '甲' } },
        { id: 'fail_2', type: 'task_agent', status: 'failed', terminal_at: now - 3000, outcome_brief: '失败 2', familiar: { title: '乙' } },
        { id: 'fail_3', type: 'task_agent', status: 'failed', terminal_at: now - 2000, outcome_brief: '失败 3', familiar: { title: '丙' } },
        { id: 'fail_4', type: 'task_agent', status: 'failed', terminal_at: now - 1000, outcome_brief: '失败 4', familiar: { title: '丁' } },
    ]);

    assert.equal(web.shell.getAttribute('data-neko-ball-badge-mode'), 'failed');
    assert.equal(web.parts.getBallTasksPreview().map((item) => item.id).join(','), 'fail_1,fail_2,fail_3');

    // Open preview -> displays first 3 failures, then dismiss preview via close button
    web.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    const frame = web.overlay.querySelector('.neko-minimized-message-frame');
    assert.ok(frame && frame.hidden === false);
    frame.querySelector('.neko-minimized-message-close').click();

    // 4th failure was NOT displayed -> badge must stay red '!' with failed_unread === 1,
    // and fail_4 must be promoted ahead of already-read failures on the next preview!
    assert.equal(web.shell.getAttribute('data-neko-ball-badge-mode'), 'failed');
    assert.equal(web.shell.querySelector('.react-chat-minimized-ask-badge').getAttribute('data-kind'), 'failed');
    assert.equal(web.parts.ballBadgeState.counts.failed_unread, 1);
    assert.equal(web.parts.getBallTasksPreview()[0].id, 'fail_4');

    // Open and close preview a second time -> fail_4 is now displayed and marked read -> badge clears
    web.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    frame.querySelector('.neko-minimized-message-close').click();
    assert.equal(web.parts.ballBadgeState.counts.failed_unread, 0);
    assert.equal(web.shell.getAttribute('data-neko-ball-badge-mode'), null);
});

test('a task shown as running in hover preview that later fails off-preview is not falsely marked read on preview close', () => {
    const web = loadBallAndPreview({ electron: false });
    const now = Date.now();
    web.parts.syncMinimizedChatMessage();
    web.parts.syncAgentTaskBadge([
        { id: 't_race', type: 'task_agent', status: 'running', doing: '构建中', familiar: { title: '小码' } },
    ]);

    // User opens preview while t_race is still running (no terminal key recorded)
    web.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    const frame = web.overlay.querySelector('.neko-minimized-message-frame');
    assert.ok(frame && frame.hidden === false);

    // Before preview closes, t_race fails AND 3 waiting tasks push t_race out of the 3-item preview
    web.parts.syncAgentTaskBadge([
        { id: 'w1', type: 'task_agent', status: 'waiting_user', question: { id: 'q1', kind: 'confirmation', question: 'Q1?' } },
        { id: 'w2', type: 'task_agent', status: 'waiting_user', question: { id: 'q2', kind: 'confirmation', question: 'Q2?' } },
        { id: 'w3', type: 'task_agent', status: 'waiting_user', question: { id: 'q3', kind: 'confirmation', question: 'Q3?' } },
        { id: 't_race', type: 'task_agent', status: 'failed', terminal_at: now, outcome_brief: '编译失败', familiar: { title: '小码' } },
    ]);
    assert.equal(web.parts.getBallTasksPreview().some((item) => item.id === 't_race'), false, 't_race pushed out of top-3 preview');

    // Closing preview must NOT mark t_race's unseen failure as read
    frame.querySelector('.neko-minimized-message-close').click();
    assert.equal(web.parts.ballBadgeState.counts.failed_unread, 1, 'unseen failure remains unread');

    // Once waiting tasks finish, t_race immediately surfaces as red ! badge
    web.parts.syncAgentTaskBadge([
        { id: 't_race', type: 'task_agent', status: 'failed', terminal_at: now, outcome_brief: '编译失败', familiar: { title: '小码' } },
    ]);
    assert.equal(web.shell.getAttribute('data-neko-ball-badge-mode'), 'failed');
    assert.equal(web.shell.querySelector('.react-chat-minimized-ask-badge').getAttribute('data-kind'), 'failed');
    assert.equal(web.parts.getBallTasksPreview()[0].id, 't_race');
});

test('app-agent.js stops polling timers when master switch is off and only sticky terminal cards remain, while keeping HUD visible', () => {
    const clearedIntervals = [];
    let intervalSeq = 1;
    let hideCalls = 0;
    const win = {
        _agentTaskMap: new Map([
            ['c_sticky', { id: 'c_sticky', status: 'failed', terminal_at: Date.now() - 60000 }],
        ]),
        _agentStatusSnapshot: { flags: { agent_enabled: false } },
        AgentHUD: {
            isStickyTerminalTask: (t) => t.status === 'failed' || t.status === 'blocked',
            createAgentTaskHUD() {},
            showAgentTaskHUD() {},
            hideAgentTaskHUD() { hideCalls += 1; },
        },
        addEventListener() {},
        dispatchEvent() {},
    };
    const doc = {
        getElementById: () => null,
        querySelector: () => null,
        querySelectorAll: () => [],
    };
    const ctx = vm.createContext({
        window: win,
        document: doc,
        console,
        Date,
        Map,
        Array,
        Object,
        Boolean,
        setInterval: () => intervalSeq++,
        clearInterval: (id) => clearedIntervals.push(id),
        setTimeout: () => 1,
        clearTimeout: () => {},
    });
    vm.runInContext(AGENT_SOURCE, ctx, { filename: 'app-agent.js' });

    // Start polling first, then switch master off with only a sticky failed card in _agentTaskMap
    win.startAgentTaskPolling();
    win._agentTaskTimeUpdateInterval = 999;
    win.checkAndToggleTaskHUD();
    assert.ok(clearedIntervals.length >= 2, 'polling intervals cleared even with sticky terminal card');
    assert.equal(win._agentTaskTimeUpdateInterval, null);
    assert.equal(hideCalls, 0, 'sticky card keeps HUD visible until manually dismissed');

    // Dismiss sticky card -> HUD now hides cleanly
    win._agentTaskMap.clear();
    win.checkAndToggleTaskHUD();
    assert.equal(hideCalls, 1, 'HUD hides once sticky card is dismissed');
});

test('goodbye mode suppresses page-in HUD while still publishing task updates for the yarn-ball badge', () => {
    const { win, dispatchedEvents } = loadHudAndAsk({
        isNekoGoodbyeModeActive: () => true,
    });
    win.AgentHUD.updateAgentTaskHUD({
        tasks: [{ id: 'c_cat', status: 'waiting_user', question: { id: 'q1', kind: 'confirmation', question: 'OK?' } }],
        running_count: 1,
        queued_count: 0,
    });
    const taskEvents = dispatchedEvents.filter((e) => e.type === 'neko:agent-tasks-updated');
    assert.equal(taskEvents.length, 1);
    assert.equal(taskEvents[0].detail.tasks[0].id, 'c_cat');
});

test('ball mark CSS draws the head marks of the task HUD above the ball, never takes a pointer, and hides while it morphs', () => {
    // 小球头顶的记号和任务悬浮窗定稿的头顶记号同一套：等你回话 = 点亮的问号，出错 = 淡红圈里的感叹号，办完 = 点亮的圆里一个猫爪。
    // 在办的使魔不挂记号（悬浮窗里也不挂）。颜色只引用样式库变量。
    const cssRules = [];
    const ruleRe = /([^{}@]+)\{([^}]*)\}/g;
    let m;
    while ((m = ruleRe.exec(INDEX_CSS)) !== null) {
        const selectors = m[1]
            .replace(/\/\*[\s\S]*?\*\//g, '')
            .split(',')
            .map((s) => s.replace(/\s+/g, ' ').trim())
            .filter(Boolean);
        cssRules.push({ selectors, body: m[2] });
    }
    const find = (selector) => cssRules.find((r) => r.selectors.includes(selector));
    const base = find('body.subtitle-web-host #react-chat-window-shell.is-minimized[data-neko-ball-badge-mode] .react-chat-minimized-ask-badge[data-kind]:not([data-kind=""])');
    assert.ok(base, 'shared mark rule found');
    assert.match(base.body, /\bwidth:\s*16px;/);
    assert.match(base.body, /\bheight:\s*16px;/);
    assert.match(base.body, /\bborder-radius:\s*50%;/);
    assert.match(base.body, /\bpointer-events:\s*none;/);
    assert.match(base.body, /\btop:\s*-8px;/);
    assert.doesNotMatch(base.body, /#[0-9a-f]{3,8}\b/i, 'no literal colours');
    const kind = (k) => find(`body.subtitle-web-host #react-chat-window-shell.is-minimized[data-neko-ball-badge-mode] .react-chat-minimized-ask-badge[data-kind="${k}"]`);
    assert.match(kind('ask').body, /background:\s*var\(--nk-lit\)/);
    assert.match(kind('ask').body, /color:\s*var\(--nk-on-lit\)/);
    assert.match(kind('done').body, /background:\s*var\(--nk-lit\)/);
    const paw = find('body.subtitle-web-host #react-chat-window-shell.is-minimized[data-neko-ball-badge-mode] .react-chat-minimized-ask-badge[data-kind="done"]::after');
    assert.match(paw.body, /mask:\s*var\(--nk-paw-mask\)/);
    assert.match(kind('failed').body, /color:\s*var\(--nk-danger\)/);
    // running：没有 data-kind="running" 的规则，不画记号
    assert.equal(kind('running'), undefined);

    // 和上面显示记号那条带同样的 kind 条件，选择器才压得过它的定位
    const legacyRule = find('body.subtitle-web-host #react-chat-window-shell.is-minimized.is-legacy-full-ball[data-neko-ball-badge-mode] .react-chat-minimized-ask-badge[data-kind]:not([data-kind=""])');
    assert.ok(legacyRule, 'legacy-full-ball mark offset rule found');
    assert.match(legacyRule.body, /\btop:\s*-2px;/);
    assert.match(legacyRule.body, /\bright:\s*-2px;/);

    const hideRule = cssRules.find((r) =>
        r.selectors.includes('body.subtitle-web-host #react-chat-window-shell.is-minimized.is-collapsing[data-neko-ball-badge-mode] .react-chat-minimized-ask-badge')
        && r.selectors.includes('body.subtitle-web-host #react-chat-window-shell.is-minimized.is-expanding[data-neko-ball-badge-mode] .react-chat-minimized-ask-badge')
    );
    assert.ok(hideRule, 'high-specificity collapsing/expanding hide rule found');
    assert.match(hideRule.body, /\bdisplay:\s*none;/);

    // 记号的样子和任务悬浮窗是同一套：两边都用登记表里的图标，问话、没办成各用同一个名字
    const hud = fs.readFileSync(path.join(ROOT, 'static/agent-hud/agent-hud-view.js'), 'utf8');
    const hudMarks = hud.match(/const MARK_ICONS = \{([^}]*)\}/);
    assert.ok(hudMarks, 'task HUD mark icon names found');
    for (const k of ['ask', 'failed']) {
        const hudName = hudMarks[1].match(new RegExp(`${k}: '([\\w-]+)'`))[1];
        assert.ok(DOCK_SOURCE.includes(`${k}: '${hudName}'`), `${k} mark uses the same registry icon as the task HUD`);
    }
    // 两边画法也一样：有底色的小记号里的字形都加粗（nk-icon--bold）
    assert.match(hud, /className: 'nk-icon--bold'/, 'task HUD mark glyphs are bold');
    assert.match(DOCK_SOURCE, /className: 'nk-icon--bold'/, 'ball mark glyphs are bold');
});

// =========================================================================
// 4. WebSocket Forwarding, Geometry spokenStreamText & 8-Locale Sync
// =========================================================================

test('app-websocket.js forwards task_outcome_stage/commit, assistant_response routing flags, capability query, and preserves content filter modal', () => {
    assert.match(WS_SOURCE, /\?caps=task_outcome,spoken_delta/);
    assert.match(WS_SOURCE, /task_outcome_stage\(response\)/);
    assert.match(WS_SOURCE, /task_outcome_commit\(response\)/);
    assert.match(WS_SOURCE, /handleReactTaskOutcomeStage/);
    assert.match(WS_SOURCE, /handleReactTaskOutcomeCommit/);
    assert.match(WS_SOURCE, /response\.ui_enabled === false && response\.tts_enabled === true/);
    assert.match(WS_SOURCE, /tts_cutover:\s*response\.tts_cutover/);
    assert.match(WS_SOURCE, /window\.maybeShowContentFilterModal\(notifMsg\)/);
    assert.match(WS_SOURCE, /window\.maybeShowContentFilterModal\(response\.error_message\)/);
    assert.equal(WS_SOURCE.includes('window._assistantTurnSpokenSplit = false;'), false);
});

test('CR #12: app-websocket.js connectWebSocket clears spokenText and spokenSplit via AssistantTurnPipeline.clearSpokenState()', () => {
    const startIdx = WS_SOURCE.indexOf('    function connectWebSocket() {');
    const endIdx = WS_SOURCE.indexOf('        // ---- onopen ----', startIdx);
    assert.ok(startIdx > 0 && endIdx > startIdx, 'connectWebSocket setup slice found');
    const connectSlice = WS_SOURCE.slice(startIdx, endIdx) + '\n    }';

    const textUtilsSource = flatDomainScript('static/app/app-chat-text-utils.js');
    const adapterSource = flatDomainScript('static/app/app-chat-adapter.js');

    const createdSockets = [];
    let lifeResets = 0;
    class FakeWebSocket {
        constructor(url) {
            this.url = url;
            this.readyState = FakeWebSocket.CONNECTING;
            createdSockets.push(this);
        }
    }
    FakeWebSocket.CONNECTING = 0;
    FakeWebSocket.OPEN = 1;

    const S = {
        autoReconnectTimeoutId: null,
        socket: null,
        _conversationLanguageHydration: null,
        _modelReady: true,
        mergeMessagesEnabled: false,
    };
    const win = {
        location: { protocol: 'http:', host: '127.0.0.1:48911', pathname: '/' },
        appState: S,
        t: (k) => k,
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent() { return true; },
        updateSubtitleStreamingText() {},
        markSubtitleStructured() {},
        beginSubtitleTurn() {},
        reactChatWindowHost: {
            getState: () => ({ messages: [] }),
            appendMessage: (m) => m,
            updateMessage: () => null,
            removeMessage: () => {},
            setViewProps: () => {},
            openWindow: () => {},
        },
    };
    win.window = win;

    const ctx = vm.createContext({
        window: win,
        document: {
            readyState: 'complete',
            body: { classList: { add() {} } },
            getElementById: () => null,
            addEventListener() {},
        },
        localStorage: { getItem: () => null },
        CustomEvent: FakeCustomEvent,
        Event: class Event { constructor(type) { this.type = type; } },
        WebSocket: FakeWebSocket,
        S,
        services: { life: { reset() { lifeResets += 1; } } },
        console: { log() {}, warn() {}, error() {} },
        Date,
        setTimeout: () => 1,
        clearTimeout() {},
        encodeURIComponent,
        getWebSocketCharacterName: () => 'Neko',
        hydrateConversationLanguage: () => Promise.resolve(),
        attachStartSessionHandshake: () => {},
        _characterNameWaitAttempts: 0,
        _characterNameWaitLastLogAt: 0,
        cancelPendingMusicCommand() {},
    });
    vm.runInContext(textUtilsSource, ctx, { filename: 'app-chat-text-utils.js' });
    vm.runInContext(adapterSource, ctx, { filename: 'app-chat-adapter.js' });

    const connectWebSocket = vm.runInContext(
        `(function () { ${connectSlice}\n return connectWebSocket; })()`,
        ctx,
    );

    const pipeline = win.AssistantTurnPipeline;
    pipeline.beginTurn({ turnId: 'turn-ws-reconnect' });
    win.appendMessage('断线前的口播摘要。', 'assistant', true, {
        turn_id: 'turn-ws-reconnect',
        ui_enabled: false,
        tts_enabled: true,
    });
    assert.equal(pipeline.getSnapshot().spokenText, '断线前的口播摘要。');
    assert.equal(pipeline.getSnapshot().spokenSplit, true);

    // 1) Idempotent early-return when already OPEN on same URL must NOT clear active spoken state
    S.socket = {
        readyState: FakeWebSocket.OPEN,
        url: 'ws://127.0.0.1:48911/ws/Neko?caps=task_outcome,spoken_delta',
    };
    connectWebSocket();
    assert.equal(createdSockets.length, 0);
    assert.equal(lifeResets, 0, 'reusing the same socket must keep the studio intact');
    assert.equal(pipeline.getSnapshot().spokenText, '断线前的口播摘要。');
    assert.equal(pipeline.getSnapshot().spokenSplit, true);

    // 2) Opening a new WebSocket connection invokes AssistantTurnPipeline.clearSpokenState()
    S.socket = null;
    connectWebSocket();
    assert.equal(createdSockets.length, 1);
    assert.equal(lifeResets, 1, 'a new socket must reset the studio once');
    assert.equal(pipeline.getSnapshot().spokenText, '', 'new WebSocket connection must clear spokenText via pipeline');
    assert.equal(pipeline.getSnapshot().spokenSplit, false, 'new WebSocket connection must clear spokenSplit via pipeline');
});

test('app-websocket.js finalizeAssistantTurn uses spoken summary for subtitles on spoken-split turns while preserving fullText for emotion', async () => {
    const startIdx = WS_SOURCE.indexOf('    function finalizeAssistantTurn(assistantTurnId, options) {');
    const endIdx = WS_SOURCE.indexOf('    function ensureAssistantTurnStarted(', startIdx);
    assert.ok(startIdx > 0 && endIdx > startIdx, 'finalizeAssistantTurn block found');
    const fnSource = WS_SOURCE.slice(startIdx, endIdx);

    const subtitles = [];
    const emotions = [];
    const musicCalls = [];
    const structuredFinalizes = [];
    const pipelineState = {
        fullText: '',
        spokenText: '',
        spokenSplit: false,
        isStructured: false,
    };
    const win = {
        location: { hostname: '127.0.0.1' },
        t: (k) => k,
        // Kept as a spy: a revived per-turn music call would show up here.
        processMusicCommands: (text) => musicCalls.push(text),
        analyzeEmotion: async (text) => { emotions.push(text); return null; },
        translateAndShowSubtitle: async (text) => { subtitles.push(text); },
        finalizeSubtitleAsStructured: () => { structuredFinalizes.push(true); },
        AssistantTurnPipeline: {
            getSnapshot: () => ({ ...pipelineState }),
            getActiveBubble: () => null,
        },
    };
    const S = { messageReactionTarget: null };
    const timers = [];
    const ctx = vm.createContext({
        window: win,
        S,
        Node: { ELEMENT_NODE: 1 },
        console,
        Promise,
        setTimeout: (fn) => { timers.push(fn); return timers.length; },
        emitAssistantLifecycleEvent: () => {},
    });
    const finalizeAssistantTurn = vm.runInContext(`(function(){ ${fnSource}\n return finalizeAssistantTurn; })()`, ctx);

    // Case A: spoken-split turn -> subtitle gets short spoken summary, music/emotion still get full UI text
    pipelineState.fullText = '完整长汇报内容非常详细[play_music:bgm]还有代码与表格。';
    pipelineState.spokenSplit = true;
    win.getAssistantTurnSpokenText = () => '汇报写好了，重点已经发给你啦。';
    finalizeAssistantTurn('turn-1');
    for (const fn of timers.splice(0)) await fn();
    await new Promise((r) => setImmediate(r));
    assert.deepEqual(subtitles, ['汇报写好了，重点已经发给你啦。']);
    // The page no longer acts on [play_music:] tags; it only strips them.
    assert.deepEqual(musicCalls, []);
    assert.deepEqual(emotions, ['完整长汇报内容非常详细还有代码与表格。']);

    // Case B: spoken-split turn with empty spoken buffer -> skip translateAndShowSubtitle (do not clobber with fullText)
    subtitles.length = 0;
    pipelineState.fullText = '纯界面超长内容，完全没有口播摘要。';
    pipelineState.spokenSplit = true;
    win.getAssistantTurnSpokenText = () => '';
    pipelineState.spokenText = '';
    finalizeAssistantTurn('turn-2');
    await new Promise((r) => setImmediate(r));
    assert.deepEqual(subtitles, []);

    // Case C: normal non-split turn -> subtitle receives fullText as before
    delete win.getAssistantTurnSpokenText;
    pipelineState.fullText = '普通回复内容。';
    pipelineState.spokenSplit = false;
    finalizeAssistantTurn('turn-3');
    await new Promise((r) => setImmediate(r));
    assert.deepEqual(subtitles, ['普通回复内容。']);

    // Case D (Nitpick #1): spoken-split turn without getAssistantTurnSpokenText falls back to pipeline snapshot.spokenText
    timers.length = 0;
    subtitles.length = 0;
    emotions.length = 0;
    pipelineState.fullText = '正文[play_music:bgm]完整内容';
    pipelineState.spokenSplit = true;
    pipelineState.spokenText = '快照里的口播摘要。';
    finalizeAssistantTurn('turn-4');
    for (const fn of timers.splice(0)) await fn();
    await new Promise((r) => setImmediate(r));
    assert.deepEqual(subtitles, ['快照里的口播摘要。']);
    assert.deepEqual(emotions, ['正文完整内容']);
});

test('app-websocket.js mergeActiveTasksSnapshot keeps 25s lingering and sticky terminal tasks across agent_status_update snapshots', () => {
    const startIdx = WS_SOURCE.indexOf('    const AGENT_TASK_TERMINAL_LINGER_MS = 25000;');
    const endIdx = WS_SOURCE.indexOf('    function scheduleAgentTaskReconciliation()', startIdx);
    assert.ok(startIdx > 0 && endIdx > startIdx, 'mergeActiveTasksSnapshot helpers block found');
    const helperSource = WS_SOURCE.slice(startIdx, endIdx);

    const now = 1_700_000_000_000;
    const win = {
        _agentTaskMap: new Map([
            ['done_18s', { id: 'done_18s', status: 'completed', lanlan_name: 'Lan', terminal_at: now - 18000 }],
            ['done_26s', { id: 'done_26s', status: 'completed', lanlan_name: 'Lan', terminal_at: now - 26000 }],
            ['failed_60s', { id: 'failed_60s', status: 'failed', lanlan_name: 'Lan', terminal_at: now - 60000 }],
            ['blocked_no_ts', { id: 'blocked_no_ts', status: 'blocked', lanlan_name: 'Lan' }],
            ['leveled_60s', { id: 'leveled_60s', status: 'completed', lanlan_name: 'Lan', terminal_at: now - 60000, familiar: { leveled: true } }],
            ['artifacts_60s', { id: 'artifacts_60s', status: 'completed', lanlan_name: 'Lan', terminal_at: now - 60000, has_artifacts: true }],
            ['other_char_failed', { id: 'other_char_failed', status: 'failed', lanlan_name: 'Other', terminal_at: now - 1000 }],
        ]),
    };
    const ctx = vm.createContext({
        window: win,
        Date: { now: () => now },
        Map,
        Array,
        CustomEvent: FakeCustomEvent,
    });
    const mergeActiveTasksSnapshot = vm.runInContext(`(function(){ ${helperSource}\n return mergeActiveTasksSnapshot; })()`, ctx);

    const merged = mergeActiveTasksSnapshot([{ id: 'active_1', status: 'running', lanlan_name: 'Lan' }], 'Lan');
    assert.equal(merged.has('active_1'), true);
    assert.equal(merged.has('done_18s'), true, 'non-sticky terminal within 25s is retained (previously wiped at 10s)');
    assert.equal(merged.has('done_26s'), false, 'non-sticky terminal past 25s is pruned');
    assert.equal(merged.has('failed_60s'), true, 'failed task stays sticky across snapshots');
    assert.equal(merged.has('blocked_no_ts'), true, 'blocked task stays sticky even without terminal_at');
    assert.equal(merged.has('leveled_60s'), true, 'leveled completed task stays sticky');
    assert.equal(merged.has('artifacts_60s'), true, 'completed task with artifacts stays sticky');
    assert.equal(merged.has('other_char_failed'), false, 'other character task is not retained');
});

test('geometry-and-messages.js preserves spokenStreamText and exposes void onOpenPowerDetail', () => {
    assert.match(GEOMETRY_SOURCE, /spokenStreamText:\s*typeof message\.spokenStreamText === 'string'/);
    assert.match(GEOMETRY_SOURCE, /onOpenPowerDetail:/);
    assert.match(GEOMETRY_SOURCE, /I\.handleOpenPowerDetail = function handleOpenPowerDetail/);
});

test('all 8 static/locales JSON files have aligned keys, equal line counts, LF endings, and non-empty quad-surface strings', () => {
    const langs = ['en', 'es', 'ja', 'ko', 'pt', 'ru', 'zh-CN', 'zh-TW'];
    const expectedKeys = [
        'agent.taskOutcome.statusCompleted',
        'agent.taskOutcome.statusFailed',
        'agent.taskOutcome.statusBlocked',
        'agent.taskOutcome.statusCancelled',
        'agent.taskOutcome.leveledUp',
        'agent.taskOutcome.showError',
        'agent.taskOutcome.hideError',
        'agent.taskOutcome.openDetail',
        'agent.taskOutcome.openErrorLog',
        'agent.taskOutcome.familiarFallback',
        'agent.ask.openDetailContext',
        'agent.ask.openDetailAction',
        'agent.ask.expandChatApproval',
        'agent.ask.openDetailShort',
        'agent.ask.heavyPlanHint',
        'agent.ask.heavyPermissionHint',
        'agent.ask.heavyQuestionsHint',
        'agent.ask.heavyQuestionsSummary',
        'agent.taskHud.openDetailShort',
        'agent.taskHud.dismissTask',
        'chat.imagePreviewLabel',
        'chat.cardPreviewLabel',
        'chat.copyCode',
        'chat.codeCopied',
        'chat.ballBadgeWaitingCount',
        'chat.ballBadgeFailedCount',
        'chat.ballBadgeRunningCount',
        'chat.ballBadgeDoneCount',
        'chat.ballBadgeSeparator',
        'chat.minimizedTaskReply',
        'chat.minimizedTasksHeading',
    ];
    const lineCounts = new Set();
    for (const lang of langs) {
        const raw = fs.readFileSync(path.join(ROOT, `static/locales/${lang}.json`));
        assert.equal(raw.includes(Buffer.from('\r\n')), false, `${lang}.json must use LF`);
        const text = raw.toString('utf8');
        lineCounts.add(text.split('\n').length);
        const obj = JSON.parse(text);
        for (const dotted of expectedKeys) {
            let cur = obj;
            for (const part of dotted.split('.')) cur = cur && cur[part];
            assert.equal(typeof cur, 'string', `${lang}.${dotted} must be a string`);
            assert.ok(cur.trim().length > 0, `${lang}.${dotted} must be non-empty`);
        }
    }
    assert.equal(lineCounts.size, 1, 'all 8 locale files must have identical line counts');
});

test('app-chat-adapter normalizeTaskOutcomeBlock preserves structured uiNotice (camelCase and snake_case)', () => {
    const ADAPTER_SOURCE = flatDomainScript('static/app/app-chat-adapter.js', { preserveSource: true });
    const startIdx = ADAPTER_SOURCE.indexOf('var TASK_OUTCOME_STATUSES');
    const endIdx = ADAPTER_SOURCE.indexOf('function structuredBlocksFrom(', startIdx);
    assert.ok(startIdx > 0 && endIdx > startIdx, 'normalizeTaskOutcomeBlock helpers found');
    const helperSource = ADAPTER_SOURCE.slice(startIdx, endIdx);

    const ctx = vm.createContext({ Object, Array, String, Number, Boolean });
    const normalizeTaskOutcomeBlock = vm.runInContext(
        `(function(){ ${helperSource}\n return normalizeTaskOutcomeBlock; })()`,
        ctx,
    );

    const notice = {
        parts: [
            {
                key: 'agent.hudNotice.usageLimitStopped',
                params: { used: '3k', nested: { key: 'x.y', fallback: 'z' } },
                fallback: 'This task reached the usage limit (3k tokens used).',
            },
        ],
        prefix_text: 'Partial summary',
        joiner: '\n\n',
    };
    const camelOut = normalizeTaskOutcomeBlock({
        type: 'task_outcome',
        commissionId: 'c_u1',
        status: 'blocked',
        title: 'Refactor billing',
        detailRef: { page: 'commission', commission: 'c_u1', tab: 'overview' },
        uiNotice: notice,
    });
    assert.deepEqual(JSON.parse(JSON.stringify(camelOut.uiNotice)), notice);

    const snakeOut = normalizeTaskOutcomeBlock({
        type: 'task_outcome',
        commission_id: 'c_u2',
        status: 'failed',
        title: 'Host restart task',
        detail_ref: { page: 'commission', commission: 'c_u2' },
        ui_notice: {
            parts: [{ key: 'agent.hudNotice.taskFailed.hostRestart', fallback: 'NekoPower restarted.' }],
        },
    });
    assert.deepEqual(JSON.parse(JSON.stringify(snakeOut.uiNotice)), {
        parts: [{ key: 'agent.hudNotice.taskFailed.hostRestart', fallback: 'NekoPower restarted.' }],
    });
});

test('HUD row and yarn-ball preview localize task.ui_notice ahead of English outcome_brief', () => {
    const dict = {
        'agent.hudNotice.taskFailed.hostRestart': '喵能力中途重启了，这件事没有办完。',
        'agent.hudNotice.usageLimitStopped': '已达单件用量上限（已用 {{used}} token），任务已停止。',
    };
    const { win } = loadHudAndAsk({
        t: (key) => (Object.prototype.hasOwnProperty.call(dict, key) ? dict[key] : key),
    });
    const tasks = [
        {
            id: 'c_restart',
            type: 'task_agent',
            status: 'failed',
            outcome_brief: 'NekoPower restarted in the middle of this, so it was not finished.',
            ui_notice: {
                parts: [{
                    key: 'agent.hudNotice.taskFailed.hostRestart',
                    fallback: 'NekoPower restarted in the middle of this, so it was not finished.',
                }],
            },
            params: { description: '部署任务' },
        },
        {
            id: 'c_usage',
            type: 'task_agent',
            status: 'blocked',
            outcome_brief: 'This task reached the usage limit set for one task (5M tokens used).',
            ui_notice: {
                parts: [{
                    key: 'agent.hudNotice.usageLimitStopped',
                    params: { used: '5M' },
                    fallback: 'This task reached the usage limit set for one task (5M tokens used).',
                }],
            },
            params: { description: '分析日志' },
        },
    ];
    win.AgentHUD.updateAgentTaskHUD({ tasks, running_count: 0, queued_count: 0 });
    const rows = win.AgentHUD._hudTasksNow();
    assert.equal(rows.find((r) => r.id === 'c_restart').note, '喵能力中途重启了，这件事没有办完。');
    assert.equal(rows.find((r) => r.id === 'c_usage').note, '已达单件用量上限（已用 5M token），任务已停止。');

    // Yarn-ball hover preview also consumes AgentHUD._renderUiNotice for task.ui_notice.
    const ball = loadBallAndPreview();
    ball.win.AgentHUD._renderUiNotice = win.AgentHUD._renderUiNotice;
    ball.parts.syncAgentTaskBadge(tasks.map((item) => Object.assign({}, item, { terminal_at: Date.now() })));
    const previewLines = ball.parts.getBallTasksPreview().map((item) => item.line);
    assert.equal(previewLines[0], '喵能力中途重启了，这件事没有办完。');
    assert.equal(previewLines[1], '已达单件用量上限（已用 5M token），任务已停止。');
});

test('app-websocket.js agent_notification renders hostRestart/usageLimitStopped ui_notice and merges ui_notice onto task by task_id', () => {
    const body = handlerBody(WS_SOURCE, 'agent_notification');

    const statusCalls = [];
    const hudSnapshots = [];
    const dict = {
        'agent.hudNotice.taskFailed.hostRestart': '喵能力中途重启了，这件事没有办完。',
        'agent.hudNotice.usageLimitStopped': '已达单件用量上限（已用 {{used}} token），任务已停止。',
    };
    const win = {
        t: (key) => (Object.prototype.hasOwnProperty.call(dict, key) ? dict[key] : key),
        setFloatingAgentStatus: (msg, status) => statusCalls.push({ msg, status }),
        maybeShowContentFilterModal: () => {},
        _agentTaskMap: new Map([
            ['c_restart', { id: 'c_restart', status: 'failed', outcome_brief: 'NekoPower restarted in the middle of this.' }],
            ['c_usage', { id: 'c_usage', status: 'blocked', outcome_brief: '' }],
        ]),
        AgentHUD: { updateAgentTaskHUD: (snap) => hudSnapshots.push(snap) },
    };
    const ctx = vm.createContext({
        window: win,
        Object,
        Array,
        String,
        Boolean,
        Date,
        extractNotificationOutcomeBrief: (txt) => String(txt || '').trim(),
        emitAgentTasksUpdated: () => {},
    });
    const runNotif = vm.runInContext(`(function(response){ ${body} })`, ctx);

    const restartNotice = {
        parts: [{ key: 'agent.hudNotice.taskFailed.hostRestart', fallback: 'NekoPower restarted.' }],
    };
    runNotif({
        type: 'agent_notification',
        task_id: 'c_restart',
        status: 'failed',
        text: 'NekoPower restarted.',
        ui_notice: restartNotice,
    });
    assert.deepEqual(statusCalls[0], { msg: '喵能力中途重启了，这件事没有办完。', status: 'failed' });
    // Even when targetTask already had an English fallback outcome_brief, ui_notice is merged onto it.
    assert.deepEqual(JSON.parse(JSON.stringify(win._agentTaskMap.get('c_restart').ui_notice)), restartNotice);

    const usageNotice = {
        parts: [{ key: 'agent.hudNotice.usageLimitStopped', params: { used: '3k' }, fallback: 'Usage limit stopped (3k).' }],
    };
    runNotif({
        type: 'agent_notification',
        task_id: 'c_usage',
        status: 'blocked',
        text: 'Usage limit stopped (3k).',
        ui_notice: usageNotice,
    });
    assert.deepEqual(statusCalls[1], { msg: '已达单件用量上限（已用 3k token），任务已停止。', status: 'blocked' });
    assert.equal(win._agentTaskMap.get('c_usage').outcome_brief, '已达单件用量上限（已用 3k token），任务已停止。');
    assert.deepEqual(JSON.parse(JSON.stringify(win._agentTaskMap.get('c_usage').ui_notice)), usageNotice);
    assert.equal(hudSnapshots.length, 2);
});

test('app-websocket.js agent_notification hands the task HUD only what main_server marked as hud_notice, in the page language', () => {
    const body = handlerBody(WS_SOURCE, 'agent_notification');
    const statusCalls = [];
    const notices = [];
    const win = {
        t: (key, params) => (key === 'agent.hudNotice.lowDisk' ? `磁盘 ${params.disk} 快满了` : key),
        setFloatingAgentStatus: (msg) => statusCalls.push(msg),
        AgentHUD: { showNotice: (source, text) => notices.push([source, text]) },
    };
    const ctx = vm.createContext({ window: win, Object, Array, String, Boolean, Date });
    const runNotif = vm.runInContext(`(function(response){ ${body} })`, ctx);
    const source = { kind: 'system', id: 'low_disk', name: '' };
    runNotif({
        type: 'agent_notification', status: 'completed', text: 'Disk D: is almost full.', hud_notice: source,
        ui_notice: { parts: [{ key: 'agent.hudNotice.lowDisk', params: { disk: 'D:' }, fallback: 'Disk D: is almost full.' }] },
    });
    runNotif({ type: 'agent_notification', status: 'completed', text: 'The result of a task.' });
    assert.deepEqual(notices, [[source, '磁盘 D: 快满了']]);
    // The status line of the small panel still gets both.
    assert.deepEqual(statusCalls, ['磁盘 D: 快满了', 'The result of a task.']);
});

test('app-websocket.js agent_task_update clears stale ui_notice when a failed task resumes and then succeeds', () => {
    const body = handlerBody(WS_SOURCE, 'agent_task_update');

    const staleNotice = {
        parts: [{ key: 'agent.hudNotice.usageLimitStopped', params: { used: '3k' }, fallback: 'Usage limit stopped (3k).' }],
    };
    const win = {
        _agentTaskMap: new Map([
            ['c_retry', {
                id: 'c_retry',
                status: 'blocked',
                outcome_brief: 'Usage limit stopped (3k).',
                ui_notice: staleNotice,
                terminal_at: 12345,
            }],
        ]),
        _agentTaskRemoveTimers: new Map(),
        AgentHUD: { updateAgentTaskHUD: () => {} },
    };
    const ctx = vm.createContext({
        window: win,
        Map,
        Object,
        Array,
        Date,
        console,
        setTimeout: () => 1,
        clearTimeout: () => {},
        setInterval: () => 1,
        clearInterval: () => {},
        AGENT_TASK_TERMINAL_LINGER_MS: 25000,
        isStickyTerminalAgentTask: () => true,
        isGoodbyeUiSuppressed: () => false,
        isLateWordOfDismissedTask: () => false,
        emitAgentTasksUpdated: () => {},
        scheduleAgentTaskReconciliation: () => {},
    });
    const runUpdate = vm.runInContext(`(function(response){ ${body} })`, ctx);

    // Resume even without an explicit ui_notice key clears stale failure notice on the client.
    runUpdate({
        type: 'agent_task_update',
        task: { id: 'c_retry', status: 'running', params: { description: 'Retry task' } },
    });
    assert.equal(win._agentTaskMap.get('c_retry').ui_notice, undefined);
    assert.equal(win._agentTaskMap.get('c_retry').terminal_at, undefined);

    // Subsequent completion without a new ui_notice renders the successful outcome_brief.
    runUpdate({
        type: 'agent_task_update',
        task: { id: 'c_retry', status: 'completed', outcome_brief: 'All checks passed' },
    });
    const finalTask = win._agentTaskMap.get('c_retry');
    assert.equal(finalTask.ui_notice, undefined);
    assert.equal(finalTask.outcome_brief, 'All checks passed');
});

function createSameWindowPreviewApi(view) {
    const calls = [];
    const api = {
        enabled: true,
        bounds: { x: 900, y: 600, width: 88, height: 88 },
        getBounds() { return { ...this.bounds }; },
        getWorkArea: () => ({ x: 0, y: 0, width: 1920, height: 1040 }),
        fitMinimized(options) {
            calls.push(options.reason);
            // 腾地方时撑大，其余时候按「球加气泡」收紧（这里只记下来，不改大小）。
            if (options.reason === 'preview-room') this.bounds = { x: 700, y: 260, width: 400, height: 430 };
            return this.getBounds();
        },
    };
    return { api, calls, view };
}

test('same-window preview waits for the viewport to catch up before measuring and tightening the view', () => {
    const frames = [];
    const { api, calls } = createSameWindowPreviewApi();
    const h = loadBallAndPreview({ electron: true, sameWindowApi: api, requestFrame: (fn) => { frames.push(fn); return frames.length; } });
    h.win.visualViewport.width = 88;
    h.win.visualViewport.height = 88;
    h.parts.syncMinimizedChatMessage();
    h.parts.syncAgentTaskBadge([
        { id: 'c_wait', type: 'task_agent', status: 'waiting_user', question: { id: 'q', kind: 'confirmation', question: '允许写入？' }, familiar: { title: '小码' } },
    ]);
    h.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    const frame = h.overlay.querySelector('.neko-minimized-message-frame');
    assert.ok(frame);
    assert.deepEqual(calls, ['preview-room'], 'no tightening with the 88x88 viewport that is still being reported');
    assert.equal(frame.hasAttribute('data-preview-open'), false, 'not opened at the stale size');

    // 渲染进程收到新尺寸：视口变大、派发 resize。
    h.win.visualViewport.width = 400;
    h.win.visualViewport.height = 430;
    h.win.dispatchEvent({ type: 'resize' });
    assert.deepEqual(calls, ['preview-room', 'preview-open']);
    assert.equal(frame.hasAttribute('data-preview-open'), true);
    assert.equal(frame.style['--message-available-inline-size'], '384px', 'measured with the new viewport');
});

test('same-window preview still opens at the 150ms fallback when no resize arrives, and closing while waiting cancels it', () => {
    const frames = [];
    const { api, calls } = createSameWindowPreviewApi();
    const h = loadBallAndPreview({ electron: true, sameWindowApi: api, requestFrame: (fn) => { frames.push(fn); return frames.length; } });
    h.win.visualViewport.width = 88;
    h.win.visualViewport.height = 88;
    h.parts.syncMinimizedChatMessage();
    h.parts.syncAgentTaskBadge([
        { id: 'c_wait', type: 'task_agent', status: 'waiting_user', question: { id: 'q', kind: 'confirmation', question: '允许写入？' }, familiar: { title: '小码' } },
    ]);
    h.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    const frame = h.overlay.querySelector('.neko-minimized-message-frame');
    assert.equal(frames.length, 0, 'no rAF polling loop is scheduled');
    assert.equal(frame.hasAttribute('data-preview-open'), false);
    const firstFallback = h.timers.find((t) => !t.cleared && t.ms === 150);
    assert.ok(firstFallback, 'expected single 150ms safety fallback timer');
    firstFallback.fn();
    assert.deepEqual(calls, ['preview-room', 'preview-open']);
    assert.equal(frame.hasAttribute('data-preview-open'), true);

    // 再开一次但在等视口时关掉：取消 150ms 兜底，不再打开，视图缩回。
    h.win.dispatchEvent({ type: 'pointerdown', target: h.document.body, pointerType: 'mouse', button: 0 });
    api.bounds = { x: 900, y: 600, width: 88, height: 88 };
    calls.length = 0;
    frame.toggleAttribute('data-preview-open', false);
    h.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    assert.deepEqual(calls, ['preview-room']);
    const secondFallback = h.timers.filter((t) => !t.cleared && t.ms === 150).at(-1);
    assert.ok(secondFallback);
    h.win.dispatchEvent({ type: 'pointerdown', target: h.document.body, pointerType: 'mouse', button: 0 });
    assert.equal(secondFallback.cleared, true, 'fallback timer cleared on close');
    secondFallback.fn();
    assert.equal(frame.hasAttribute('data-preview-open'), false);
    assert.ok(calls.includes('preview-closed'));
    assert.ok(!calls.includes('preview-open'));
});

test('same-window preview opens at once when reserving room does not change the view size and viewport already matches', () => {
    const { api, calls } = createSameWindowPreviewApi();
    api.bounds = { x: 700, y: 260, width: 400, height: 430 };
    const h = loadBallAndPreview({ electron: true, sameWindowApi: api, requestFrame: () => { throw new Error('no wait expected'); } });
    h.win.visualViewport.width = 400;
    h.win.visualViewport.height = 430;
    h.parts.syncMinimizedChatMessage();
    h.parts.syncAgentTaskBadge([
        { id: 'c_wait', type: 'task_agent', status: 'waiting_user', question: { id: 'q', kind: 'confirmation', question: '允许写入？' }, familiar: { title: '小码' } },
    ]);
    h.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    const frame = h.overlay.querySelector('.neko-minimized-message-frame');
    assert.deepEqual(calls, ['preview-room', 'preview-open']);
    assert.equal(frame.hasAttribute('data-preview-open'), true);
    assert.equal(h.timers.some((t) => !t.cleared && t.ms === 150), false, 'no fallback timer needed on fast-path');
});

function openSameWindowPreviewHarness() {
    const frames = [];
    const { api, calls } = createSameWindowPreviewApi();
    const h = loadBallAndPreview({ electron: true, sameWindowApi: api, requestFrame: (fn) => { frames.push(fn); return frames.length; } });
    h.win.visualViewport.width = 88;
    h.win.visualViewport.height = 88;
    h.parts.syncMinimizedChatMessage();
    h.parts.syncAgentTaskBadge([
        { id: 'c_wait', type: 'task_agent', status: 'waiting_user', question: { id: 'q', kind: 'confirmation', question: '允许写入？' }, familiar: { title: '小码' } },
    ]);
    const viewportCatchesUp = () => {
        h.win.visualViewport.width = 400;
        h.win.visualViewport.height = 430;
        h.win.dispatchEvent({ type: 'resize' });
    };
    return { h, api, calls, frames, viewportCatchesUp };
}

test('same-window preview waiting to open is closed when its content goes away', () => {
    const { h, calls, viewportCatchesUp } = openSameWindowPreviewHarness();
    h.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    const frame = h.overlay.querySelector('.neko-minimized-message-frame');
    h.parts.syncAgentTaskBadge([]);
    assert.ok(calls.includes('preview-closed'), 'the waiting preview is cancelled and the view shrinks back');
    assert.equal(frame.hidden, true);
    viewportCatchesUp();
    assert.equal(frame.hasAttribute('data-preview-open'), false, 'removed tasks are not shown later');
    assert.ok(!calls.includes('preview-open'));
});

test('same-window preview updates while waiting join the same wait instead of measuring the stale viewport', () => {
    const { h, calls, viewportCatchesUp } = openSameWindowPreviewHarness();
    h.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    const frame = h.overlay.querySelector('.neko-minimized-message-frame');
    h.parts.syncAgentTaskBadge([
        { id: 'c_wait', type: 'task_agent', status: 'waiting_user', question: { id: 'q', kind: 'confirmation', question: '允许写入？' }, familiar: { title: '小码' } },
        { id: 'c_run', type: 'task_agent', status: 'running', doing: '检索代码', familiar: { title: '侦察' } },
    ]);
    assert.deepEqual(calls.filter((reason) => reason !== 'preview-room'), [], 'nothing is tightened before the viewport catches up');
    viewportCatchesUp();
    assert.equal(frame.hasAttribute('data-preview-open'), true);
    assert.equal(calls.filter((reason) => reason !== 'preview-room').length, 1, 'one settle for the merged wait');
    assert.equal(frame.style['--message-available-inline-size'], '384px');
});

test('an old close animation finishing does not hide a same-window preview that is waiting to reopen', async () => {
    const { h, api, calls, viewportCatchesUp } = openSameWindowPreviewHarness();
    h.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    viewportCatchesUp();
    const frame = h.overlay.querySelector('.neko-minimized-message-frame');
    assert.equal(frame.hasAttribute('data-preview-open'), true);
    // 关掉，关闭动画的回调还没跑（下一个微任务）就又移入球；视图这次要重新撑大。
    h.win.dispatchEvent({ type: 'pointerdown', target: h.document.body, pointerType: 'mouse', button: 0 });
    api.bounds = { x: 900, y: 600, width: 88, height: 88 };
    h.win.visualViewport.width = 88;
    h.win.visualViewport.height = 88;
    h.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    await Promise.resolve();
    await Promise.resolve();
    assert.equal(frame.hidden, false, 'the stale close callback leaves the new preview alone');
    calls.length = 0;
    viewportCatchesUp();
    assert.equal(frame.hasAttribute('data-preview-open'), true);
    assert.deepEqual(calls, ['preview-open']);
});

test('a same-window reply stays unread when its deferred preview is dismissed before it opens', () => {
    const { h, api, viewportCatchesUp } = openSameWindowPreviewHarness();
    h.parts.handleMinimizedChatMessageChange({ key: 'reply-1', text: '新的回复' });
    assert.equal(h.shell.hasAttribute('data-minimized-message-unread'), true);
    h.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    h.win.dispatchEvent({ type: 'pointerdown', target: h.document.body, pointerType: 'mouse', button: 0 });
    assert.equal(h.shell.hasAttribute('data-minimized-message-unread'), true, 'never shown, so still unread');

    api.bounds = { x: 900, y: 600, width: 88, height: 88 };
    h.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    assert.equal(h.shell.hasAttribute('data-minimized-message-unread'), true, 'still waiting to open');
    viewportCatchesUp();
    assert.equal(h.shell.hasAttribute('data-minimized-message-unread'), false, 'read once actually shown');
});

test('the ball keeps its unread star dark while the same words are being written beside her head', () => {
    const h = loadBallAndPreview({ electron: false });
    const unread = () => h.shell.hasAttribute('data-minimized-message-unread');
    const say = (phase, turnId) => h.win.dispatchEvent({ type: 'neko-head-words', detail: { phase, turnId } });
    h.parts.handleMinimizedChatMessageChange({ key: 'turn:t0', text: '上一条还没看' });
    assert.equal(unread(), true);
    // She has started the next turn, but the ball still holds the one before it.
    say('speaking', 't1');
    assert.equal(unread(), true);
    h.parts.handleMinimizedChatMessageChange({ key: 'turn:t1', text: '新的回复' });
    assert.equal(unread(), false);
    // The end of an earlier turn says nothing about this one.
    say('end', 't0');
    assert.equal(unread(), false);
    say('end', 't1');
    assert.equal(unread(), true, 'she is done: the star lights up');

    // Her page went away without saying so.
    h.parts.handleMinimizedChatMessageChange({ key: 'turn:t2', text: '再下一条' });
    say('speaking', 't2');
    assert.equal(unread(), false);
    h.timers.filter((t) => !t.cleared && t.ms === 8000).at(-1).fn();
    assert.equal(unread(), true);
});

test('a same-window task replaced while the preview waited to open stays unread', () => {
    const { h, viewportCatchesUp } = openSameWindowPreviewHarness();
    const failedA = { id: 'c_fail_a', type: 'task_agent', status: 'failed', terminal_at: Date.now(), outcome_brief: '编译失败', familiar: { title: '小码' } };
    h.parts.syncAgentTaskBadge([failedA]);
    assert.equal(h.shell.getAttribute('data-neko-ball-badge-mode'), 'failed');
    h.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    // 等视口时来了三个等用户回答的任务，前三项里没有 A 了。
    const waiting = [1, 2, 3].map((n) => ({
        id: 'c_wait_' + n, type: 'task_agent', status: 'waiting_user',
        question: { id: 'q' + n, kind: 'confirmation', question: '允许？' + n }, familiar: { title: '猫' + n },
    }));
    h.parts.syncAgentTaskBadge([failedA, ...waiting]);
    viewportCatchesUp();
    const frame = h.overlay.querySelector('.neko-minimized-message-frame');
    assert.equal(frame.hasAttribute('data-preview-open'), true);
    h.win.dispatchEvent({ type: 'pointerdown', target: h.document.body, pointerType: 'mouse', button: 0 });
    h.parts.syncAgentTaskBadge([failedA]);
    assert.equal(h.shell.getAttribute('data-neko-ball-badge-mode'), 'failed', 'A was never shown, so it is still unread');
});

test('Escape cancels a same-window preview that is still waiting to open', () => {
    const { h, calls, viewportCatchesUp } = openSameWindowPreviewHarness();
    h.header.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse', buttons: 0 });
    const frame = h.overlay.querySelector('.neko-minimized-message-frame');
    h.win.dispatchEvent({ type: 'keydown', key: 'Escape' });
    assert.ok(calls.includes('preview-closed'));
    viewportCatchesUp();
    assert.equal(frame.hasAttribute('data-preview-open'), false, 'Escape is not ignored while waiting');
    assert.ok(!calls.includes('preview-open'));
});
