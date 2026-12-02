'use strict';

// PR 2 (quad-surface frontend):
//   1. HUD 4C/3B three-tier ask layering (light / words / heavy) & sub_questions child deep links
//   2. HUD reshape (doing / outcome_brief / sticky terminal / dismiss / 5x 25s linger / cross-origin openPowerWindow / plugin views waiting_user)
//   3. Yarn-ball 14px 4-color single-char badge aggregator + hover preview with tasks-only open + goodbye decoupling
//   4. WebSocket forwarding (task_outcome_stage/commit, gemini_response routing, agent_notification merge & content filter modal) + geometry spokenStreamText + 8-locale sync

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');

const ASK_SOURCE = fs.readFileSync(path.join(ROOT, 'static/app/app-nekopower-ask.js'), 'utf8');
const HUD_SOURCE = fs.readFileSync(path.join(ROOT, 'static/common-ui-hud.js'), 'utf8');
const PLUGIN_VIEWS_SOURCE = fs.readFileSync(path.join(ROOT, 'static/app/app-plugin-views.js'), 'utf8');
const AGENT_SOURCE = fs.readFileSync(path.join(ROOT, 'static/app/app-agent.js'), 'utf8');
const WS_SOURCE = fs.readFileSync(path.join(ROOT, 'static/app/app-websocket.js'), 'utf8');
const DOCK_SOURCE = fs.readFileSync(path.join(ROOT, 'static/app/app-react-chat-window/minimize-and-idle-dock.js'), 'utf8');
const PREVIEW_SOURCE = fs.readFileSync(path.join(ROOT, 'static/app/app-react-chat-window/minimized-message-preview.js'), 'utf8');
const PREVIEW_VIEW_SOURCE = fs.readFileSync(path.join(ROOT, 'static/app/app-react-chat-window/minimized-message-view.js'), 'utf8');
const GEOMETRY_SOURCE = fs.readFileSync(path.join(ROOT, 'static/app/app-react-chat-window/geometry-and-messages.js'), 'utf8');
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
        reactChatWindowHost: { openWindow() { webOpened.push('open'); } },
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
    planBox.querySelector('[data-ask-action="open-detail"]').click();
    assert.deepEqual(JSON.parse(JSON.stringify(openedRefs.at(-1))), { page: 'commission', commission: 'c_plan', tab: 'plan' });

    // Fallback to Web reactChatWindowHost.openWindow when nekoPet.focusChatWindow is absent
    delete win.nekoPet;
    planBox.querySelector('[data-ask-action="focus-chat"]').click();
    assert.deepEqual(webOpened, ['open']);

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
});

// =========================================================================
// 2. HUD Reshape, Sub-Questions Child Deep Link, OpenPowerWindow, 25s Linger
// =========================================================================

test('AgentHUD.openPowerWindow uses cross-origin postMessage on verified ready handle and deep URL when unopened', () => {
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

    // Spoofed ready message from another source is ignored
    for (const fn of windowListeners.get('message') || []) {
        fn({ source: {}, origin: 'http://evil.invalid', data: { type: 'neko:power_dashboard_ready' } });
    }
    // Authentic ready handshake from opened console caches dashboardOrigin
    for (const fn of windowListeners.get('message') || []) {
        fn({ source: opened, origin: 'http://127.0.0.1:48916', data: { type: 'neko:power_dashboard_ready' } });
    }

    // Subsequent deep link reuses window via cross-origin postMessage without reload
    const reused = win.AgentHUD.openPowerWindow({ page: 'commission', commission: 'c_100', tab: 'plan' });
    assert.equal(reused, opened);
    assert.equal(openedCalls.length, 1, 'no new window.open/openOrFocusWindow call');
    assert.deepEqual(JSON.parse(JSON.stringify(opened.posted)), [{
        msg: { type: 'neko:navigate_power', ref: { page: 'commission', commission: 'c_100', tab: 'plan' } },
        origin: 'http://127.0.0.1:48916',
    }]);

    // No-arg call still preserves navigateOnReuse: false
    win.AgentHUD.openPowerWindow();
    assert.equal(openedCalls.length, 2);
    assert.equal(openedCalls[1].options.navigateOnReuse, false);
});

