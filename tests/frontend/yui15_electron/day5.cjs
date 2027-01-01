'use strict';

// A real pet, compact chat and independent model manager. The only supplied
// catalogue is the bundled Yui model; no settings are saved by this scenario.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

module.exports = async function audition({ pet, chat, out, manual, origin, BrowserWindow, wait, click, evaluate, delay }) {
    const result = { steps: [] };
    const shot = async (win, name) => {
        // The offscreen manager can present a frame after its DOM has moved.
        // Let the dropdown scroll and the native highlight reach the bitmap.
        if (win !== pet && name !== 'failure-model') {
            await evaluate(win, () => new Promise(resolve =>
                requestAnimationFrame(() => requestAnimationFrame(() => resolve(true)))));
        }
        const capture = await win.webContents.capturePage();
        assert.ok(!capture.isEmpty(), name);
        fs.writeFileSync(path.join(out, name + '.png'), capture.toPNG());
    };
    async function act(key, selector, win = pet) {
        await wait(pet, key, k => document.querySelector('#yui15-guide')?.dataset.step === k, key);
        if (win !== pet) {
            await wait(win, 'real target ' + key, sel => {
                const el = document.querySelector(sel);
                const ring = document.querySelector('[data-yui15-relay] .click-guide-highlight.is-visible');
                if (!el || el.disabled || !ring) return false;
                const r = el.getBoundingClientRect(), h = ring.getBoundingClientRect();
                const x = r.left + r.width / 2, y = r.top + r.height / 2;
                return el.contains(document.elementFromPoint(x, y)) &&
                    h.left <= x && x <= h.right && h.top <= y && y <= h.bottom;
            }, selector);
        }
        await delay(280);
        await shot(win, key);
        await click(win, selector);
        result.steps.push(key);
    }

    result.compact = await evaluate(chat, () => document.body.dataset.chatHostKind);
    assert.equal(result.compact, 'compact');
    await wait(pet, 'ready', () => !!window.NekoYui15Schedule && !!window.live2dManager?.currentModel);
    await evaluate(pet, () => {
        window.__day5Done = false;
        window.addEventListener('neko:tutorial-completed', e => {
            if (e.detail.day === 5) window.__day5Done = true;
        });
    });
    if (manual) await evaluate(pet, () => { void window.NekoYui15Schedule.replay(5); });
    // At startup the compact chat's bounds can arrive after the intro.
    // Wait for the actual button to settle before aiming a native pointer.
    await wait(pet, 'intro positioned', () => {
        const start = document.querySelector('#yui15-guide [data-yui15-action=start]');
        if (!start) return false;
        const { left, top, width } = start.getBoundingClientRect();
        const position = [left, top, width].join(',');
        if (window.__day5Intro?.position !== position) {
            window.__day5Intro = { position, since: performance.now() };
        }
        return width > 0 && performance.now() - window.__day5Intro.since > 1000;
    });
    await click(pet, '#yui15-guide [data-yui15-action=start]');
    await wait(pet, 'star ready', () => document.querySelector('#yui15-guide')?.dataset.step === 'star');
    const point = await evaluate(pet, () => {
        const r = window.live2dManager.currentModel.getBounds();
        return { x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height * .35) };
    });
    pet.webContents.sendInputEvent({ type: 'mouseMove', ...point });
    await act('star', '#live2d-btn-settings');
    await act('settings', '#live2d-menu-all-settings');
    await act('character', '#neko-settings-window [data-nk-nav="character"]');
    await act('model', '#neko-settings-window .nk-set__card:has([data-i18n="avatarMenu.settings.character.modelHint"])');
    let model;
    for (let i = 0; i < 100 && !model; i++) {
        model = BrowserWindow.getAllWindows().find(win => {
            if (win.isDestroyed()) return false;
            const url = win.webContents.getURL();
            if (!url.startsWith(origin + '/')) return false;
            return ['/model_manager', '/l2d'].includes(new URL(url).pathname.replace(/\/+$/, ''));
        });
        if (!model) await delay(80);
    }
    assert.ok(model && model !== pet && model !== chat, 'model manager did not open');
    await evaluate(model, () => performance.setResourceTimingBufferSize(1500));
    try {
        // The desktop wardrobe opens on the character/skin cards. Follow the
        // cat icon into the model controls, not the separate emotion editor.
        const settings = '.salon-tools button[data-view="settings"]';
        await wait(model, 'wardrobe opened on skins', () =>
            !!document.querySelector('#sidebar.mode-live2d[data-salon="looks"]') &&
            !document.querySelector('#expression-select-btn')?.getClientRects().length);
        await wait(model, 'wardrobe model painted', () =>
            !!window.live2dManager?.getCurrentModel?.()?.internalModel?.coreModel &&
            !window.live2dManager._isLoadingModel);
        await act('modelSettings', settings, model);
        await wait(model, 'Live2D preview controls', selector =>
            document.querySelector(selector)?.getAttribute('aria-pressed') === 'true' &&
            !!document.querySelector('#sidebar.mode-live2d[data-salon="settings"] #expression-select-btn')?.getClientRects().length &&
            !!window.live2dManager?.getCurrentModel?.()?.internalModel?.coreModel, settings);
        await act('chooseExpr', '#expression-select-btn', model);
        await act('pickExpression', '#expression-dropdown [data-value$="xxy.exp3.json"]', model);
        const selected = await evaluate(model, () => {
            const im = window.live2dManager.getCurrentModel().internalModel;
            const core = im.coreModel;
            const index = core.getParameterIndex('Param68');
            if (index < 0 || index >= core.getParameterCount()) throw Error('Missing star-eye parameter');
            const value = () => core.getParameterValueByIndex(index);
            const probe = window.__day5Eye = { baseline: value(), peak: 0, frames: 0 };
            im.on('beforeModelUpdate', () => {
                probe.last = value();
                if (window._expressionPreviewRestoreTimer) {
                    probe.frames++;
                    probe.peak = Math.max(probe.peak, probe.last);
                } else if (probe.frames) probe.restored = probe.last;
            });
            return document.getElementById('expression-select').value;
        });
        assert.match(selected, /xxy\.exp3\.json$/);
        await act('play', '#play-expression-btn', model);
        // Do not infer a successful preview just from a button click or a
        // timer. Verify the actual Cubism parameter moved and was restored.
        await wait(model, 'star visible', () => window.__day5Eye.peak > window.__day5Eye.baseline + .1);
        // Prefer the full stars. On throttled offscreen windows reserve time
        // for two actual paints before the native five-second preview ends.
        const started = Date.now();
        while (Date.now() - started < 1500 && await evaluate(model, () =>
            !!window._expressionPreviewRestoreTimer && window.__day5Eye.last < .9)) await delay(75);
        await shot(model, 'playing');
        await wait(model, 'star restored', () => !window._expressionPreviewRestoreTimer &&
            Math.abs(window.__day5Eye.restored - window.__day5Eye.baseline) < .1);
        result.preview = await evaluate(model, () => {
            const loaded = performance.getEntriesByType('resource').filter(r =>
                /\/(xxy\.exp3\.json|yui-lolita\.moc3)$/.test(new URL(r.name).pathname) &&
                (r.responseStatus === 200 || r.decodedBodySize > 0));
            return { ...window.__day5Eye, width: innerWidth, height: innerHeight,
                assets: [...new Set(loaded.map(r => new URL(r.name).pathname.split('/').pop()))] };
        });
        assert.ok(result.preview.assets.includes('yui-lolita.moc3'));
        assert.ok(result.preview.assets.includes('xxy.exp3.json'));
        await act('revert', '#backToMainBtn', model);
        await act('back', '#neko-settings-window .nk-winbtn--close');
        await act('choice', '[data-yui15-choice="lend"]');
        await act('outro', '[data-yui15-action=finish]');
        await wait(pet, 'completed', () => window.__day5Done);
        assert.equal(await evaluate(pet, () => !!document.querySelector('#yui15-guide,.yui15-d05-gem')), false);
        return result;
    } catch (error) {
        if (!model.isDestroyed()) await shot(model, 'failure-model');
        throw error;
    } finally {
        fs.writeFileSync(path.join(out, 'preview.json'), JSON.stringify(result, null, 2));
    }
};
