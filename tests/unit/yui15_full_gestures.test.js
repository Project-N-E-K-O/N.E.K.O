'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { JSDOM } = require('jsdom');
const { initChatHostInContext } = require('../../static/app-part-test-utils.cjs');

const read = file => readFileSync(join(__dirname, '../..', file), 'utf8');
const source = read('static/tutorial/yui15/chat.js');
const overlay = new JSDOM(read('templates/index.html')).window.document
    .getElementById('react-chat-window-overlay').outerHTML;

async function page(t) {
    const dom = new JSDOM('<!doctype html><body class="subtitle-web-host">' + overlay + '</body>',
        { url: 'http://localhost/', runScripts: 'outside-only', pretendToBeVisual: true });
    const w = dom.window;
    t.after(() => w.close());
    await new Promise(resolve => w.addEventListener('load', resolve, {once:true}));
    const doc = w.document;
    w.innerWidth = 1600;
    w.innerHeight = 900;
    w.appState = {};
    w.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
    w.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
    w.NekoChatWindow = { mount() {}, unmount() {} };
    const host = initChatHostInContext(dom.getInternalVMContext());
    w.reactChatWindowHost.setChatSurfaceMode('full');
    const shell = doc.getElementById('react-chat-window-shell');
    doc.getElementById('react-chat-window-overlay').hidden = false;
    const header = doc.getElementById('react-chat-window-drag-handle');
    const edge = dir => shell.querySelector('[data-resize-dir="' + dir + '"]');
    shell.style.cssText = 'left:334px;top:35px;width:560px;height:838px;transform:none';
    // jsdom doesn't lay out the panel. Only the measurements are supplied,
    // using the real temporary docking selectors and the host's inline values.
    shell.getBoundingClientRect = () => {
        const rect = { left:334, top:35, width:560, height:838 };
        for (const k of Object.keys(rect)) rect[k] = parseFloat(shell.style[k]);
        for (const sheet of doc.styleSheets) for (const rule of sheet.cssRules) {
            if (!rule.selectorText || !rule.selectorText.includes('data-yui15-dock') || !shell.matches(rule.selectorText)) continue;
            if (rule.style.getPropertyValue('inset')) { rect.left = 1154; rect.top = 72; }
            if (rule.style.getPropertyValue('max-width')) {
                rect.width = Math.min(430, rect.width);
                rect.height = Math.min(812, rect.height);
            }
        }
        return rect;
    };
    w.eval(source);
    const emit = name => w.dispatchEvent(new w.CustomEvent('neko:tutorial-' + name, { detail: { yui15:true } }));
    emit('started');
    const send = (type, x, y, target = doc) => target.dispatchEvent(new w.MouseEvent(type, {
        clientX:x, clientY:y, button:0, bubbles:true, cancelable:true
    }));
    function touch(type, x, y, target = doc) {
        const event = new w.Event(type, {bubbles:true, cancelable:true});
        event.touches = type === 'touchend' ? [] : [{clientX:x, clientY:y}];
        target.dispatchEvent(event);
    }
    const stored = () => Object.fromEntries(['left', 'top', 'width', 'height'].map(k =>
        [k, w.localStorage.getItem('neko.reactChatWindow.' + k)]));
    return { w, host, shell, header, edge, emit, send, touch, stored, rect: () => shell.getBoundingClientRect() };
}

const original = {left:334, top:35, width:560, height:838};
const docked = {left:1154, top:72, width:430, height:812};

test('pressing a title or grip cannot jump the dock or create full window settings', async t => {
    const { w, host, header, edge, emit, send, rect } = await page(t);
    const saved = {...w.localStorage};
    for (const target of [header, edge('w')]) {
        send('mousedown', 1156, 82, target);
        assert.ok(host.dragState || host.resizeState);
        assert.deepEqual(rect(), docked);
        send('mousemove', 1160, 85);
        send('mouseup', 1160, 85);
        assert.deepEqual(rect(), docked);
        assert.deepEqual({...w.localStorage}, saved);
    }
    send('mousedown', 1156, 82, header);
    emit('skipped');
    send('mouseup', 1156, 82);
    assert.deepEqual(rect(), original);
    assert.deepEqual({...w.localStorage}, saved);
});

test('full Web drag follows the original grab point and saves the release without altering size', async t => {
    const { header, send, shell, emit, rect, stored } = await page(t);
    send('mousedown', 1200, 83, header);
    send('mousemove', 1160, 105);
    assert.deepEqual(rect(), {...docked, left:1114, top:94});
    send('mousemove', 900, 65);
    send('mouseup', 900, 65);
    assert.deepEqual(rect(), {...docked, left:854, top:54});
    assert.deepEqual(stored(), {left:'854', top:'54', width:null, height:null});
    emit('completed');
    assert.deepEqual(rect(), {...original, left:854, top:54});
    assert.equal(shell.hasAttribute('data-yui15-dock'), false);
});

test('a horizontal resize uses the painted edge and keeps the uncapped height', async t => {
    const { edge, send, shell, emit, rect, stored } = await page(t);
    send('mousedown', 1154, 450, edge('w'));
    send('mousemove', 1154, 487);
    assert.deepEqual(rect(), docked);
    send('mousemove', 1090, 487);
    assert.equal(rect().left, 1090);
    assert.equal(rect().width, 494);
    send('mouseup', 1090, 487);
    assert.deepEqual(stored(), {left:'1090', top:'62', width:'494', height:'838'});
    assert.equal(shell.hasAttribute('data-yui15-dock'), false);
    emit('skipped');
    assert.deepEqual(rect(), {left:1090, top:62, width:494, height:838});
});

test('touch resize after a user drag keeps the original width and is not redocked', async t => {
    const { edge, header, touch, emit, rect, stored } = await page(t);
    touch('touchstart', 1200, 83, header);
    touch('touchmove', 900, 65);
    touch('touchend', 900, 65);
    assert.deepEqual(rect(), {...docked, left:854, top:54});
    touch('touchstart', 1030, 866, edge('s'));
    touch('touchmove', 1030, 796);
    touch('touchend', 1030, 796);
    assert.deepEqual(stored(), {left:'854', top:'54', width:'560', height:'742'});
    emit('completed');
    assert.deepEqual(rect(), {left:854, top:54, width:560, height:742});
});

test('exiting while pressing the resize edge preserves prior settings and the next ordinary resize', async t => {
    const { w, edge, send, emit, rect, stored } = await page(t);
    for (const [key, value] of Object.entries(original)) {
        w.localStorage.setItem('neko.reactChatWindow.' + key, String(value));
    }
    const saved = stored();
    send('mousedown', 1155, 300, edge('w'));
    emit('ended-without-completion');
    send('mouseup', 1155, 300);
    assert.deepEqual(stored(), saved);
    assert.deepEqual(rect(), original);
    send('mousedown', 894, 350, edge('e'));
    send('mousemove', 944, 350);
    send('mouseup', 944, 350);
    assert.deepEqual(stored(), {...saved, width:'610'});
});
