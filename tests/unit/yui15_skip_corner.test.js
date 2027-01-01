'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { JSDOM } = require('jsdom');

const asset = file => readFileSync(join(__dirname, '../../static/tutorial/yui15', file), 'utf8');
const source = asset('view.js');
const css = asset('guide.css');
const locales = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'pt', 'es'];

function fixture(t, { day = 1, replay = false, locale = 'zh-CN' } = {}) {
    const { window } = new JSDOM('<!doctype html><body></body>', {
        runScripts: 'outside-only', pretendToBeVisual: true
    });
    t.after(() => window.close());
    const doc = window.document;
    doc.head.appendChild(doc.createElement('style')).textContent = css;
    window.ResizeObserver = class { observe() {} disconnect() {} };
    window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
    window.HTMLDialogElement.prototype.close = function () { this.open = false; };
    window.eval(source);
    const controller = new window.AbortController();
    const events = [];
    const labels = require('../../static/locales/' + locale + '.json').tutorial15;
    const view = window.Yui15View.create({
        day, replay, signal: controller.signal,
        tr: key => labels[key].replace('{{day}}', day),
        performance: { pause: () => events.push('pause'), resume: () => events.push('resume') },
        end(status, stop = false) { events.push([status, stop]); controller.abort(); }
    });
    const action = id => doc.querySelector('[data-yui15-action="' + id + '"]');
    return { window, doc, labels, view, action, events, controller };
}

