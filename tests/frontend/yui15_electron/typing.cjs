'use strict';
// node tests/frontend/yui15_electron/run.cjs --same-window --manual --day 1 --scenario tests/frontend/yui15_electron/typing.cjs
// Replace --same-window with --desktop to exercise independent windows.
const assert = require('node:assert/strict');

function observePet() {
    const model = window.live2dManager.currentModel;
    const im = model.internalModel, core = im.coreModel;
    const tilt = core.getModel().parameters.ids.indexOf('ParamAngleZ');
    const edits = [], frames = [];
    const unsubscribe = window.nekoCrossWindowBus.subscribe('neko-face-typing', ({ payload }) => {
        const at = performance.now();
        // Read only the IPC schema. Use the pet's own clock for every interval.
        edits.push({ at, fields: Object.keys(payload).sort().map(key => [key, typeof payload[key]]) });
    });
    const sample = () => {
        // inputPoint reflects the temporary view actually used by the last
        // Cubism draw. The model's persisted x/y and scale never change.
        const { inputPoint } = window.NekoLive2DPresenceMotion;
        const a = inputPoint(model, null, 0, 0);
        const b = a && inputPoint(model, null, 100, 0);
        frames.push({
            at: performance.now(), tilt: core.getParameterValueByIndex(tilt),
            listening: window.NekoFaceBridge.face.state === 'listening',
            view: !!a, scale: a ? 100 / (b.x - a.x) : 1,
        });
    };
    im.on('beforeModelUpdate', sample);
    window.__finishTypingProbe = () => {
        im.off('beforeModelUpdate', sample);
        if (typeof unsubscribe === 'function') unsubscribe();
        delete window.__finishTypingProbe;
        return { edits, frames };
    };
}

module.exports = async function typing({ pet, chat, click, hover, wait, delay, evaluate, report, sameWindow }) {
    await wait(pet, 'ordinary Live2D', () => window.NekoFaceBridge?.presenceReady
        && window.NekoFaceBridge.holding && !window.NekoYui15?.active && !window.NekoYui15Schedule?.active);
    await wait(chat, 'ordinary relay', () => !!window.isNekoFaceComposerInput
        && !document.querySelector('[data-yui15-practice]'));
    await delay(950);
    const selector = await evaluate(chat, () => document.querySelector('textarea.composer-input')?.getClientRects().length
        ? 'textarea.composer-input' : '[data-compact-hit-region-id="capsule:text"]');
    // Enter the separate transparent window from outside its editor so
    // the PC host also observes an initial click-through decision.
    if (!sameWindow) await hover(chat, 2, 2, 'outside editor');
    await click(chat, selector);
    assert.equal(report.input.at(-1).ignored, false);
    await wait(chat, 'editor focus', () => document.activeElement?.matches('textarea.composer-input'));

    await evaluate(pet, observePet);
    await delay(480);
    // Use native editing only. No submission, clipboard, event injection or gesture calls.
    for (const key of '雨停啦散步去') {
        await chat.webContents.insertText(key);
        await delay(345);
    }
    await chat.webContents.insertText('吧');
    await delay(1380);
    await chat.webContents.insertText('呀');
    await delay(720);
    const { edits, frames } = await evaluate(pet, () => window.__finishTypingProbe());
    assert.equal(edits.length, 8);
    for (const edit of edits) assert.deepEqual(edit.fields, [['at', 'number'], ['composer', 'boolean']]);
    const pause = edits[6].at, resume = edits[7].at;
    assert.ok(pause - edits[0].at >= 1500);
    const visible = frames.filter(frame => frame.view);
    const first = visible[0], last = visible.at(-1);
    const returned = frames.find(frame => frame.at >= resume);
    assert.ok(first && last && returned, 'need a rendered listening pose and a subsequent frame');
    // The eyes and shoulders lead the camera, so its first rendered sample
    // follows the 900 ms pause threshold by one or more frames.
    assert.ok(first.at - pause >= 890 && first.at - pause < 1250, 'movement must follow the pause');
    assert.ok(last.listening && last.at <= resume && resume - last.at < 180, 'still listening at the next edit');
    assert.ok(last.scale > 1.01 && last.scale < 1.10, 'light lean');
    assert.ok(Math.abs(last.tilt - returned.tilt) > 1, 'the actual head tilt must release on input');
    assert.ok(returned.at - resume < 180 && !returned.view, 'first model update restores the ordinary view');
    assert.ok(frames.filter(frame => frame.at >= resume).every(frame => !frame.view));
    return {
        edits: edits.length, fields: edits[0].fields, typingMs: pause - edits[0].at,
        motionAfterMs: first.at - pause, scale: last.scale,
        tilt: last.tilt, restingTilt: returned.tilt, releaseMs: returned.at - resume,
    };
};
