'use strict';

// Use the real desktop preload, screen snapshot, renderer, settings, drag
// handlers and peek lifecycle. The host must provide an isolated widget state.
// Input is delivered to the offscreen BrowserWindow, never the OS cursor.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

module.exports = async function edgePeek({ pet, chat, out, manual, evaluate, wait, click, delay, pointer, screen }) {
    const result = { steps: [] };
    const initialBounds = pet.getBounds();
    const shot = async name => fs.writeFileSync(path.join(out, name + '.png'), (await pet.webContents.capturePage()).toPNG());
    const inspect = () => evaluate(pet, () => {
        const m = window.live2dManager;
        const stage = m?.getLive2DPeekHostStageInfo?.();
        return {
            step: document.querySelector('#yui15-guide')?.dataset.step,
            generation: m?._live2DDragGeneration ?? 0, phase: stage?.phase,
            box: stage?.visibleBounds, peek: m?.isLive2DPeekActive?.(),
            desktop: !!window.__NEKO_DESKTOP_RUNTIME__, screen: !!window.electronScreen?.getCurrentDisplay,
            enabled: window.nekoWidgetMode?.isEnabled?.(), locked: m?.isLocked,
            lockEdge: window.edgePeekLockEnabled, pending: window.NekoSettingsStore?.isPending?.('edgePeekEnabled'),
            width: innerWidth, height: innerHeight
        };
    });
    const step = async key => {
        await wait(pet, key, expected => document.querySelector('#yui15-guide')?.dataset.step === expected, key);
        result.steps.push(key);
    };
    const press = async (key, selector) => {
        await step(key);
        await delay(250);
        await click(pet, selector);
    };
    const send = async (type, x, y) => {
        x = Math.round(x); y = Math.round(y);
        pointer.at(pet, x, y);
        pet.webContents.sendInputEvent({ type, x, y, button: 'left', clickCount: 1,
            ...(type === 'mouseMove' ? { modifiers: ['leftButtonDown'] } : {}) });
        await delay(32);
    };
    const drag = async (x, y, tx, ty) => {
        pointer.at(pet, x, y);
        pet.webContents.sendInputEvent({ type: 'mouseMove', x: Math.round(x), y: Math.round(y) });
        await delay(250);
        await send('mouseDown', x, y);
        for (let n = 1; n <= 30; n++) await send('mouseMove', x+(tx-x)*n/30, y+(ty-y)*n/30);
        await send('mouseUp', tx, ty);
    };
    const point = () => evaluate(pet, () => {
        const r = window.live2dManager.currentModel.getBounds();
        return [Math.round(r.x + r.width * .5), Math.round(r.y + r.height / 3)];
    });
    const api = () => evaluate(pet, async () => (await (await fetch('/api/widget-mode/state', { cache:'no-store' })).json()).state);
    try {
        await wait(pet, 'avatar ready', () => !!window.NekoYui15Schedule && !!window.live2dManager?.currentModel);
        // PC uses a screen-sized transparent pet window. Reproduce this
        // particular display's bounds in the isolated offscreen instance.
        const display = screen.getDisplayMatching(pet.getBounds());
        pet.setBounds(display.bounds);
        await wait(pet, 'desktop sized', (w, h) => innerWidth === w && innerHeight === h, display.bounds.width, display.bounds.height);
        await delay(650);
        result.before = await inspect();
        assert.ok(result.before.desktop || result.before.screen);
        result.compact = await evaluate(chat, () => document.body.dataset.chatHostKind);
        assert.equal(result.compact, 'compact');
        result.beforeState = await api();
        assert.equal(result.beforeState?.enabled, false, 'Use a fresh isolated Widget Mode host');
        result.display = await evaluate(pet, async () => {
            const c = await window.electronScreen?.getDesktopCoordinateSnapshot?.();
            return { version: c?.version, workArea: c?.display?.workArea, origin: c?.renderer?.screenOrigin };
        });
        console.log('bridge', result.before, result.display);
        assert.equal(result.display.version, 2);
        await evaluate(pet, () => {
            window.__day9Finished = false;
            window.addEventListener('neko:tutorial-completed', e => {
                if (e.detail.day === 9) window.__day9Finished = true;
            });
        });
        if (manual) await evaluate(pet, () => { void window.NekoYui15Schedule.replay(9); });
        await click(pet, '#yui15-guide [data-yui15-action="start"]');
        const [x, y] = await point();
        pointer.at(pet, x, y);
        pet.webContents.sendInputEvent({ type:'mouseMove', x, y });
        await press('star', '#live2d-btn-settings');
        await press('settings', '#live2d-menu-all-settings');
        await press('avatar', '#neko-settings-window [data-nk-nav="avatar"]');
        await press('enable', '#neko-settings-window .nk-setrow:has([data-neko-setting="edgePeekEnabled"])');
        await wait(pet, 'enabled', () => window.nekoWidgetMode?.isEnabled() && !window.NekoSettingsStore?.isPending?.('edgePeekEnabled'));
        result.enabledState = await api();
        assert.equal(result.enabledState.enabled, true);
        if (await evaluate(pet, () => !!(window.edgePeekLockEnabled || window.NekoSettingsStore.get('edgePeekLockEnabled')))) {
            await press('unlock', '#neko-settings-window .nk-setrow:has([data-neko-setting="edgePeekLockEnabled"])');
        }
        await press('close', '#neko-settings-window .nk-titlebar .nk-winbtn--close');
        await step('drag');
        await delay(600);
        const { width, height } = await inspect();
        await drag(...await point(), width-1, height / 2);
        await wait(pet, 'peek active', () => window.live2dManager.getLive2DPeekHostStageInfo()?.phase === 'peeking');
        result.peek = await inspect();
        assert.ok(result.peek.generation > result.before.generation);
        assert.equal(result.peek.peek, true);
        await step('choice');
        await shot('peek');
        await click(pet, '[data-yui15-choice="back"]');
        await step('pull');
        const b = (await inspect()).box;
        await drag((b.left+b.right)/2, b.top+b.height*.32, width*.745, height*.535);
        await wait(pet, 'pulled back', () => !window.live2dManager.isLive2DPeekActive());
        result.pulled = await inspect();
        assert.ok(result.pulled.generation > result.peek.generation);
        await step('outro');
        await shot('pulled');
        await click(pet, '[data-yui15-action="finish"]');
        await wait(pet, 'completed', () => window.__day9Finished);
        assert.equal(await evaluate(pet, () => !!document.querySelector('.yui15-d09-trip, #yui15-guide')), false);
        return result;
    } finally {
        pointer.resetPoint();
        result.last = await inspect();
        fs.writeFileSync(path.join(out, 'edge.json'), JSON.stringify(result, null, 2));
        console.log('last', result.last);
        pet.setBounds(initialBounds);
    }
};
