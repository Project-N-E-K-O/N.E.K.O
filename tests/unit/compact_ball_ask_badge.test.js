'use strict';

// 聊天窗缩成小球时，喵能力有问话在等回话就给小球挂角标（static/app/app-react-chat-window/
// minimize-and-idle-dock.js）。React 根组件经 onNekoPowerAskWaitingChange 上报，宿主据此：
// 给外壳标 data-nekopower-ask-waiting、在小球（拖拽手柄）里放角标、小球态下悬停说明一句，
// 并派发 react-chat-window:nekopower-ask-waiting-change 给桌面壳另开窗口画的小球用。
// 在 vm 里跑真实源码，DOM 用最小的假元素。

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');
const { readMigratedPartSource, chatHostContext, runMigratedPartInContext } = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));
const GEOMETRY_SOURCE = readMigratedPartSource('static/app/app-react-chat-window/geometry-and-messages.js', { repoRoot: ROOT });
const CSS_SOURCE = fs.readFileSync(path.join(ROOT, 'static/css/index.css'), 'utf8');

class FakeElement {
    constructor(tagName) {
        this.tagName = String(tagName).toUpperCase();
        this.className = '';
        this.children = [];
        this.attributes = new Map();
        const classes = new Set();
        this.classList = {
            toggle(name, force) { if (force) classes.add(name); else classes.delete(name); },
            contains: (name) => classes.has(name),
        };
    }
    appendChild(child) {
        this.children.push(child);
        child.parentNode = this;
        return child;
    }
    get firstElementChild() { return this.children[0] || null; }
    // 产品代码只用 innerHTML = '' 清空
    set innerHTML(value) { if (value === '') this.children = []; }
    get innerHTML() { return ''; }
    setAttribute(name, value) { this.attributes.set(name, String(value)); }
    getAttribute(name) { return this.attributes.has(name) ? this.attributes.get(name) : null; }
    removeAttribute(name) { this.attributes.delete(name); }
    hasAttribute(name) { return this.attributes.has(name); }
    all() {
        return this.children.flatMap((child) => [child].concat(child.all ? child.all() : []));
    }
    querySelector(selector) {
        assert.ok(selector.startsWith('.'), `only class selectors are faked, got ${selector}`);
        const name = selector.slice(1);
        return this.all().find((child) => String(child.className).split(/\s+/).includes(name)) || null;
    }
}

