'use strict';

// 快捷面板里「喵能力」那一行，和它背后的那份状态：
// - static/js/agent_ui_v2.js 的 window.nekoAgentPower：面板里的星、喵能力小面板里的旧总开关看的是同一份、走的是同一条请求；
// - static/avatar/avatar-ui-menu-power.js：五种现状各写什么、有事在办时先问一句、隐藏入口不动总开关。
// 两份都在 vm 里跑真实源码，后端用一个内存里的假的顶替。排版（对没对齐、放不放得下）在
// tests/frontend/test_quick_panel_power.py 里用真浏览器看。

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');
const read = (file) => fs.readFileSync(path.join(ROOT, file), 'utf8');
const STATE_SOURCE = read('static/js/agent_ui_v2.js');
const ROW_SOURCE = read('static/avatar/avatar-ui-menu-power.js');
const WORDS = JSON.parse(read('static/locales/zh-CN.json'));
const PREFIX = 'live2d';

class FakeNode {
    constructor(document, tag) {
        this.ownerDocument = document;
        this.tagName = String(tag).toUpperCase();
        this.children = [];
        this.parentNode = null;
        this.attributes = new Map();
        this.dataset = {};
        this.style = { setProperty(name, value) { this[name] = value; } };
        this.listeners = new Map();
        this.hidden = false;
        this.text = '';
        this.title = '';
        this.id = '';
        const classes = new Set();
        this.classList = {
            add: (...names) => names.forEach((name) => classes.add(name)),
            remove: (...names) => names.forEach((name) => classes.delete(name)),
            contains: (name) => classes.has(name),
            toggle: (name, on) => { if (on === undefined ? !classes.has(name) : on) classes.add(name); else classes.delete(name); }
        };
    }
    set className(value) { String(value).split(/\s+/).filter(Boolean).forEach((name) => this.classList.add(name)); }
    get textContent() { return this.text + this.children.map((child) => child.textContent).join(''); }
    set textContent(value) { this.children = []; this.text = String(value); }
    get isConnected() { return this === this.ownerDocument.body || (!!this.parentNode && this.parentNode.isConnected); }
    appendChild(child) { child.parentNode = this; this.children.push(child); return child; }
    remove() {
        if (this.parentNode) this.parentNode.children = this.parentNode.children.filter((child) => child !== this);
        this.parentNode = null;
    }
    contains(node) { for (let at = node; at; at = at.parentNode) if (at === this) return true; return false; }
    setAttribute(name, value) { this.attributes.set(name, String(value)); if (name === 'title') this.title = String(value); }
    getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
    removeAttribute(name) { this.attributes.delete(name); if (name === 'title') this.title = ''; }
    addEventListener(type, listener) { this.listeners.set(type, [...(this.listeners.get(type) || []), listener]); }
    fire(type, more) {
        const event = { type, target: this, key: '', stopPropagation() {}, preventDefault() {}, ...more };
        (this.listeners.get(type) || []).forEach((listener) => listener(event));
    }
    focus() { this.ownerDocument.activeElement = this; }
    getBoundingClientRect() { return { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
    get clientWidth() { return 0; }
    get offsetWidth() { return 0; }
    get offsetHeight() { return 0; }
    walk(visit) { visit(this); this.children.forEach((child) => child.walk(visit)); }
    find(name) { let found = null; this.walk((node) => { if (!found && node.classList.contains(name)) found = node; }); return found; }
}

const tick = () => new Promise((resolve) => setImmediate(resolve));
const settle = async () => { for (let i = 0; i < 12; i += 1) await tick(); };

// agent：假的后端。enabled / ready / busy / waiting 直接改；up、countsUp 关掉就是连不上。
// 每个请求的答复在它到的时候就定好了。hold(地址) 以后，那个地址的答复先扣着，放进 agent.held，由测试决定谁先送到
function load({ agent: init = {}, stored, security = true } = {}) {
    const agent = {
        enabled: true, ready: true, up: true, countsUp: true, revision: 1, busy: 0, waiting: 0, first: null,
        refuse: false, calls: [], held: [], holding: new Set(), ...init
    };
    const timers = [];
    const listeners = new Map();
    const storage = new Map(stored === undefined ? [] : [['neko.powerEntry.hidden', stored]]);
    const toasts = [];
    const events = [];
    const document = { hidden: false, activeElement: null, listeners: new Map() };
    document.body = new FakeNode(document, 'body');
    document.createElement = (tag) => new FakeNode(document, tag);
    const all = (accept) => { const found = []; document.body.walk((node) => { if (accept(node)) found.push(node); }); return found; };
    document.getElementById = (id) => all((node) => node.id === id)[0] || null;
    document.querySelectorAll = (selector) => {
        assert.equal(selector, '[data-power-entry="true"]');
        return all((node) => node.getAttribute('data-power-entry') === 'true');
    };
    document.addEventListener = (type, listener) => document.listeners.set(type, [...(document.listeners.get(type) || []), listener]);

    const snapshot = () => ({
        revision: agent.revision, server_online: true, analyzer_enabled: agent.enabled,
        flags: { agent_enabled: agent.enabled }, capabilities: {}, task_hud_visible: null,
        gate: agent.ready ? { ready: true, reasons: [] } : { ready: false, reasons: ['no model'] }
    });
    const reply = (status, body) => ({ ok: status === 200, status, json: async () => body, clone() { return this; } });
    const answer = (url, body) => {
        if (!agent.up) return reply(502, {});
        if (url === '/api/agent/state') return reply(200, { success: true, snapshot: snapshot() });
        if (url === '/api/agent/familiars/counts') {
            return agent.countsUp
                ? reply(200, { success: true, busy: agent.busy, waiting: agent.waiting, first_waiting: agent.first })
                : reply(502, { success: false });
        }
        if (url === '/api/agent/command') {
            if (agent.refuse) return reply(502, { success: false });
            if (body.command === 'set_agent_enabled') agent.enabled = body.enabled;
            agent.revision += 1;
            return reply(200, { success: true });
        }
        if (url === '/api/config/page_config') return reply(200, { autostart_csrf_token: 'token' });
        throw new Error(`nobody should ask for ${url}`);
    };
    const fetch = async (url, options = {}) => {
        const { signal } = options;
        if (signal && signal.aborted) throw new Error('aborted');
        const body = options.body ? JSON.parse(options.body) : null;
        agent.calls.push(body ? `${url} ${body.command} ${body.enabled}` : url);
        const said = answer(url, body);
        if (!agent.holding.has(url)) return said;
        return new Promise((resolve, reject) => {
            if (signal) signal.addEventListener('abort', () => reject(new Error('aborted')));
            agent.held.push({ url, signal, deliver: async () => { resolve(said); await settle(); } });
        });
    };

    const window = {
        innerHeight: 900,
        t: (key, params = {}) => {
            const text = key.split('.').reduce((at, part) => (at ? at[part] : undefined), WORDS);
            return typeof text === 'string' ? text.replace(/\{\{(\w+)\}\}/g, (_, name) => String(params[name])) : key;
        },
        lanlan_config: { lanlan_name: 'Neko' },
        nekoLocalMutationSecurity: security ? { getMutationHeaders: async () => ({ 'X-CSRF-Token': 'token' }) } : undefined,
        localStorage: { getItem: (key) => (storage.has(key) ? storage.get(key) : null), setItem: (key, value) => storage.set(key, String(value)) },
        addEventListener(type, listener) { listeners.set(type, [...(listeners.get(type) || []), listener]); },
        dispatchEvent(event) { events.push(event.type); (listeners.get(event.type) || []).forEach((listener) => listener(event)); return true; },
        showStatusToast: (message) => toasts.push(message)
    };
    class CustomEvent { constructor(type, more = {}) { this.type = type; this.detail = more.detail; } }
    const element = (tag, className, text) => {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined && text !== null) node.textContent = text;
        return node;
    };
    const tr = (key, fallback, params) => { const text = window.t(key, params); return text === key ? fallback : text; };
    window.NekoAvatarMenu = {
        kit: {
            tr, el: element,
            textNode: (tag, className, key, fallback) => element(tag, className, tr(key, fallback)),
            icon: (name, className) => element('svg', className),
            onActivate: (node, handler) => node.addEventListener('click', handler)
        }
    };
    const flashes = [];
    // 样式库只换成最小的替身：星画成什么样、按了什么时候算数，是 NekoUI.createStarSwitch 自己的事
    window.NekoUI = {
        createStarSwitch(options) {
            const node = element('button', 'nk-starswitch');
            let state = '';
            let busy = false;
            node.addEventListener('click', () => { if (state !== 'unread' && !busy) options.onPress(state, node); });
            return {
                element: node,
                get state() { return state; },
                get busy() { return busy; },
                setState(next) { state = next; },
                setBusy(next) { busy = next; },
                setHint(text) { node.title = text; },
                flash() { flashes.push(state); }
            };
        },
        createButton: (options) => element('button', 'nk-btn', options.label),
        smoothSwap: (node, mutate) => mutate(),
        playLeave: (node, done) => done()
    };
    const context = vm.createContext({
        window, document, fetch, CustomEvent, AbortController, console: { ...console, log() {} }, performance: { now: () => 0 },
        getComputedStyle: () => ({ paddingRight: '8px' }),
        setTimeout: (run, ms) => { const timer = { run, ms, dead: false }; timers.push(timer); return timer; },
        clearTimeout: (timer) => { if (timer) timer.dead = true; }
    });
    vm.runInContext(STATE_SOURCE, context, { filename: 'agent_ui_v2.js' });
    vm.runInContext(ROW_SOURCE, context, { filename: 'avatar-ui-menu-power.js' });

    // 喵能力小面板里的旧总开关
    const master = document.body.appendChild(element('input'));
    master.id = `${PREFIX}-agent-master`;
    master.checked = false;
    // 它下面的一颗子开关
    const browser = document.body.appendChild(element('input'));
    browser.id = `${PREFIX}-agent-browser`;
    browser.checked = false;
    window.initAgentUiV2();

    const popup = document.body.appendChild(element('div'));
    popup.id = `${PREFIX}-popup-settings`;
    const opened = [];
    const row = popup.appendChild(window.NekoAvatarMenu.buildPowerRow({ prefix: PREFIX, popup, open: () => opened.push('console') }));
    const spark = popup._nkPowerView.toggle;
    const panel = (type) => window.dispatchEvent(new CustomEvent(`neko-avatar-popup-${type}`, { detail: { buttonId: 'settings', popupId: popup.id } }));
    return {
        agent, window, document, popup, row, spark, master, browser, opened, toasts, events, storage, flashes,
        words: () => row.find('nk-quick__power-status').textContent,
        tone: () => row.find('nk-quick__power-status').dataset.tone || '',
        card: () => popup.find('nk-powerask'),
        press: async () => { spark.element.fire('click'); await settle(); },
        open: async () => { popup.style.display = 'flex'; panel('opening'); await settle(); },
        close: async () => { popup.style.display = 'none'; panel('closing'); await settle(); },
        push: async (patch) => {
            Object.assign(agent, patch);
            agent.revision += 1;
            window.applyAgentStatusSnapshotToUI(snapshot(), { sourceCharacter: 'Neko' });
            await settle();
        },
        // 到点了的那些：setTimeout 里排着、没取消的，按毫秒数跑
        run: async (ms) => {
            timers.filter((timer) => !timer.dead && timer.ms === ms).forEach((timer) => { timer.dead = true; timer.run(); });
            await settle();
        },
        hold: (url) => agent.holding.add(url),
        letGo: (url) => agent.holding.delete(url),
        waits: (ms) => timers.filter((timer) => !timer.dead && timer.ms === ms).length,
        commands: () => agent.calls.filter((call) => call.startsWith('/api/agent/command')),
        asked: (url) => agent.calls.filter((call) => call === url).length,
        storageEvent: (newValue) => (listeners.get('storage') || []).forEach((listener) => listener({ key: 'neko.powerEntry.hidden', newValue }))
    };
}

const POLL_MS = 5000;
const RETRY_MS = 600;
const ANSWER_MS = 4000;   // 问一次最多等这么久
const SWITCH_MS = 10000;   // 换一次最多等这么久
const STATE = '/api/agent/state';
const COUNTS = '/api/agent/familiars/counts';
const COMMAND = '/api/agent/command';

// ── 现状 ──

for (const [name, agent, spark, words, tone] of [
    ['off', { enabled: false, busy: 3 }, 'off', '', ''],
    ['idle', {}, 'on', '空闲', ''],
    ['busy', { busy: 3 }, 'on', '3 只在忙', ''],
    ['waiting, whoever else is busy', { busy: 2, waiting: 1 }, 'on', '1 件等你回话', 'waiting'],
    ['not ready, whoever is at work', { ready: false, busy: 2, waiting: 1 }, 'warn', '没准备好', 'warn']
]) {
    test(`what the row says when NekoPower is ${name}`, async () => {
        const page = load({ agent });
        await page.open();
        assert.equal(page.spark.state, spark);
        assert.equal(page.words(), words);
        assert.equal(page.tone(), tone);
        assert.notEqual(page.spark.element.title, '');
    });
}

test('nothing is asked before the panel is open, nor for how many are busy while it is off', async () => {
    const page = load({ agent: { enabled: false } });
    await settle();
    assert.equal(page.waits(POLL_MS), 0);

    await page.open();
    const opened = page.asked(STATE);
    await page.run(POLL_MS);
    assert.equal(page.asked(STATE), opened + 1, 'asked again while it is open');
    assert.equal(page.asked(COUNTS), 0);

    await page.close();
    assert.equal(page.waits(POLL_MS), 0, 'asking stops with the panel');
});

test('the row follows what changes while the panel is open', async () => {
    const page = load();
    await page.open();
    page.agent.busy = 2;
    await page.run(POLL_MS);
    assert.equal(page.words(), '2 只在忙');
});

test('a service that cannot be reached is not shown as on or off, in either place', async () => {
    const page = load({ agent: { busy: 3 } });
    await page.open();
    assert.equal(page.words(), '3 只在忙');
    assert.equal(page.master.checked, true);

    page.agent.up = false;
    await page.run(POLL_MS);
    // 一次没答上来不算：马上再问一遍。数已经问不到，先不写了
    assert.equal(page.spark.state, 'on');
    assert.equal(page.words(), '');
    await page.run(RETRY_MS);
    assert.equal(page.spark.state, 'unread');
    assert.equal(page.words(), '');
    assert.equal(page.master.disabled, true);
    assert.equal(page.master.checked, false);

    page.agent.up = true;
    await page.run(POLL_MS);
    assert.equal(page.spark.state, 'on');
    assert.equal(page.words(), '3 只在忙');
    assert.equal(page.master.disabled, false);
    assert.equal(page.master.checked, true);
});

test('numbers that could not be read are left unsaid', async () => {
    const page = load({ agent: { busy: 3, countsUp: false } });
    await page.open();
    assert.equal(page.spark.state, 'on');
    assert.equal(page.words(), '');
});

// ── 三处是同一个状态 ──

test('switched in the console or in the small panel, the star follows; switched by the star, the small panel follows', async () => {
    const page = load();
    await page.open();
    assert.deepEqual([page.spark.state, page.master.checked], ['on', true]);

    await page.push({ enabled: false });   // 控制台里关的：后端推过来
    assert.deepEqual([page.spark.state, page.master.checked, page.words()], ['off', false, '']);

    page.master.checked = true;   // 小面板里开的
    page.master.fire('change');
    await settle();
    assert.deepEqual([page.spark.state, page.agent.enabled, page.words()], ['on', true, '空闲']);

    await page.press();   // 星关的
    assert.deepEqual([page.spark.state, page.master.checked, page.agent.enabled], ['off', false, false]);
    // 三次里后两次是从这一页发出去的，是同一条命令（控制台那颗星经插件服务转的也是它）
    assert.deepEqual(page.commands(), ['/api/agent/command set_agent_enabled true', '/api/agent/command set_agent_enabled false']);
});

test('what was asked last is what is so, also where the revision did not grow', async () => {
    const page = load({ agent: { revision: 40 } });
    await page.open();
    // 模型配好、拆掉不涨版本号
    page.agent.ready = false;
    await page.run(POLL_MS);
    assert.equal(page.spark.state, 'warn');
    // 喵能力服务重启：版本号从头数
    Object.assign(page.agent, { ready: true, enabled: false, revision: 2 });
    await page.run(POLL_MS);
    assert.equal(page.spark.state, 'off');
});

test('asking again and again repaints nothing of the small panel while nothing changed', async () => {
    const page = load();
    const repaints = [];
    page.window.checkAndToggleTaskHUD = () => repaints.push('render');   // 小面板每重画一次就会重新判断任务悬浮窗
    await page.open();
    repaints.length = 0;
    await page.run(POLL_MS);
    await page.run(POLL_MS);
    assert.deepEqual(repaints, []);
    page.agent.ready = false;
    await page.run(POLL_MS);
    assert.deepEqual(repaints, ['render']);
});

// 卡住这一轮轮询的答复：它说的是被扣下那一刻的事
async function askAndHold(page) {
    page.hold(STATE);
    await page.run(POLL_MS);
    page.letGo(STATE);
    return page.agent.held.pop();
}

test('an answer that was on its way while the switch changed does not bring the old state back', async () => {
    const page = load({ agent: { revision: 5 } });
    await page.open();
    const late = await askAndHold(page);   // 说的是开着
    await page.push({ enabled: false });
    assert.equal(page.spark.state, 'off');
    await late.deliver();
    assert.equal(page.spark.state, 'off');
});

test('nor does one from before the service started anew, though its revision is the higher one', async () => {
    const page = load({ agent: { revision: 40 } });
    await page.open();
    const late = await askAndHold(page);   // 重启以前问的：版本 40，开着
    Object.assign(page.agent, { enabled: false, revision: 2 });
    await page.window.nekoAgentPower.refresh();
    assert.equal(page.spark.state, 'off');
    await late.deliver();
    assert.equal(page.spark.state, 'off');
    // 新服务自己后来的事照常收
    await page.push({ enabled: true });
    assert.equal(page.spark.state, 'on');
});

test('an answer asked for early and taken for its revision lets no older one in after it', async () => {
    const page = load({ agent: { revision: 48 } });
    await page.open();
    page.hold(STATE);
    page.agent.revision = 51;   // 先问的，后端处理得晚：说的是后来的事
    const first = page.window.nekoAgentPower.refresh();
    Object.assign(page.agent, { revision: 49, enabled: false });   // 后问的，后端处理得早
    const second = page.window.nekoAgentPower.refresh();
    page.letGo(STATE);
    const [early, stale] = page.agent.held;
    await page.push({ revision: 49, enabled: true });   // 推送到了：版本 50
    await early.deliver();
    await stale.deliver();
    await Promise.all([first, second]);
    assert.equal(page.spark.state, 'on');
    assert.equal(page.window.agent_ui_v2_state.revision, 51);
    // 也没有被当成服务重启过
    assert.equal(page.window.agent_ui_v2_state.restartedAt, 0);
});

test('an answer that is not taken does not say the service is there again', async () => {
    const page = load({ agent: { revision: 40 } });
    await page.open();
    const late = await askAndHold(page);   // 重启以前问的
    Object.assign(page.agent, { revision: 2 });
    await page.window.nekoAgentPower.refresh();
    page.agent.up = false;   // 重启以后又连不上了：两遍都很快就失败
    const again = page.window.nekoAgentPower.refresh();
    await settle();
    await page.run(RETRY_MS);
    assert.equal(await again, false);
    assert.equal(page.spark.state, 'unread');
    await late.deliver();
    assert.deepEqual([page.spark.state, page.master.disabled], ['unread', true]);
    page.agent.up = true;
    await page.run(POLL_MS);
    assert.deepEqual([page.spark.state, page.master.disabled], ['on', false]);
});

test('of two answers of one revision the one asked for later holds, whichever comes first', async () => {
    for (const laterFirst of [false, true]) {
        const page = load({ agent: { revision: 5 } });
        await page.open();
        page.hold(STATE);
        const first = page.window.nekoAgentPower.refresh();
        page.agent.ready = false;   // 模型拆掉了：版本号不变
        const second = page.window.nekoAgentPower.refresh();
        page.letGo(STATE);
        const [earlier, later] = page.agent.held;
        await (laterFirst ? later : earlier).deliver();
        await (laterFirst ? earlier : later).deliver();
        await Promise.all([first, second]);
        assert.equal(page.spark.state, 'warn', laterFirst ? 'the later one came first' : 'the later one came last');
    }
});

test('a service that takes the question and never answers is not waited for for ever', async () => {
    const page = load({ agent: { busy: 1 } });
    await page.open();
    page.hold(STATE);
    await page.run(POLL_MS);
    assert.equal(page.spark.state, 'on');
    await page.run(ANSWER_MS);
    await page.run(RETRY_MS);
    assert.equal(page.spark.state, 'on', 'one more try before it is given up');
    await page.run(ANSWER_MS);
    assert.equal(page.spark.state, 'unread');
    assert.equal(page.master.disabled, true);
    assert.deepEqual(page.agent.held.map((each) => each.signal.aborted), [true, true], 'nor left hanging');

    page.letGo(STATE);
    await page.run(POLL_MS);
    assert.equal(page.spark.state, 'on', 'asked on, and there again');
});

// ── 按下去 ──

test('off: one press switches it on and the star lights up', async () => {
    const page = load({ agent: { enabled: false } });
    await page.open();
    await page.press();
    assert.equal(page.agent.enabled, true);
    assert.equal(page.card(), null);
    assert.equal(page.words(), '空闲');
    assert.deepEqual(page.flashes, ['on']);
});

for (const [name, agent] of [['idle', {}], ['not ready', { ready: false }]]) {
    test(`${name}: one press switches it off without asking`, async () => {
        const page = load({ agent });
        await page.open();
        await page.press();
        assert.equal(page.agent.enabled, false);
        assert.equal(page.card(), null);
    });
}

for (const [name, agent, now] of [
    ['busy', { busy: 3 }, '3 只在忙'],
    ['waiting', { waiting: 1, first: { name: '', preset: 'scout' } }, '侦察猫在等你一句话'],
    ['several waiting', { waiting: 3, first: { name: '小测', preset: 'scout' } }, '小测和另外 2 只在等你回话'],
    ['waiting, of a kind the user made', { waiting: 1, first: { name: '', preset: 'mine', label: '翻译猫' } }, '翻译猫在等你一句话'],
    ['waiting, of a kind nobody has a word for', { waiting: 2, first: { name: '', preset: 'x-1', label: '' } }, '2 件等你回话'],
    ['not ready with something under way', { ready: false, busy: 1 }, '1 只在忙']
]) {
    test(`${name}: the press asks first, and only the card switches it off`, async () => {
        const page = load({ agent });
        await page.open();
        await page.press();
        assert.equal(page.agent.enabled, true, 'not switched off by the press');
        assert.deepEqual(page.commands(), []);
        assert.ok(page.card());
        assert.equal(page.card().find('nk-powerask__now').textContent, now);
        assert.equal(page.card().getAttribute('data-neko-avatar-popup-action'), 'power-ask', 'the desktop shell finds it by this');

        page.card().find('nk-powerask__go').fire('click');
        await settle();
        assert.equal(page.agent.enabled, false);
        assert.equal(page.card(), null);
        assert.equal(page.spark.state, 'off');
    });
}

test('the card goes without switching anything off: Escape, a press outside, a second press of the star', async () => {
    const page = load({ agent: { busy: 1 } });
    await page.open();
    const outside = () => (page.document.listeners.get('pointerdown') || []).forEach((listener) => listener({ target: page.document.body }));
    for (const leave of [() => page.card().fire('keydown', { key: 'Escape' }), outside, () => page.spark.element.fire('click')]) {
        await page.press();
        assert.ok(page.card());
        leave();
        await settle();
        assert.equal(page.card(), null);
    }
    assert.equal(page.agent.enabled, true);
    assert.equal(page.document.activeElement, page.spark.element, 'the keyboard is back on the star');
});

test('the card goes with the panel, and once it was switched off elsewhere', async () => {
    const page = load({ agent: { busy: 1 } });
    await page.open();
    await page.press();
    await page.push({ enabled: false });
    assert.equal(page.card(), null);
    await page.push({ enabled: true });
    await page.press();
    assert.ok(page.card());
    await page.close();
    assert.equal(page.card(), null);
});

test('work that began since the panel last asked is asked about as well', async () => {
    const page = load();
    await page.open();
    assert.equal(page.words(), '空闲');
    page.agent.busy = 1;   // 面板上还写着空闲
    await page.press();
    assert.ok(page.card());
    assert.equal(page.agent.enabled, true);
});

test('where it cannot be told whether something is under way, it asks', async () => {
    const page = load({ agent: { countsUp: false } });
    await page.open();
    await page.press();
    assert.ok(page.card());
    assert.equal(page.card().find('nk-powerask__now').textContent, '');
    assert.equal(page.agent.enabled, true);
});

test('no answer about what is under way while the model is not set up either: it asks', async () => {
    // 模型配置中途掉了，之前派出去的可能还在办：关错了停的是正在办的事，多问一句只多按一下
    const page = load({ agent: { ready: false, countsUp: false } });
    await page.open();
    await page.press();
    assert.ok(page.card());
    assert.equal(page.agent.enabled, true);
});

for (const [name, first, later, asks] of [
    ['something has begun', {}, { busy: 1 }, true],
    ['that cannot be told any more', {}, { countsUp: false }, true],
    ['still nothing is', {}, {}, false],
    ['what was under way is done', { busy: 1 }, { busy: 0 }, false]
]) {
    for (const laterFirst of [true, false]) {
        test(`asked again while the press is asking, and ${name}: the later answer holds, coming ${laterFirst ? 'first' : 'last'}`, async () => {
            const page = load();
            await page.open();
            page.hold(COUNTS);
            Object.assign(page.agent, first);
            page.spark.element.fire('click');
            await settle();
            Object.assign(page.agent, later);
            await page.run(POLL_MS);   // 轮询又问了一次
            page.letGo(COUNTS);
            const [press, poll] = page.agent.held;
            await (laterFirst ? poll : press).deliver();
            assert.equal(page.card(), null);
            assert.equal(page.agent.enabled, true, 'nothing is settled before both are in');
            await (laterFirst ? press : poll).deliver();
            assert.equal(!!page.card(), asks);
            assert.equal(page.agent.enabled, asks);
            assert.equal(page.spark.busy, false);
        });
    }
}

for (const [name, away, back] of [
    ['the row is hidden', (page) => page.window.nekoPowerEntry.setHidden(true), (page) => page.window.nekoPowerEntry.setHidden(false)],
    ['the panel is closed', (page) => page.close(), (page) => page.open()],
    ['it is switched off elsewhere', (page) => page.push({ enabled: false }), (page) => page.push({ enabled: true })]
]) {
    for (const returned of [false, true]) {
        test(`a press that is still asking comes to nothing once ${name}${returned ? ', also when that is undone before the answer' : ''}`, async () => {
            for (const busy of [0, 1]) {
                const page = load();
                await page.open();
                page.hold(COUNTS);
                page.agent.busy = busy;
                page.spark.element.fire('click');
                await settle();
                const mine = page.agent.held.pop();
                page.letGo(COUNTS);
                await away(page);
                if (returned) {
                    await back(page);
                    assert.equal(page.spark.busy, false, 'can be pressed again at once');
                }
                await mine.deliver();
                assert.equal(page.card(), null);
                assert.deepEqual(page.commands(), []);
            }
        });
    }
}

test('an old press that is answered late does not end a new one that is still asking', async () => {
    const page = load();
    await page.open();
    page.hold(COUNTS);
    page.agent.busy = 1;
    page.spark.element.fire('click');
    await settle();
    const old = page.agent.held.pop();
    await page.close();
    page.agent.busy = 0;
    await page.open();
    page.spark.element.fire('click');
    await settle();
    await old.deliver();   // 说的是有事在办，是上一次按下的
    page.window.dispatchEvent({ type: 'localechange' });   // 随便什么事让这一行重画一遍
    assert.equal(page.spark.busy, true);
    assert.equal(page.card(), null);
    assert.deepEqual(page.commands(), []);
    for (const each of page.agent.held) await each.deliver();
    assert.equal(page.card(), null);
    assert.deepEqual(page.commands(), ['/api/agent/command set_agent_enabled false'], 'sent once, for the new press');
});

test('a switch that is never answered: both switches stay busy, then show what is so and can be pressed again', async () => {
    const page = load();
    await page.open();
    page.hold(COMMAND);
    await page.press();
    const both = () => [page.spark.busy, page.master.disabled];
    assert.deepEqual(both(), [true, true]);
    await page.run(8000);   // 子开关用的那道兜底不管它
    assert.deepEqual(both(), [true, true]);
    await page.press();
    assert.equal(page.commands().length, 1, 'not sent twice');

    page.hold(STATE);
    await page.run(SWITCH_MS);
    assert.equal(page.agent.held[0].signal.aborted, true);
    assert.deepEqual(both(), [true, true], 'not let go of before it is known where it stands');
    page.letGo(STATE);
    await page.agent.held.pop().deliver();
    assert.deepEqual(both(), [false, false]);
    // 命令其实已经生效了，只是答复丢了
    assert.deepEqual([page.spark.state, page.master.checked], ['off', false]);
    assert.deepEqual(page.toasts, [], 'it did take: nothing went wrong');
    page.letGo(COMMAND);
    await page.press();
    assert.equal(page.agent.enabled, true);
});

test('no answer to the switch nor to where it stands: it is not said that it did not take', async () => {
    const page = load();
    await page.open();
    page.hold(COMMAND);
    page.hold(STATE);
    await page.press();
    await page.run(SWITCH_MS);
    await page.run(ANSWER_MS);
    await page.run(RETRY_MS);
    await page.run(ANSWER_MS);
    assert.equal(page.spark.state, 'unread');
    assert.equal(page.toasts.length, 1);
    assert.match(page.toasts[0], /看不到开没开/);
});

test('switched off, and where it stands cannot be read after: it is not shown as on again', async () => {
    const page = load();
    await page.open();
    page.hold(STATE);
    await page.press();
    assert.equal(page.agent.enabled, false);
    await page.run(ANSWER_MS);
    await page.run(RETRY_MS);
    assert.equal(page.spark.state, 'off', 'as asked, until it is given up');
    await page.run(ANSWER_MS);
    assert.deepEqual([page.spark.state, page.master.checked, page.master.disabled], ['unread', false, true]);
    assert.equal(page.commands().length, 1, 'not sent again');
    assert.deepEqual(page.toasts, [], 'it did take');

    page.letGo(STATE);
    await page.run(POLL_MS);
    assert.equal(page.spark.state, 'off');
});

test('given up while the token is still being asked for: that is let go of too, and nothing is sent later', async () => {
    const page = load({ security: false });
    await page.open();
    page.hold('/api/config/page_config');
    await page.press();
    const token = page.agent.held.pop();
    assert.equal(token.url, '/api/config/page_config');
    await page.run(SWITCH_MS);
    assert.equal(token.signal.aborted, true);
    await token.deliver();
    assert.deepEqual(page.commands(), []);
    assert.equal(page.agent.enabled, true);
});

test('a switch under the master one that is answered late does not let go of the master switch', async () => {
    const page = load();
    await page.open();
    page.hold(COMMAND);
    page.browser.checked = true;
    page.browser.fire('change');
    await settle();
    const flag = page.agent.held.pop();
    const both = () => [page.spark.busy, page.master.disabled];
    assert.deepEqual(both(), [true, true]);
    await page.run(8000);   // 它拖过了兜底的时间
    assert.deepEqual(both(), [false, false]);
    await page.press();
    const master = page.agent.held.pop();
    await flag.deliver();
    assert.deepEqual(both(), [true, true]);
    assert.deepEqual([page.spark.state, page.master.checked], ['off', false]);
    await master.deliver();
    assert.deepEqual(both(), [false, false]);
    assert.equal(page.spark.state, 'off');
});

test('a switch under the master one lets go when it is done', async () => {
    const page = load();
    await page.open();
    page.browser.checked = true;
    page.browser.fire('change');
    await settle();
    assert.deepEqual([page.spark.busy, page.master.disabled], [false, false]);
});

test('a switch under the master one that did not take lets go at once, though nothing changed since', async () => {
    const page = load({ agent: { refuse: true } });
    await page.open();
    page.browser.checked = true;
    page.browser.fire('change');
    await settle();
    assert.deepEqual([page.spark.busy, page.master.disabled, page.browser.checked], [false, false, false]);
    assert.equal(page.toasts.length, 1);
});

test('what went wrong with the last character is not told once another one is there', async () => {
    const page = load({ agent: { enabled: false, refuse: true } });
    await page.open();
    page.hold(STATE);
    page.master.checked = true;
    page.master.fire('change');
    await settle();
    page.letGo(STATE);
    const asking = page.agent.held.pop();   // 没换成，正在问停在哪
    page.window.lanlan_config.lanlan_name = 'Other';
    await page.window.resetAgentUiForCharacterSwitch();
    await asking.deliver();
    assert.deepEqual(page.toasts, []);
});

test('a switch that did not take says so and shows where it stands', async () => {
    const page = load({ agent: { enabled: false, refuse: true } });
    await page.open();
    await page.press();
    assert.equal(page.spark.state, 'off');
    assert.equal(page.master.checked, false);
    assert.equal(page.toasts.length, 1);
    assert.match(page.toasts[0], /没有换成/);
});

test('the name leads to the console and switches nothing', async () => {
    const page = load();
    await page.open();
    page.row.find('nk-quick__power-go').fire('click');
    await settle();
    assert.deepEqual(page.opened, ['console']);
    assert.deepEqual(page.commands(), []);
});

// ── 隐藏喵能力入口 ──

test('hiding the entry takes the row away and leaves the switch as it was', async () => {
    const page = load({ agent: { busy: 2 } });
    await page.open();
    assert.equal(page.row.hidden, false);

    assert.equal(page.window.nekoPowerEntry.setHidden(true), true);
    await settle();
    assert.equal(page.row.hidden, true);
    assert.equal(page.storage.get('neko.powerEntry.hidden'), 'true');
    assert.equal(page.agent.enabled, true);
    assert.deepEqual(page.commands(), []);
    const asked = page.agent.calls.length;
    await page.run(POLL_MS);
    assert.equal(page.agent.calls.length, asked, 'nothing is asked for a row nobody sees');

    page.window.nekoPowerEntry.setHidden(false);
    await settle();
    assert.equal(page.row.hidden, false);
    assert.equal(page.words(), '2 只在忙');
    assert.equal(page.events.filter((type) => type === 'neko-power-entry-visibility-changed').length, 2);
});

test('the preference is kept, and one set in another window is followed', async () => {
    const page = load({ stored: 'true' });
    assert.equal(page.window.nekoPowerEntry.isHidden(), true);
    assert.equal(page.row.hidden, true);
    page.storageEvent('false');
    assert.equal(page.row.hidden, false);
    page.storageEvent('true');
    assert.equal(page.row.hidden, true);
    assert.equal(load().window.nekoPowerEntry.isHidden(), false, 'shown by default');
});