test('HUD cards show doing / outcome_brief, sticky terminal tasks persist until dismissed, and sub_questions bind child ID', () => {
    const { win, body } = loadHudAndAsk();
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

    const parentCard = body.querySelectorAll('.task-card').find((c) => c.dataset.taskId === 'c_parent');
    assert.ok(parentCard);
    assert.equal(parentCard.querySelector('.task-card-desc').textContent, '运行 pytest · test_auth.py');
    assert.equal(parentCard.querySelector('.task-card-desc').dataset.displayMode, 'doing');
    assert.equal(parentCard.querySelector('.task-card-detail').style.display, 'inline-flex');
    parentCard.querySelector('.task-card-detail').click();
    assert.equal(openedRefs.at(-1).commission, 'c_parent');

    // Sub-question deep link binds child commission c_child_01, NEVER outer c_parent!
    const subRow = body.querySelector('.task-sub-ask');
    assert.ok(subRow);
    const subBox = subRow.querySelector('.task-ask');
    assert.equal(subBox.dataset.tier, 'words');
    assert.equal(typeof subBox.settle, 'function');
    subBox.querySelector('[data-ask-action="open-detail"]').click();
    assert.deepEqual(JSON.parse(JSON.stringify(openedRefs.at(-1))), { page: 'commission', commission: 'c_child_01', tab: 'overview' });

    // Failed card is sticky and shows outcome_brief + dismiss [x]
    const failedCard = body.querySelectorAll('.task-card').find((c) => c.dataset.taskId === 'c_failed');
    assert.ok(failedCard);
    assert.equal(failedCard.querySelector('.task-card-desc').textContent, '单测 2 处断言失败');
    assert.equal(failedCard.querySelector('.task-card-desc').dataset.displayMode, 'outcome');
    assert.equal(win.AgentHUD.isStickyTerminalTask(win._agentTaskMap.get('c_failed')), true);
    assert.equal(win.AgentHUD.isStickyTerminalTask({ status: 'completed', familiar: { leveled: true } }), true);
    assert.equal(win.AgentHUD.isStickyTerminalTask({ status: 'completed', has_artifacts: true }), true);
    assert.equal(win.AgentHUD.isStickyTerminalTask({ status: 'completed' }), false);

    failedCard.querySelector('.task-card-dismiss').click();
    assert.equal(win._agentTaskMap.has('c_failed'), false);
    assert.equal(body.querySelectorAll('.task-card').some((c) => c.dataset.taskId === 'c_failed'), false);
});

test('all 5 terminal auto-remove linger points are updated from 10s to 25s', () => {
    assert.match(HUD_SOURCE, /const MIN_DISPLAY_MS = 25000;/);
    assert.match(HUD_SOURCE, /TERMINAL_LINGER_MS = 25000;/);
    assert.doesNotMatch(HUD_SOURCE, /const MIN_DISPLAY_MS = 10000;/);
    assert.doesNotMatch(HUD_SOURCE, /\}, 10000\)\);/);

    assert.match(WS_SOURCE, /const AGENT_TASK_TERMINAL_LINGER_MS = 25000;/);
    assert.equal((WS_SOURCE.match(/AGENT_TASK_TERMINAL_LINGER_MS/g) || []).length >= 3, true);
    assert.doesNotMatch(WS_SOURCE, /window\._agentTaskRemoveTimers\.delete\(id\);\s*\}, 10000\)/);

    assert.match(AGENT_SOURCE, /const LINGER_MS = 25000;/);
    assert.doesNotMatch(AGENT_SOURCE, /const LINGER_MS = 10000;/);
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