function createHarness({ minimized = true, surfaceMode = 'minimized', withHeader = true, withIcons = true } = {}) {
    const shell = new FakeElement('div');
    const header = new FakeElement('div');
    if (withHeader) shell.appendChild(header);
    const emitted = [];
    const windowListeners = new Map();
    let waitingLabel = 'A question waits';
    const parts = {
        CHAT_MINIMIZED_BALL_ICON_SRC: '/normal.png',
        CHAT_MINIMIZED_BALL_ICON_SRCSET: '',
        CHAT_MINIMIZED_BALL_PLAYGROUND_ICON_SRC: '/playground.png',
        CHAT_MINIMIZED_BALL_LEGACY_FULL_ICON_SRC: '/legacy.png',
        minimized,
        EVENT_PREFIX: 'react-chat-window:',
        lastRestorableChatSurfaceMode: 'compact',
        idleCatPlaygroundYarnSkinActive: false,
        getShell: () => shell,
        getHeader: () => (withHeader ? header : null),
        getMinimizeButton: () => null,
        getMinimizeIcon: () => null,
        getCurrentChatSurfaceMode: () => surfaceMode,
        getCurrentCompactChatState: () => 'input',
        coerceChatSurfaceModeForHost: (mode) => mode,
        scheduleCompactMinimizeBallTracking() {},
        getI18nText: (key, fallback) => (key === 'chat.nekoPowerAskWaitingBadge' ? waitingLabel : fallback),
    };
    parts.dispatchHostEvent = (name, detail) => emitted.push({ type: parts.EVENT_PREFIX + name, detail });
    const window = {
        reactChatWindowHost: {},
        addEventListener(type, listener) {
            if (!windowListeners.has(type)) windowListeners.set(type, []);
            windowListeners.get(type).push(listener);
        },
        dispatchEvent() { return true; },
        setTimeout() { return 1; },
        clearTimeout() {},
    };
    // 图标登记表（static/avatar/avatar-ui-icons.js）的最小替身：只记名字和额外的 class
    const fakeIcons = {
        create(name, options) {
            const svg = new FakeElement('svg');
            svg.setAttribute('data-nk-icon', name);
            svg.setAttribute('class', 'nk-icon' + (options && options.className ? ' ' + options.className : ''));
            return svg;
        },
    };
    if (withIcons) window.NekoIcons = fakeIcons;
    const document = {
        createElement: (tagName) => new FakeElement(tagName),
        addEventListener() {},
        querySelector() { return null; },
        querySelectorAll() { return []; },
    };
    const hostContext = {
        window, document, console, Promise, Date, Number, Math, Object, Array, String, Boolean, JSON,
        CustomEvent: class CustomEvent { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } },
    };
    chatHostContext(hostContext, parts);
    runMigratedPartInContext('static/app/app-react-chat-window/minimize-and-idle-dock.js', hostContext, { repoRoot: ROOT }).initMinimizeAndIdleDock();
    return {
        parts,
        shell,
        header,
        emitted,
        badges: () => shell.all().filter((child) => child.className === 'react-chat-minimized-ask-badge'),
        // 登记表后加载：chat.html 里它排在聊天壳的脚本后面
        loadIcons() { window.NekoIcons = fakeIcons; },
        setSurface(nextMinimized, nextMode) { parts.minimized = nextMinimized; surfaceMode = nextMode; },
        // 界面语言换了：i18n 先换好文案，再在 window 上派发 localechange。
        changeLocale(nextLabel) {
            waitingLabel = nextLabel;
            for (const listener of windowListeners.get('localechange') || []) listener({ type: 'localechange' });
        },
    };
}

test('a question waiting marks the ball, and the mark goes once it is answered or over', () => {
    const h = createHarness();
    assert.equal(h.parts.nekoPowerAskWaiting, false);
    // A host callback of the React chat: zod checks that it returns nothing.
    assert.equal(h.parts.handleNekoPowerAskWaitingChange(true), undefined);
    assert.equal(h.shell.getAttribute('data-nekopower-ask-waiting'), 'true');
    const badges = h.badges();
    assert.equal(badges.length, 1);
    // In the ball (the drag handle, where the clicks and drags land), not apart from it.
    assert.equal(badges[0].parentNode, h.header);
    assert.equal(badges[0].tagName, 'SPAN');
    assert.equal(badges[0].getAttribute('aria-hidden'), 'true');
    // The task HUD's head mark for "waits for you": a lit circle with a question mark.
    assert.equal(badges[0].getAttribute('data-kind'), 'ask');
    // 问号走图标登记表不带圈的 question（圈是记号自己的），线加粗
    const askIcon = badges[0].children.at(-1);
    assert.equal(askIcon.getAttribute('data-nk-icon'), 'question');
    assert.match(String(askIcon.getAttribute('class')), /\bnk-icon--bold\b/);
    // What waits is listed at the top of the preview bubble; a hover text would sit on top of it.
    assert.equal(h.header.hasAttribute('data-neko-tooltip'), false);

    h.parts.handleNekoPowerAskWaitingChange(false);
    assert.equal(h.shell.hasAttribute('data-nekopower-ask-waiting'), false);
    assert.equal(badges[0].getAttribute('data-kind'), '');
    assert.equal(h.header.hasAttribute('data-neko-tooltip'), false);
    // Waiting again: the same badge, not another beside it.
    h.parts.handleNekoPowerAskWaitingChange(true);
    assert.equal(h.badges().length, 1);
});

