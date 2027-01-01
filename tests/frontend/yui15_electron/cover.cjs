'use strict';

// Exercise the actual Pet-side cover on a fresh native hosted /chat page.
// --manual keeps the day-one lesson from acquiring its own tutorial lease.
// node tests/frontend/yui15_electron/run.cjs --same-window --manual --scenario tests/frontend/yui15_electron/cover.cjs
// node tests/frontend/yui15_electron/run.cjs --same-window --manual --scenario tests/frontend/yui15_electron/cover.cjs --surface minimized
const assert = require('node:assert/strict');

module.exports = async function cover(ctx) {
    const { pet, chat, sameWindowChatHost: host, report, evaluate, wait, delay, click } = ctx;
    assert.ok(host && chat && ctx.manual, 'Use --same-window --manual with compact or minimized');
    const minimized = ctx.preset === 'minimized';
    const draft = 'Unsent test draft';
    const checks = report.cover = [];

    await wait(pet, 'cover available', () =>
        !!window.NekoYui15Cover && !!window.nekoChatSurfaceProtocol?.dispatchCommand);
    await wait(chat, 'authoritative chat', () =>
        window.reactChatWindowHost?.getShellState()?.authoritativeSnapshotActive);
    await delay(1200);

    // Each owner holds a separate reference. One leaves explicitly and the
    // other is disposed by its lesson's AbortSignal.
    async function change(action) {
        await evaluate(pet, async key => {
            const cover = window.NekoYui15Cover;
            if (key === 'hold') {
                const controller = new AbortController();
                window.__coverTest = { release: cover.hold(), controller };
                cover.hold(controller.signal);
            } else if (key === 'release') {
                await window.__coverTest.release();
            } else if (key === 'abort') {
                window.__coverTest.controller.abort();
                delete window.__coverTest;
            }
            await cover.settled();
        }, action);
    }

    async function check(label, visible, userClosed = false) {
        const deadline = Date.now() + 6000;
        let state;
        do {
            await delay(120);
            const snapshot = ctx.surfaceStateStore.getStateSnapshot();
            const rects = host.getChatInputScreenRects();
            const hit = rects.some(r => host.isPointInChatInput({
                x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2),
            }));
            state = {
                label, visible: snapshot.visible, onHost: chat.isOnHostNow(), input: chat.isInputActive(),
                regions: rects.length, hit, base: snapshot.basePresentation,
                presentation: snapshot.compactPresentation,
                userClosed: ctx.windowManager.isReactChatUserClosed(),
                suppressed: snapshot.suppressions.includes('user-closed'),
            };
            if ([state.visible, state.onHost, state.input, hit, rects.length > 0].every(v => v === visible)) break;
        } while (Date.now() < deadline);
        checks.push(state);
        for (const key of ['visible', 'onHost', 'input', 'hit']) assert.equal(state[key], visible, label + ' ' + key);
        assert.equal(state.regions > 0, visible, label + ' native input regions');
        assert.equal(state.userClosed, userClosed, label + ' user choice');
        assert.equal(state.suppressed, userClosed, label + ' suppression');
        assert.equal(state.base, minimized ? 'minimized' : 'expanded');
        assert.equal(state.presentation, !visible ? 'hidden' : minimized ? 'minimized-self-ball' : 'expanded');
    }

    async function focusEditor() {
        const selector = await evaluate(chat, () =>
            document.querySelector('textarea.composer-input')?.getClientRects().length
                ? 'textarea.composer-input' : '[data-compact-hit-region-id="capsule:text"]');
        await click(chat, selector);
        assert.equal(report.input.at(-1).ignored, false);
        await wait(chat, 'focused ordinary input', () => document.activeElement?.matches('textarea.composer-input'));
    }

    await check('initial', true);
    if (!minimized) {
        await focusEditor();
        await chat.webContents.insertText(draft);
        await wait(chat, 'draft entered', text => document.activeElement?.value === text, draft);
    }

    await change('hold');
    await check('both owners', false);
    await change('release');
    await check('one owner', false);
    await change('abort');
    await check('restored', true);
    if (!minimized) {
        await focusEditor();
        report.draftRetained = await evaluate(chat, text => document.activeElement?.value === text, draft);
        assert.equal(report.draftRetained, true);
    }

    // A real programmatic release must not undo a subsequent explicit user close.
    await change('hold');
    await check('covered again', false);
    const closed = await evaluate(pet, async () =>
        (await window.nekoChatSurfaceProtocol.dispatchCommand({ kind: 'request-close', reason: 'user' })).accepted);
    assert.equal(closed, true);
    await change('release');
    await change('abort');
    await check('closed during cover', false, true);
    await change('hold');
    await change('release');
    await change('abort');
    await check('already closed', false, true);
    return { preset: ctx.preset, checks: checks.length };
};
