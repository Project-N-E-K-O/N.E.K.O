// Layout logic of the yarn-ball message bubble (static/app/app-react-chat-window/minimized-message-view.js),
// run against a small fake DOM. The real-page checks are in tests/frontend/test_minimized_message_bubble.py;
// these run on every pull request.
//
// - fitWidth() shrinks the bubble to its widest wrapped line, also while the open animation scales it;
// - setPlacement() tells the stylesheet how far the tail is from both edges (the near corner sharpens);
// - preferredHeight() caps the height at the shared 280px, not at the desktop window's 100%;
// - in the desktop window (fixed width), the bubble is shifted so the tail lands on the ball.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(
    path.join(__dirname, '..', '..', 'static', 'app', 'app-react-chat-window', 'minimized-message-view.js'),
    'utf8',
);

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
    vm.runInContext(SOURCE, context);
    return { window, body, setLines: (rects) => { lineRects = rects; } };
}

function makeView(env) {
    const view = env.window.createNekoMinimizedMessageView({ onGesture() {}, onAction: null });
    const frame = view.frame;
    const close = frame.querySelector('.neko-minimized-message-close');
    const copy = frame.querySelector('.neko-minimized-message-copy');
    const text = copy.firstElementChild;
    frame.offsetWidth = 255;
    close.offsetHeight = 30;
    return { view, frame, close, copy, text };
}

const line = (left, top, width, scale = 1) => ({ left: left * scale, top: top * scale, right: (left + width) * scale, width: width * scale });

test('fitWidth shrinks the bubble to its widest wrapped line', () => {
    const env = load();
    const { view, frame } = makeView(env);
    view.update({ key: 'a', text: '终于舍得出现了，我还以为你要在那堆代码里扎根了呢。' });
    env.setLines([line(10, 0, 195), line(10, 24, 180)]);
    view.fitWidth();
    assert.equal(frame.style.getPropertyValue('--message-fit-inline-size'), '195px');
});

test('fitWidth measures through the open animation scale', () => {
    const env = load();
    const { view, frame } = makeView(env);
    view.update({ key: 'a', text: 'two lines' });
    frame.scale = 0.2;
    env.setLines([line(10, 0, 195, 0.2), line(10, 24, 180, 0.2)]);
    view.fitWidth();
    assert.equal(frame.style.getPropertyValue('--message-fit-inline-size'), '195px');
});

test('fitWidth leaves one-line replies and task lists at their natural width', () => {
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
    assert.equal(frame.style.getPropertyValue('--message-fit-inline-size'), '');
});

test('setPlacement gives the stylesheet the tail distance from both edges', () => {
    const env = load();
    const { view, frame } = makeView(env);
    view.setPlacement('above', 30);
    assert.equal(frame.dataset.previewSide, 'above');
    assert.equal(frame.style.getPropertyValue('--message-tail-offset'), '30px');
    assert.equal(frame.style.getPropertyValue('--message-tail-offset-end'), '225px');
});

test('preferredHeight caps at the shared maximum, not at the desktop window height', () => {
    const env = load();
    const { view, frame, text } = makeView(env);
    view.update({ key: 'a', text: 'long' });
    text.offsetHeight = 400;
    frame.computed = { maxHeight: '100%', vars: { '--message-max-block-size': '280px' } };
    assert.equal(view.preferredHeight(), 280);
    text.offsetHeight = 48;
    assert.equal(view.preferredHeight(), 75);
    text.offsetHeight = 0;
    view.update({ key: 'b', text: '' });
    assert.equal(view.preferredHeight(), 51, 'the close button keeps one line of height');
});

test('desktop window: the bubble shifts so its tail lands on the ball', () => {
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
    frame.querySelector('.neko-minimized-message-close').offsetHeight = 30;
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