test('a mark drawn before the icon registry loaded is filled in on the next refresh', () => {
    const h = createHarness({ withIcons: false });
    h.parts.handleNekoPowerAskWaitingChange(true);
    const badge = h.badges()[0];
    assert.equal(badge.getAttribute('data-kind'), 'ask');
    assert.equal(badge.children.length, 0);
    // 登记表到了以后，同一种状态的下一次刷新要把字形补上，不能因为 data-kind 没变就跳过
    h.loadIcons();
    h.changeLocale('A question waits');
    assert.equal(badge.children.length, 1);
    assert.equal(badge.children[0].getAttribute('data-nk-icon'), 'question');
    // 已经画上的不重复画
    h.changeLocale('A question waits');
    assert.equal(badge.children.length, 1);
});

test('only what is true is taken as waiting', () => {
    const h = createHarness();
    for (const value of [undefined, null, 1, 'true', {}]) {
        h.parts.handleNekoPowerAskWaitingChange(value);
        assert.equal(h.parts.nekoPowerAskWaiting, false, String(value));
        assert.equal(h.shell.hasAttribute('data-nekopower-ask-waiting'), false, String(value));
    }
});

test('says so to the desktop shell once for each change, with the words its own ball can show', () => {
    const h = createHarness();
    h.parts.handleNekoPowerAskWaitingChange(true);
    h.parts.handleNekoPowerAskWaitingChange(true);
    h.parts.handleNekoPowerAskWaitingChange(false);
    h.parts.handleNekoPowerAskWaitingChange(false);
    assert.deepEqual(JSON.parse(JSON.stringify(h.emitted)), [
        {
            type: 'react-chat-window:nekopower-ask-waiting-change',
            detail: {
                waiting: true,
                label: 'A question waits',
                mode: 'waiting',
                badge_text: '1',
                counts: { waiting: 1, failed_unread: 0, running: 0, recent_done: 0 },
                tasks_preview: [],
            },
        },
        {
            type: 'react-chat-window:nekopower-ask-waiting-change',
            detail: {
                waiting: false,
                label: '',
                mode: 'none',
                badge_text: '',
                counts: { waiting: 0, failed_unread: 0, running: 0, recent_done: 0 },
                tasks_preview: [],
            },
        },
    ]);
});

test('the ball never says what waits in a hover text, as a ball or as a bar', () => {
    const h = createHarness({ minimized: false, surfaceMode: 'compact' });
    h.parts.handleNekoPowerAskWaitingChange(true);
    assert.equal(h.header.hasAttribute('data-neko-tooltip'), false);
    assert.equal(h.shell.getAttribute('data-nekopower-ask-waiting'), 'true');

    h.setSurface(true, 'minimized');
    h.parts.syncChatSurfaceModeUI();
    assert.equal(h.header.hasAttribute('data-neko-tooltip'), false);

    h.setSurface(false, 'compact');
    h.parts.syncChatSurfaceModeUI();
    assert.equal(h.header.hasAttribute('data-neko-tooltip'), false);
});

test('says it again in the new language when the language is changed while a question waits', () => {
    const h = createHarness();
    h.parts.handleNekoPowerAskWaitingChange(true);
    h.changeLocale('喵能力在等你回话');
    assert.equal(h.header.hasAttribute('data-neko-tooltip'), false);
    assert.deepEqual(JSON.parse(JSON.stringify(h.emitted.at(-1))), {
        type: 'react-chat-window:nekopower-ask-waiting-change',
        detail: {
            waiting: true,
            label: '喵能力在等你回话',
            mode: 'waiting',
            badge_text: '1',
            counts: { waiting: 1, failed_unread: 0, running: 0, recent_done: 0 },
            tasks_preview: [],
        },
    });
    // Nothing waits: a change of language says nothing, and puts no hover text back.
    h.parts.handleNekoPowerAskWaitingChange(false);
    const told = h.emitted.length;
    h.changeLocale('NekoPower is waiting');
    assert.equal(h.emitted.length, told);
    assert.equal(h.header.hasAttribute('data-neko-tooltip'), false);
});

test('leaves a hover text it did not put there alone', () => {
    const h = createHarness({ minimized: false, surfaceMode: 'compact' });
    h.header.setAttribute('data-neko-tooltip', 'someone else');
    h.parts.handleNekoPowerAskWaitingChange(true);
    h.parts.handleNekoPowerAskWaitingChange(false);
    assert.equal(h.header.getAttribute('data-neko-tooltip'), 'someone else');
});

