'use strict';

// node tests/frontend/yui15_electron/run.cjs --scenario tests/frontend/yui15_electron/day11-13.cjs --day 13 --choice both
// Day 11 also needs --host tests/frontend/yui15_electron/memory_host.py.
// Add --manual for replay. Natural runs enter the lesson through the daily schedule.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

module.exports = async function practice(ctx) {
    const { root, out, day, manual, locale, pet, origin, BrowserWindow, wait, evaluate, delay, hover, pointer, report } = ctx;
    const choice = ctx.choice ?? 'both';
    assert([11, 12, 13].includes(day), 'Use --day 11, 12 or 13');
    assert(['both', 'count'].includes(choice) && (day === 13 || !ctx.choice), 'Day 13 accepts --choice both|count');
    const copy = require(path.join(root, 'static/tutorial/yui15/lessons', String(day), locale + '.json'));
    const step = key => wait(pet, key, k => document.querySelector('#yui15-guide')?.dataset.step === k, key);
    const shot = async (win, key) => fs.writeFileSync(path.join(out, key + '.png'), (await win.webContents.capturePage()).toPNG());
    const exercise = '#react-chat-window-root[data-yui15-practice] ';
    const closed = () => wait(ctx.chat, 'practice closed', () => !document.querySelector('[data-yui15-practice],.compact-export-preview-region'));

    // sendInputEvent bypasses OS click-through. Verify the main-process decision
    // at the same point after hover, before delivering either button event.
    async function press(win, key, selector, pause = 1000) {
        await wait(win, key + ' visible', s => !!document.querySelector(s)?.getClientRects().length, selector);
        await delay(pause);
        const point = await wait(win, key + ' target', s => {
            const el = document.querySelector(s);
            if (!el || el.disabled || el.closest('[hidden],[inert]')) return;
            const r = el.getBoundingClientRect();
            const x = Math.round(r.left + r.width / 2), y = Math.round(r.top + r.height / 2);
            if (el.contains(document.elementFromPoint(x, y))) return { x, y };
        }, selector);
        await hover(win, point.x, point.y, key);
        await shot(win, key);
        assert.ok(await evaluate(win, (s, p) => document.querySelector(s)?.contains(document.elementFromPoint(p.x, p.y)),
            selector, point), key + ' moved after hover');
        if (win === pet || win === ctx.chat) assert.equal(pointer.ignored(win), false, key + ' clicked through');
        for (const type of ['mouseDown', 'mouseUp']) {
            win.webContents.sendInputEvent({ type, ...point, button: 'left', clickCount: 1 });
            await delay(55);
        }
    }

    async function ready(key) {
        await step(key);
        for (let i = 0; !ctx.chat && i < 80; i++) await delay(100);
        assert.ok(ctx.chat, 'No compact window');
        await wait(ctx.chat, 'practice ' + key, s =>
            document.body.dataset.chatHostKind === 'compact' && location.pathname === '/chat' &&
            document.getElementById('react-chat-window-shell').dataset.chatSurfaceMode === 'compact' &&
            !document.getElementById('react-chat-window-overlay').hidden && !!document.querySelector(s),
        exercise + '[data-yui15-step]');
        assert.ok(report.relay.some(r => r.action === 'yui_guide_compact_chat_ready' && r.ready === true));
        (report.practiceBounds ||= {})[key] = ctx.chat.getContentBounds();
    }

    async function reply(key, label, index) {
        await ready(key);
        const sel = '.compact-chat-choice-anchor .composer-galgame-option:nth-of-type(' + index + ')';
        await wait(ctx.chat, 'localized option ' + label, (s, text) => document.querySelector(s)?.textContent.includes(text),
            sel, copy.labels[label]);
        await press(ctx.chat, key, sel);
    }

    async function memoryVisit() {
        assert.ok((await fetch(origin + '/qa/memory')).ok, 'Pass --host tests/frontend/yui15_electron/memory_host.py');
        await step('quick');
        const position = await evaluate(pet, () => {
            const r = window.live2dManager.currentModel.getBounds();
            return [Math.round(r.x + r.width * .5), Math.round(r.y + r.height * .35)];
        });
        await hover(pet, ...position, 'avatar');
        await press(pet, 'quick', '#live2d-btn-settings');
        await step('memory');
        await press(pet, 'memory', '#live2d-menu-memory');
        const find = () => BrowserWindow.getAllWindows().find(w => w.webContents.getURL().startsWith(origin + '/memory_browser'));
        for (let i = 0; !find() && i < 100; i++) await delay(100);
        const memory = find();
        assert.ok(memory, 'Missing memory window');
        async function item(key, sel) {
            await step(key);
            await wait(memory, 'memory guide ' + key, () => !!document.querySelector('[data-yui15-relay] .click-guide-highlight.is-visible'));
            await press(memory, key, sel);
        }
        await item('profile', '#memory-tab-profile');
        const about = '#memory-panel-profile [data-profile-toc="about_you"]';
        await wait(memory, 'profile ready', s => !!document.querySelector(s), about);
        if (!await evaluate(memory, s => document.querySelector(s).getAttribute('aria-current') === 'true', about)) {
            await item('aboutYou', about);
        }
        await item('impression', '#memory-panel-profile .profile-row[role=button][aria-expanded=false]');
        await item('why', '#memory-panel-profile .profile-item.is-current [data-profile-focus$=":why"]');
        await wait(memory, 'synthetic source', () =>
            document.querySelector('#memory-lineage-drawer:not([hidden]) .lineage-words')?.innerText === '给悠怡买的草莓糖');
        await item('sourceClose', '#memory-lineage-drawer-close');
        await item('back', 'button.close-page-btn');
        await step('candy');
        assert.equal(await evaluate(pet, () => !!document.querySelector('#live2d-menu-memory')?.getClientRects().length), false);
        assert.deepEqual(await (await fetch(origin + '/qa/memory')).json(), { overview: 1, lineage: 1 });
        await press(pet, 'candy', '[data-yui15-action=next]');
        await reply('choice', 'one', 1);
        await step('correction');
        await press(pet, 'correction', '[data-yui15-action=next]');
    }

    async function bookmark() {
        await ready('send');
        await wait(ctx.chat, 'fixed draft', (s, text) => document.querySelector(s)?.value === text,
            exercise + 'textarea.composer-input', copy.draft);
        await press(ctx.chat, 'send', exercise + 'button.compact-input-tool-toggle[data-face=send][type=submit]', 1600);
        await reply('confirm', 'yes', 1);
        await closed();
        await reply('choice', 'two', 2);
    }

    async function preview() {
        await ready('export');
        const chat = ctx.chat;
        const lines = require(path.join(root, 'static/tutorial/yui15/dialogue', locale + '.json'));
        const count = value => wait(chat, 'selection ' + value,
            v => document.querySelector('.compact-export-history-count')?.textContent.trim() === v, value);
        await press(chat, 'export', '[data-compact-tool-id=export]', 1800);
        await count('0/2');
        assert.equal(await evaluate(chat, () => document.querySelector('.compact-export-history-export').disabled), true);
        await press(chat, 'selectAll', '.compact-export-history-controls .compact-export-history-control:first-of-type');
        await count('2/2');
        await press(chat, 'preview', '.compact-export-history-export');
        await wait(chat, 'only the two practice lines', expected => {
            const messages = [...document.querySelectorAll('.compact-export-preview-region .compact-export-preview-message')];
            const actions = [...document.querySelectorAll('.compact-export-preview-action')];
            return messages.length === 2 && messages.every((n, i) =>
                n.dataset.compactExportPreviewMessageId?.startsWith('yui-guide-practice-') &&
                n.textContent.includes(expected[i]) && n.textContent.includes('17:59:50')) &&
                actions.length >= 2 && actions.every(b => b.disabled);
        }, [lines['2-1304'].text, lines['2-1305'].text]);
        await delay(400);
        await shot(chat, 'preview-content');
        report.preview = await evaluate(chat, () => ['region', 'back', 'title', 'body'].map(name => {
            const el = document.querySelector('.compact-export-preview-' + name);
            const { left, top, right, bottom } = el.getBoundingClientRect();
            return { name, top, bottom, visible: left >= 0 && top >= 0 && right <= innerWidth && bottom <= innerHeight &&
                el.contains(document.elementFromPoint((left + right) / 2, (top + bottom) / 2)) };
        }));
        assert.ok(report.preview.every(r => r.visible), 'Preview clipped or covered');
        // Keep the preview on screen while Yui asks for the first line.
        await step('choice');
        await closed();
        await press(pet, choice, '[data-yui15-choice="' + choice + '"]', 1600);
        await wait(pet, 'voiced ending ' + choice, id => document.querySelector('#yui15-guide')?.dataset.line === id,
            choice === 'both' ? '2-1302' : '2-1303');
    }

    await wait(pet, 'guide and avatar ready', () => !!window.NekoYui15Schedule?.replay && !!window.live2dManager?.currentModel);
    await evaluate(pet, d => {
        window.__practiceFinished = false;
        window.addEventListener('neko:tutorial-completed', e => {
            if (e.detail?.day === d) window.__practiceFinished = true;
        });
    }, day);
    if (manual) await evaluate(pet, d => { void window.NekoYui15Schedule.replay(d); }, day);
    await step('intro');
    await press(pet, 'start', '#yui15-guide [data-yui15-action=start]', 2200);
    await ({ 11: memoryVisit, 12: bookmark, 13: preview })[day]();
    await press(pet, 'finish', '#yui15-guide [data-yui15-action=finish]', 2600);
    await wait(pet, 'complete', () => window.__practiceFinished);
    await closed();
    assert.ok(report.relay.some(r => r.action === 'yui_guide_restore_compact_chat'));
    const traffic = await (await fetch(origin + '/qa/traffic')).json();
    assert.equal(traffic.stream_data, 0);
    return { day, manual, choice: day === 13 ? choice : day === 11 ? 'one' : 'two', traffic };
};
