// Layout logic of the yarn-ball message bubble (frontend/app-shell/src/chat-host/minimized-message-view.ts),
// run against a small fake DOM. The real-page checks are in tests/frontend/test_minimized_message_bubble.py;
// these run on every pull request.
//
// - fitWidth() shrinks her card to its widest wrapped line, also while something scales it;
// - setPlacement() puts each card over the ball and tells the stylesheet where the ball is;
// - preferredHeight() counts the cards, the joint between them and the room for the yarn, and caps the
//   height at the shared maximum, not at the desktop window's 100%;
// - in the desktop window (fixed width), the bubble is shifted so it sits over the ball.
// The fake DOM has no SVG, so nothing is drawn here; the yarn has its own test
// (frontend/app-shell/src/chat-host/minimized-yarn-thread.test.ts).
const test = require('node:test');
const assert = require('node:assert/strict');
const { runMigratedPartInContext } = require('../../static/app-part-test-utils.cjs');
const vm = require('node:vm');

class FakeElement {
    constructor(className = '') {
        this.className = className;
        this.children = [];
        this.hidden = false;
        this.dataset = {};
        this.attributes = new Map();
        this.listeners = new Map();
        this.offsetWidth = 0;
        this.offsetHeight = 0;
        this.scrollTop = 0;
        this.scrollHeight = 0;
        this.clientHeight = 0;
        this.textContent = '';
        this.computed = {};
        this.scale = 1;
        const props = new Map();
        this.style = {
            props,
            setProperty: (name, value) => props.set(name, String(value)),
            removeProperty: (name) => props.delete(name),
            getPropertyValue: (name) => props.get(name) || '',
        };
    }

    set innerHTML(html) {
        this.children = [];
        for (const [, className] of String(html).matchAll(/class="([^"]+)"/g)) {
            if (className === 'message-block-text') {
                this.children[this.children.length - 1].children.push(new FakeElement(className));
            } else {
                this.children.push(new FakeElement(className));
            }
        }
    }

    get firstElementChild() { return this.children[0] || null; }
    querySelector(selector) {
        const name = selector.replace(/^\./, '');
        for (const child of this.children) {
            if (child.className.split(/\s+/).includes(name)) return child;
            const nested = child.querySelector(selector);
            if (nested) return nested;
        }
        return null;
    }

    appendChild(child) { this.children.push(child); return child; }
    addEventListener(type, listener) { this.listeners.set(type, listener); }
    setAttribute(name, value) { this.attributes.set(name, String(value)); }
    removeAttribute(name) { this.attributes.delete(name); }
    hasAttribute(name) { return this.attributes.has(name); }
    toggleAttribute(name, force) {
        const on = force === undefined ? !this.attributes.has(name) : !!force;
        if (on) this.attributes.set(name, ''); else this.attributes.delete(name);
        return on;
    }
    contains() { return false; }
    matches() { return false; }
    getBoundingClientRect() { return { width: this.offsetWidth * this.scale, height: this.offsetHeight * this.scale }; }
}

function load({ desktop = null } = {}) {
    let lineRects = [];
    const body = new FakeElement('neko-minimized-message-window');
    const document = {
        body,
        documentElement: new FakeElement(),
        createElement: () => new FakeElement(),
        createRange: () => ({ selectNodeContents() {}, getClientRects: () => lineRects }),
        hasFocus: () => true,
    };
    const window = {
        document,
        matchMedia: () => ({ matches: true }),
        addEventListener() {},
        nekoMinimizedMessagePreview: desktop,
    };
    const context = {
        window,
        document,
        getComputedStyle: (element) => ({
            paddingTop: '12px', paddingBottom: '12px', paddingLeft: '0px', paddingRight: '0px',
            borderTopWidth: '1.5px', borderBottomWidth: '1.5px',
            marginTop: '-3px', marginBottom: '-3px', rowGap: '8px',
            maxHeight: '280px',
            opacity: '1', transform: 'none',
            ...element.computed,
            getPropertyValue: (name) => (element.computed.vars || {})[name] || '',
        }),
        ResizeObserver: class { observe() {} },
        requestAnimationFrame: (callback) => callback(),
        Number,
        Math,
        Set,
    };
    vm.createContext(context);
    runMigratedPartInContext('frontend/app-shell/src/chat-host/minimized-message-view.ts', context).initMinimizedMessageView();
    return { window, body, setLines: (rects) => { lineRects = rects; } };
}

