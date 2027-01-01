'use strict';
// The native day-two path must use the compact drawer. A full-chat note or
// a fallback choice card would let the lesson finish without a chat receipt.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

module.exports = async function dayTwo(ctx) {
    const { pet, chat, wait, delay, hover, inspect, evaluate, surfaceStateStore, pointer, report, out } = ctx;
    assert.equal(ctx.day, 2);
    const labels = require(path.join(ctx.root, 'static/tutorial/yui15/lessons/02', ctx.locale + '.json')).labels;
    const step = id => wait(pet, id, key => document.querySelector('#yui15-guide')?.dataset.step === key, id);
    const line = id => wait(pet, 'line ' + id,
        key => document.querySelector('#yui15-guide')?.dataset.line === key, '1-' + id);
    const button = id => '#yui15-guide [data-yui15-action="' + id + '"]';
    const practice = '#react-chat-window-root[data-yui15-practice] ';
    const handle = practice + '.compact-history-visibility-handle';
    const paw = practice + '[data-compact-tool-id="fist"]';
    const snapshots = report.snapshots = [];
    async function shot(win, label) {
        const file = path.join(out, label + '.png');
        fs.writeFileSync(file, (await win.webContents.capturePage()).toPNG());
    }
    async function compact(id, action) {
        await step(id);
        await wait(chat, 'compact ' + action, expected =>
            document.querySelector('#react-chat-window-overlay')?.dataset.yui15Action === expected &&
            !!document.querySelector('[data-yui15-practice] [data-yui15-step]'), action);
        // Wait for drawer and tool transitions before screenshots and hit tests.
        await delay(1250);
        const info = await inspect(chat);
        const native = surfaceStateStore.getSnapshot();
        const owner = await evaluate(chat, () => window.reactChatWindowHost.getShellState()?.ownerLease?.owner);
        snapshots.push({ id, action, authority: info.authority, owner, presentation: native.compactPresentation,
            activeOwner: native.ownerLease?.owner, ipc: info.bus, practice: info.practice });
        assert.equal(info.role, 'compact');
        assert.equal(info.bus, 'electron-ipc');
        assert.equal(info.visible, true);
        assert.equal(info.authority, true);
        assert.equal(owner, 'tutorial');
        assert.equal(native.ownerLease?.owner, 'tutorial');
        assert.equal(native.compactPresentation, 'expanded');
    }
    async function tap(win, name, selector, index = 0) {
        const point = await wait(win, 'hit ' + name, (sel, which) => {
            const el = document.querySelectorAll(sel)[which];
            if (!el || el.disabled || !el.getClientRects().length) return;
            const r = el.getBoundingClientRect();
            const x = Math.round(r.x + r.width / 2), y = Math.round(r.y + r.height / 2);
            const top = document.elementFromPoint(x, y);
            const hit = sel === '.yui15-d01-ring' ? top === window.live2dManager?.pixi_app?.view : el.contains(top);
            return hit && { x, y };
        }, selector, index);
        await hover(win, point.x, point.y, name);
        assert.equal(pointer.ignored(win), false, name + ' is click-through');
        const matches = await evaluate(win, (pos, sel, which) => {
            const top = document.elementFromPoint(pos.x, pos.y);
            return sel === '.yui15-d01-ring'
                ? top === window.live2dManager?.pixi_app?.view
                : document.querySelectorAll(sel)[which]?.contains(top);
        }, point, selector, index);
        assert.ok(matches, name + ' moved before mouseDown');
        for (const type of ['mouseDown', 'mouseUp']) {
            win.webContents.sendInputEvent({ type, ...point, button: 'left', clickCount: 1 });
            await delay(55);
        }
    }

    await wait(pet, 'day two model and guide', () =>
        !!window.live2dManager?.currentModel && document.querySelector('#yui15-guide')?.dataset.day === '2');
    await step('intro');
    assert.equal((await inspect(pet)).bus, 'electron-ipc');
    await tap(pet, 'begin', button('start'));
    await line(201);
    await line(202);
    await compact('openHistory', 'history');
    await tap(chat, 'open history', handle);
    await compact('foldHistory', 'fold');
    await wait(chat, 'two practice lines', (selector, a, b) => {
        const panel = document.querySelector('[data-yui15-practice]');
        return document.querySelector(selector)?.getAttribute('aria-expanded') === 'true'
            && panel?.textContent.includes(a) && panel.textContent.includes(b);
    }, handle, labels.mind, labels.guess);
    await shot(chat, 'history');
    await tap(chat, 'fold history', handle);
    await compact('toolMenu', 'tools');
    assert.equal(await evaluate(chat, sel => document.querySelector(sel)?.getAttribute('aria-expanded'), handle), 'false');
    await tap(chat, 'open tools', practice + '.compact-input-tool-toggle');
    await line(203);
    await compact('paw', 'paw');
    await tap(chat, 'take paw', paw);
    await compact('pet', 'drop');
    await tap(pet, 'first pat', '.yui15-d01-ring');
    await step('againPet');
    await line(204);
    await shot(pet, 'first-pat');
    await tap(pet, 'second pat', '.yui15-d01-ring');
    await step('pawDrop');
    await tap(chat, 'put paw down', paw);
    await line(205);
    await compact('inspire', 'inspiration');
    await shot(chat, 'ideas');
    await tap(chat, 'open inspiration', practice + '.compact-input-tool-item-galgame');
    await compact('choice', 'choice');
    const options = '.composer-galgame-option';
    await wait(chat, 'two reply options', (sel, a, b) => {
        const choices = document.querySelectorAll(sel);
        return choices.length === 2 && choices[0].textContent.includes(a) && choices[1].textContent.includes(b);
    }, options, labels.A, labels.B);
    await shot(chat, 'choice');
    await tap(chat, 'reply B', options, 1);
    await line(212);
    await line(208);
    await step('outro');
    await shot(pet, 'outro');
    await tap(pet, 'finish', button('finish'));
    await wait(pet, 'schedule settled', () => !window.NekoYui15Schedule.active && !document.querySelector('#yui15-guide'));
    await wait(chat, 'practice released', () => !document.querySelector('[data-yui15-practice]')
        && window.reactChatWindowHost.getShellState()?.ownerLease?.owner !== 'tutorial');
    assert.notEqual(surfaceStateStore.getSnapshot().ownerLease?.owner, 'tutorial');
    assert.ok(report.relay.some(e => e.action === 'yui_guide_compact_chat_ready' && e.ready === true));
    for (const event of ['tutorial_lifecycle_started', 'prepare_compact_chat', 'compact_chat_heartbeat',
        'restore_compact_chat', 'tutorial_lifecycle_ended']) {
        assert.ok(report.relay.some(e => e.action === 'yui_guide_' + event), 'missing IPC ' + event);
    }
    const saved = await evaluate(pet, async () => {
        await window.NekoSevenDayTutorialState.flush();
        return (await (await fetch('/api/seven-day-tutorial/state')).json()).state;
    });
    assert.ok(saved.completedRounds.includes(2) && !saved.skippedRounds.includes(2));
    const traffic = await evaluate(pet, async () => (await fetch('/qa/traffic')).json());
    assert.ok(traffic.connections > 0);
    assert.equal(traffic.stream_data, 0);
    assert.equal(report.external, 0);
    return { history: ['opened', 'folded'], pats: 2, inspiration: 'B', response: [212, 208], traffic };
};