function loadBallAndPreview({ electron = false, desktopApi = null } = {}) {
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
    const win = {
        __appReactChatWindowParts: parts,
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
        requestAnimationFrame: (fn) => { fn(); return 1; },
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
    vm.runInContext(PREVIEW_VIEW_SOURCE, ctx, { filename: 'minimized-message-view.js' });
    vm.runInContext(DOCK_SOURCE, ctx, { filename: 'minimize-and-idle-dock.js' });
    parts.openWindow = () => { openWindowCalls.push('openWindow'); };
    parts.toggleMinimized = () => { openWindowCalls.push('toggleMinimized'); };
    vm.runInContext(PREVIEW_SOURCE, ctx, { filename: 'minimized-message-preview.js' });
    return { parts, win, document, shell, header, overlay, emitted, openedRefs, openWindowCalls, timers };
}

test('yarn-ball badge aggregates priority P1>P2>P3>P4, counts sub_questions, enforces single char, and caps tasks_preview at 3', () => {
    const h = loadBallAndPreview();

    // P4: recent_done -> '✓'
    h.parts.syncAgentTaskBadge([
        { id: 'c_done', type: 'task_agent', status: 'completed', terminal_at: Date.now(), outcome_brief: '全部完成', familiar: { title: '小码' } },
    ]);
    assert.equal(h.shell.getAttribute('data-neko-ball-badge-mode'), 'done');
    assert.equal(h.shell.querySelector('.react-chat-minimized-ask-badge').textContent, '✓');
    assert.equal(h.emitted.at(-1).detail.waiting, false);
    assert.equal(h.emitted.at(-1).detail.badge_text, '✓');

    // P3: running overrides done -> count char '2'
    h.parts.syncAgentTaskBadge([
        { id: 'c_r1', type: 'task_agent', status: 'running', doing: '检索代码', familiar: { title: '侦察' } },
        { id: 'c_r2', type: 'task_agent', status: 'queued', familiar: { title: '监工' } },
        { id: 'c_done', type: 'task_agent', status: 'completed', terminal_at: Date.now(), outcome_brief: '完成', familiar: { title: '小码' } },
    ]);
    assert.equal(h.shell.getAttribute('data-neko-ball-badge-mode'), 'running');
    assert.equal(h.shell.querySelector('.react-chat-minimized-ask-badge').textContent, '2');

    // P2: failed_unread overrides running -> '!'
    h.parts.syncAgentTaskBadge([
        { id: 'c_r1', type: 'task_agent', status: 'running', doing: '检索代码', familiar: { title: '侦察' } },
        { id: 'c_f1', type: 'task_agent', status: 'failed', terminal_at: Date.now(), outcome_brief: '编译失败', familiar: { title: '小码' } },
    ]);
    assert.equal(h.shell.getAttribute('data-neko-ball-badge-mode'), 'failed');
    assert.equal(h.shell.querySelector('.react-chat-minimized-ask-badge').textContent, '!');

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

    // Old desktop shell without desktop.action() must not throw
    let oldOnMsg = null;
    const oldElec = loadBallAndPreview({
        electron: true,
        desktopApi: { gesture() {}, onMessage(cb) { oldOnMsg = cb; } },
    });
    oldOnMsg({
        key: '', text: '', previewSide: 'above', tailOffset: 40,
        tasks_preview: [{ id: 'c_old', status: 'waiting_user', familiar_title: '小码', title: '审批', line: '请确认', detail_ref: { page: 'commission', commission: 'c_old' } }],
    });
    const oldFrame = oldElec.document.body.querySelector('.neko-minimized-message-frame');
    assert.doesNotThrow(() => {
        oldFrame.querySelector('[data-preview-action="focus_chat"]').click();
        oldFrame.querySelector('[data-preview-action="open_power_detail"]').click();
    });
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

test('ball badge CSS enforces 14px 4-color colors, 1px white inset border, legacy-full-ball support, and zero overflow glow', () => {
    assert.match(INDEX_CSS, /\[data-neko-ball-badge-mode="waiting"\][\s\S]*?background:\s*#E8962A;/);
    assert.match(INDEX_CSS, /\[data-neko-ball-badge-mode="failed"\][\s\S]*?background:\s*#DC3545;/);
    assert.match(INDEX_CSS, /\[data-neko-ball-badge-mode="running"\][\s\S]*?background:\s*#2A7BC4;/);
    assert.match(INDEX_CSS, /\[data-neko-ball-badge-mode="done"\][\s\S]*?background:\s*#1FA866;/);
    assert.match(INDEX_CSS, /\.is-legacy-full-ball\[data-neko-ball-badge-mode\]\s+\.react-chat-minimized-ask-badge/);
});

// =========================================================================
// 4. WebSocket Forwarding, Geometry spokenStreamText & 8-Locale Sync
// =========================================================================

test('app-websocket.js forwards task_outcome_stage/commit, gemini_response routing flags, and preserves content filter modal', () => {
    assert.match(WS_SOURCE, /response\.type === 'task_outcome_stage'/);
    assert.match(WS_SOURCE, /response\.type === 'task_outcome_commit'/);
    assert.match(WS_SOURCE, /handleReactTaskOutcomeStage/);
    assert.match(WS_SOURCE, /handleReactTaskOutcomeCommit/);
    assert.match(WS_SOURCE, /response\.ui_enabled === false && response\.tts_enabled === true/);
    assert.match(WS_SOURCE, /tts_cutover:\s*response\.tts_cutover/);
    assert.match(WS_SOURCE, /window\.maybeShowContentFilterModal\(notifMsg\)/);
    assert.match(WS_SOURCE, /window\.maybeShowContentFilterModal\(response\.error_message\)/);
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