function makeView(env) {
    const view = env.window.createNekoMinimizedMessageView({ onGesture() {}, onAction: null });
    const frame = view.frame;
    const close = frame.querySelector('.neko-minimized-message-close');
    const copy = frame.querySelector('.neko-minimized-message-copy');
    const text = copy.firstElementChild;
    const copyCard = frame.querySelector('.neko-minimized-card-copy');
    const tasksCard = frame.querySelector('.neko-minimized-card-tasks');
    frame.offsetWidth = 255;
    text.offsetWidth = 215;
    return { view, frame, close, copy, text, copyCard, tasksCard };
}

const line = (left, top, width, scale = 1) => ({ left: left * scale, top: top * scale, right: (left + width) * scale, width: width * scale });

test('fitWidth shrinks her card to its widest wrapped line', () => {
    const env = load();
    const { view, frame } = makeView(env);
    view.update({ key: 'a', text: '终于舍得出现了，我还以为你要在那堆代码里扎根了呢。' });
    env.setLines([line(10, 0, 195), line(10, 24, 180)]);
    view.fitWidth();
    assert.equal(frame.style.getPropertyValue('--message-fit-inline-size'), '195px');
});

test('fitWidth does not round the widest line down, which would wrap it once more', () => {
    const env = load();
    const { view, frame, text } = makeView(env);
    view.update({ key: 'a', text: '三家店的布丁我都比过了。\n我最想去河边那家，你呢？' });
    text.offsetWidth = 220;
    text.computed.width = '220.38px';
    text.getBoundingClientRect = () => ({ width: 220.38 });
    env.setLines([line(10, 0, 220.38), line(10, 26, 220.35)]);
    view.fitWidth();
    assert.equal(frame.style.getPropertyValue('--message-fit-inline-size'), '221px');
});

test('fitWidth measures through a scaled card', () => {
    const env = load();
    const { view, frame, text } = makeView(env);
    view.update({ key: 'a', text: 'two lines' });
    text.scale = 0.2;
    env.setLines([line(10, 0, 195, 0.2), line(10, 24, 180, 0.2)]);
    view.fitWidth();
    assert.equal(frame.style.getPropertyValue('--message-fit-inline-size'), '195px');
});

test('fitWidth leaves a one-line reply at its natural width, and fits her words beside task rows too', () => {
    const env = load();
    const { view, frame } = makeView(env);
    view.update({ key: 'a', text: '在呢。' });
    frame.style.setProperty('--message-fit-inline-size', '195px');
    env.setLines([line(10, 0, 45)]);
    view.fitWidth();
    assert.equal(frame.style.getPropertyValue('--message-fit-inline-size'), '');

    view.update({ key: 'b', text: 'two lines', tasks_preview: [{ id: 't1', status: 'running', title: 'x' }] });
    env.setLines([line(10, 0, 195), line(10, 24, 180)]);
    view.fitWidth();
    assert.equal(frame.style.getPropertyValue('--message-fit-inline-size'), '195px');
});