test('leaves a hover text someone else put on the ball alone while a question waits', () => {
    const h = createHarness();
    h.header.setAttribute('data-neko-tooltip', 'someone else');
    h.parts.handleNekoPowerAskWaitingChange(true);
    assert.equal(h.header.getAttribute('data-neko-tooltip'), 'someone else');
    h.changeLocale('喵能力在等你回话');
    h.parts.handleNekoPowerAskWaitingChange(false);
    assert.equal(h.header.getAttribute('data-neko-tooltip'), 'someone else');
});

test('the host hands the React chat the callback that tells it', () => {
    assert.match(
        GEOMETRY_SOURCE,
        /onNekoPowerAskWaitingChange:\s*I\.handleNekoPowerAskWaitingChange,/
    );
});

function cssRule(selector) {
    let at = CSS_SOURCE.indexOf(selector + ' {');
    if (at < 0) at = CSS_SOURCE.indexOf(selector + ',');
    assert.ok(at >= 0, `missing CSS rule: ${selector}`);
    const open = CSS_SOURCE.indexOf('{', at);
    return CSS_SOURCE.slice(open, CSS_SOURCE.indexOf('}', open));
}

test('the mark is drawn only on the ball of a chat that has something to say, and takes no pointer', () => {
    const hidden = cssRule('body.subtitle-web-host #react-chat-window-shell .react-chat-minimized-ask-badge');
    assert.match(hidden, /display:\s*none;/);
    const shown = cssRule(
        'body.subtitle-web-host #react-chat-window-shell.is-minimized[data-neko-ball-badge-mode] .react-chat-minimized-ask-badge[data-kind]:not([data-kind=""])'
    );
    assert.match(shown, /display:\s*grid;/);
    assert.match(shown, /position:\s*absolute;/);
    assert.match(shown, /width:\s*16px;/);
    assert.match(shown, /height:\s*16px;/);
    // Clicks and drags fall through to the ball under it.
    assert.match(shown, /pointer-events:\s*none;/);
});


test('the web bubble says what the lone question mark means, since the mark itself has no hover text', () => {
    const h = createHarness();
    h.parts.handleNekoPowerAskWaitingChange(true);
    // 只有「喵能力在等你回话」、没有具体任务：气泡第一行补一条「等你回话」（带回复），说明这个问号
    assert.deepEqual(JSON.parse(JSON.stringify(h.parts.getBallTasksPreview())), [
        { id: 'nekopower-ask', status: 'waiting_user', familiar_title: '', title: 'A question waits', line: '' },
    ]);
    // 发给桌面壳的状态不变（壳的小球自己显示 label）
    assert.deepEqual(JSON.parse(JSON.stringify(h.emitted.at(-1).detail.tasks_preview)), []);
    // 桌面端的聊天窗不补（气泡归壳画）
    h.parts.isElectronChatWindow = () => true;
    assert.deepEqual(JSON.parse(JSON.stringify(h.parts.getBallTasksPreview())), []);
    h.parts.isElectronChatWindow = () => false;
    // 没在等了：什么都不补
    h.parts.handleNekoPowerAskWaitingChange(false);
    assert.deepEqual(JSON.parse(JSON.stringify(h.parts.getBallTasksPreview())), []);
});

test('an open web bubble drops the waiting line as soon as the question is answered', () => {
    const h = createHarness();
    let synced = 0;
    h.parts.syncMinimizedChatMessage = () => { synced += 1; };
    h.parts.handleNekoPowerAskWaitingChange(true);
    // 补出来的那条「等你回话」出现：让预览刷新
    assert.equal(synced, 1);
    h.parts.handleNekoPowerAskWaitingChange(true);
    assert.equal(synced, 1);
    // 答完了：那条要从已经打开的气泡里拿掉，同样要刷新
    h.parts.handleNekoPowerAskWaitingChange(false);
    assert.equal(synced, 2);
    assert.deepEqual(JSON.parse(JSON.stringify(h.parts.getBallTasksPreview())), []);
});