test('the same skip button survives card replacement and speech across all daily views', t => {
    // JSDOM discards viewport clamp() declarations during parsing.
    const corner = css.match(/#yui15-guide \.y15-skip-corner\s*\{([^}]+)\}/)[1];
    assert.match(corner, /\btop:\s*\S/);
    assert.match(corner, /\bright:\s*\S/);
    for (let day = 1; day <= 14; day++) {
        const { window, view, action, controller, labels } = fixture(t, {
            day, locale: locales[(day - 1) % locales.length]
        });
        const skip = action('skip');
        assert.equal(skip.parentNode, view.layer);
        assert.ok(skip.matches('button.neko-dialog[type=button]'));
        assert.equal(skip.getAttribute('aria-haspopup'), 'dialog');
        assert.equal(skip.textContent, labels.skip);
        assert.equal(skip.title, labels.skipDay);
        const style = window.getComputedStyle(skip);
        assert.equal(style.position, 'fixed');
        assert.equal(style.pointerEvents, 'auto');
        assert.equal(window.getComputedStyle(view.layer).pointerEvents, 'none');
        view.paint('intro', labels.day);
        view.action('start', () => {});
        view.paint('', '');
        view.sub('...');
        assert.equal(action('skip'), skip);
        view.sub('');
        view.paint('practice', labels.day);
        assert.equal(action('skip'), skip);
        assert.equal(view.layer.querySelectorAll('[data-yui15-action="skip"]').length, 1);
        assert.ok(view.panel.contains(action('mute')));
        controller.abort();
        assert.equal(skip.isConnected, false);
    }
});

test('small-window rules preserve the status notice and its close button in both scenes', t => {
    const { doc, view } = fixture(t);
    const toast = doc.body.appendChild(doc.createElement('div'));
    toast.id = 'status-toast';
    const mark = toast.appendChild(doc.createElement('span'));
    mark.className = 'neko-notice-mark';
    const text = toast.appendChild(doc.createElement('span'));
    text.id = 'status-toast-text';
    const close = toast.appendChild(doc.createElement('button'));
    close.id = 'status-toast-close';
    // JSDOM does not apply media queries. Exercise each selector against the
    // actual three descendants and the notice itself, including both branches.
    const small = Array.from(doc.styleSheets[0].cssRules).find(r => r.media?.mediaText.includes('max-width'));
    const rules = Array.from(small.cssRules);
    const matches = (el, key, value) => rules.some(r => r.style[key] === value && el.matches(r.selectorText));
    for (const id of ['yui15-guide', 'yui15-seat']) {
        view.layer.id = id;
        assert.ok(matches(mark, 'display', 'none'));
        assert.ok(matches(text, 'overflow', 'auto'));
        assert.ok(!matches(toast, 'display', 'none'));
        assert.ok(!matches(close, 'display', 'none'));
    }
    view.layer.remove();
    assert.ok(!matches(mark, 'display', 'none'));
});

test('a late chat rectangle moves a stationary lesson card without a resize', t => {
    const { window, view, controller } = fixture(t);
    const pending = new Map();
    let serial = 0, boxes = [];
    window.requestAnimationFrame = fn => { pending.set(++serial, fn); return serial; };
    window.cancelAnimationFrame = id => pending.delete(id);
    function tick() {
        assert.equal(pending.size, 1);
        const [id, paint] = pending.entries().next().value;
        pending.delete(id);
        paint();
    }
    window.innerWidth = 1200;
    window.innerHeight = 800;
    window.NekoYui15Chat = { obstacles: () => boxes };
    Object.defineProperties(view.panel, {offsetWidth: {value: 360}, offsetHeight: {value: 240}});
    view.paint('practice', 'Practice');
    tick();
    const start = parseFloat(view.panel.style.left);
    boxes = [{left: start - 8, right: start + 368, top: 0, bottom: 800}];
    const geometry = () => window.dispatchEvent(new window.Event('yui15-chat-geometry'));
    geometry();
    geometry();
    tick();
    const left = parseFloat(view.panel.style.left);
    assert.ok(left >= boxes[0].right || left + 360 <= boxes[0].left);
    geometry();
    controller.abort();
    geometry();
    assert.equal(pending.size, 0);
});

test('skip-step never ends the day and only skip-day confirms the skip', t => {
    const { window, doc, view, action, events, labels } = fixture(t);
    view.paint('practice', labels.day);
    view.action('skip-step', () => events.push('step'), true, labels.skipStep).click();
    assert.deepEqual(events, ['step']);
    assert.equal(view.paused, false);
    const skip = action('skip');
    skip.focus();
    skip.click();
    skip.click();
    assert.deepEqual(events, ['step', 'pause']);
    assert.equal(doc.querySelectorAll('dialog[open]').length, 1);
    assert.equal(doc.activeElement, action('back'));
    doc.querySelector('dialog').dispatchEvent(new window.Event('cancel', { cancelable: true }));
    assert.equal(doc.activeElement, skip);
    assert.deepEqual(events, ['step', 'pause', 'resume']);
    skip.click();
    action('skip-day').click();
    assert.deepEqual(events.at(-1), ['skipped', false]);
    assert.equal(view.layer.isConnected, false);
});

test('confirmation clears chat bubbles and stays still when later updates leave it clear', t => {
    const { window, action, doc } = fixture(t);
    window.innerWidth = 1200;
    window.innerHeight = 800;
    let boxes = [{left: 650, right: 750, top: 500, bottom: 560}];
    let reads = 0;
    window.NekoYui15Chat = { obstacles() { reads++; return boxes; } };
    window.HTMLDialogElement.prototype.showModal = function () {
        this.open = true;
        this.getBoundingClientRect = () => {
            const inset = this.style.inset.split(' ');
            return { left: parseFloat(inset[3]) || 396, top: parseFloat(inset[0]) || 250, width: 408, height: 300 };
        };
        this.querySelector('footer').getBoundingClientRect = () => ({ top: this.getBoundingClientRect().top + 230 });
    };
    const geometry = () => window.dispatchEvent(new window.Event('yui15-chat-geometry'));
    action('skip').click();
    const modal = doc.querySelector('dialog');
    assert.equal(modal.getBoundingClientRect().top, 16);
    boxes = [{ left: 500, right: 700, top: 0, bottom: 800 }];
    geometry();
    const side = modal.getBoundingClientRect();
    assert.ok(side.left + side.width < 500 || side.left > 700);
    boxes = [];
    geometry();
    assert.deepEqual(modal.getBoundingClientRect(), side);
    window.dispatchEvent(new window.Event('resize'));
    assert.equal(modal.style.inset, '');
    action('back').click();
    const before = reads;
    geometry();
    assert.equal(reads, before);
});

test('replay offers an exit without changing progress or automatic reminders', t => {
    const { view, action, labels, events } = fixture(t, { day: 14, replay: true });
    assert.equal(action('skip').title, labels.cancel);
    action('skip').click();
    assert.equal(action('skip-day'), null);
    assert.equal(action('stop'), null);
    action('back').click();
    assert.equal(view.paused, false);
    action('skip').click();
    action('later').click();
    assert.deepEqual(events, ['pause', 'resume', 'pause', ['cancelled', false]]);
});