test('setPlacement puts each card over the ball as far as the frame allows', () => {
    const env = load();
    const { view, frame, close, copyCard, tasksCard } = makeView(env);
    view.update({ key: 'a', text: 'words', tasks_preview: [{ id: 't1', status: 'running', title: 'x' }] });
    frame.offsetWidth = 352;
    tasksCard.offsetWidth = 352;
    copyCard.offsetWidth = 200;
    view.setPlacement('above', 176);
    assert.equal(frame.dataset.previewSide, 'above');
    assert.equal(frame.style.getPropertyValue('--message-tail-offset'), '176px');
    assert.equal(tasksCard.style.left, '0px');
    assert.equal(copyCard.style.left, '76px');
    view.setPlacement('above', 20);
    assert.equal(copyCard.style.left, '0px');
    view.setPlacement('above', 340);
    assert.equal(copyCard.style.left, '152px');
    // The close button hangs on the card at the top: hers above the ball, the helpers' below it.
    assert.ok(copyCard.children.includes(close));
    view.setPlacement('below', 176);
    assert.ok(tasksCard.children.includes(close));
});

test('preferredHeight counts cards, joint and yarn, and caps at the shared maximum', () => {
    const env = load();
    const { view, frame, text, tasksCard } = makeView(env);
    const tasks = frame.querySelector('.neko-minimized-tasks');
    view.update({ key: 'a', text: 'long' });
    frame.computed = { maxHeight: '100%', vars: { '--message-max-block-size': '280px' } };
    text.offsetHeight = 400;
    assert.equal(view.preferredHeight(), 280);
    text.offsetHeight = 48;
    assert.equal(view.preferredHeight(), 75);
    frame.computed.vars['--message-yarn-room'] = '22px';
    assert.equal(view.preferredHeight(), 97);
    view.update({ key: 'a', text: 'long', tasks_preview: [{ id: 't1', status: 'running', title: 'x' }] });
    tasks.offsetHeight = 48;
    assert.equal(tasksCard.hidden, false);
    assert.equal(view.preferredHeight(), 22 + 75 + 13 + 75);
});

test('a long message marks which end still has words', () => {
    const env = load();
    const { view, frame, copy } = makeView(env);
    view.update({ key: 'a', text: 'long' });
    copy.clientHeight = 208;
    copy.scrollHeight = 624;
    view.syncCopyOverflow();
    assert.deepEqual(['data-copy-overflow', 'data-copy-at-start', 'data-copy-at-end'].map((name) => frame.hasAttribute(name)), [true, true, false]);
    copy.scrollTop = 416;
    copy.listeners.get('scroll')();
    assert.deepEqual(['data-copy-at-start', 'data-copy-at-end'].map((name) => frame.hasAttribute(name)), [false, true]);
    copy.scrollHeight = 208;
    copy.scrollTop = 0;
    view.syncCopyOverflow();
    assert.deepEqual(['data-copy-overflow', 'data-copy-at-start', 'data-copy-at-end'].map((name) => frame.hasAttribute(name)), [false, true, true]);
});

test('desktop window: the bubble shifts so it sits over the ball', () => {
    const gestures = [];
    let listener;
    const env = load({
        desktop: {
            onMessage(callback) { listener = callback; },
            gesture(name, payload) { gestures.push([name, payload]); },
        },
    });
    const frame = env.body.children[0];
    frame.offsetWidth = 255;
    env.body.clientWidth = 356;
    env.body.computed = { paddingLeft: '14px', paddingRight: '14px' };
    frame.querySelector('.neko-minimized-message-copy').firstElementChild.offsetHeight = 48;
    const send = (tailOffset) => listener({ key: 'a', text: 'two lines', previewSide: 'above', tailOffset, shadowInset: 14, previewOpen: false });

    send(164);
    assert.equal(frame.style.marginInlineStart, '36.5px');
    assert.equal(frame.style.getPropertyValue('--message-tail-offset'), '127.5px');

    send(14);
    assert.equal(frame.style.marginInlineStart, '0px');
    assert.equal(frame.style.getPropertyValue('--message-tail-offset'), '14px');

    send(314);
    assert.equal(frame.style.marginInlineStart, '73px');
    assert.equal(frame.style.getPropertyValue('--message-tail-offset'), '241px');
    assert.deepEqual(gestures.filter(([name]) => name === 'layout').map(([, payload]) => payload.height), [75]);
});
