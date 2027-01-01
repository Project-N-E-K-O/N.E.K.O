'use strict';
// From the repository root, with the desktop fixture environment configured:
// node tests/frontend/yui15_electron/run.cjs --day 1 --host tests/frontend/yui15_electron/seat_host.py --after tests/frontend/yui15_electron/seat.cjs
const assert = require('node:assert/strict');
// Add --choice cushion for B → A. The default A → B uses native text input.
const action = '（我把棒棒糖悄悄别在你左耳朵后面）';

// Detached audio elements aren't in the DOM. Observe their real play/ended
// events and read the live Cubism mouth parameter without changing playback.
function observe(cues) {
    const log = window.__seatLog = { audio: [], captions: [], starts: 0, submitted: 0 };
    // The desktop manager can still overwrite eyes and lips after
    // beforeModelUpdate. Read the parameters handed to Cubism itself.
    window.__seatAtDraw = (model, sample) => {
        const raw = model.coreModel.getModel();
        const update = raw.update;
        const own = Object.hasOwn(raw, 'update');
        function observed(...args) {
            sample();
            return update.apply(this, args);
        }
        raw.update = observed;
        return () => {
            if (raw.update !== observed) return;
            if (own) raw.update = update;
            else delete raw.update;
        };
    };
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function (...args) {
        this.addEventListener('playing', () => {
            const key = this.currentSrc.match(/\/(0-160[1-6])\.mp3/)?.[1];
            if (!key) return;
            const clip = { key, start: Date.now() - this.currentTime * 1000, audible: this.volume > 0 && !this.muted, ended: false, mouth: 0 };
            log.audio.push(clip);
            const model = window.live2dManager?.currentModel?.internalModel;
            const ids = model?.coreModel?.getModel()?.parameters?.ids;
            const index = ids?.indexOf('ParamMouthOpenY');
            const ear = key === '0-1606' ? ids?.indexOf('Param45') : -1;
            if (ear >= 0) clip.ear = [];
            const sample = () => {
                // Sample the left ear across the two twitches at 220 and 520 ms.
                if (ear >= 0 && this.currentTime < .8) clip.ear.push([
                    Math.round(this.currentTime * 1000), +model.coreModel.getParameterValueByIndex(ear).toFixed(3),
                ]);
                if (index >= 0) clip.mouth = Math.max(clip.mouth, model.coreModel.getParameterValueByIndex(index));
            };
            const stop = model ? window.__seatAtDraw(model, sample) : () => {};
            this.addEventListener('ended', () => { clip.ended = true; clip.end = Date.now(); stop(); }, { once: true });
            this.addEventListener('emptied', stop, { once: true });
        }, { once: true });
        return play.apply(this, args);
    };
    // Sample the actual native chat surface. A cue received by the bus may
    // still be clipped, replaced by a full message or hidden behind the editor.
    if (cues) {
        let frame;
        const sample = () => {
            frame = requestAnimationFrame(sample);
            const caption = window.reactChatWindowHost.getCompactCaption();
            if (!caption?.segmentId?.endsWith(':yui15-seat') || document.hidden) return;
            const text = document.querySelector('.compact-chat-speech .compact-chat-capsule-text');
            if (!text?.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return;
            const position = text.closest('.compact-chat-speech').dataset.speechPosition;
            if (position !== 'inline' && position !== 'ticker') return;
            const range = document.createRange();
            range.selectNodeContents(text);
            const ink = range.getBoundingClientRect();
            const clip = text.closest('.compact-chat-speech-view').getBoundingClientRect();
            const width = Math.min(clip.right, ink.right, innerWidth) - Math.max(clip.left, ink.left, 0);
            const height = Math.min(clip.bottom, ink.bottom, innerHeight) - Math.max(clip.top, ink.top, 0);
            if (!ink.width || !ink.height || width < Math.min(ink.width, 20)
                || width + 2 < Math.min(ink.width, clip.width) || height + 2 < ink.height) return;
            if (text.textContent !== caption.text) return;
            // Keep only cue indices and geometry in the report.
            const index = cues.indexOf(text.textContent);
            let cue = log.captions.at(-1);
            if (cue?.index !== index) {
                cue = { index, first: Date.now(), position, frames: 0, editing: 0 };
                log.captions.push(cue);
            }
            cue.last = Date.now();
            cue.frames++;
            const editor = document.querySelector('textarea.composer-input:enabled');
            if (editor && editor === document.activeElement && editor.getClientRects().length) cue.editing++;
        };
        frame = requestAnimationFrame(sample);
        window.__stopSeatCues = () => cancelAnimationFrame(frame);
    }
    addEventListener('neko-assistant-turn-start', e => {
        if (e.detail.source === 'new_user_icebreaker') log.starts++;
    });
    addEventListener('neko:icebreaker-free-text-submitted', () => log.submitted++);
}

// Attach after the voice hands the model to its waiting pose. Do not read
// any editor content from the typing channel or write to Cubism parameters.
function watchPeek() {
    const model = window.live2dManager.currentModel.internalModel;
    const core = model.coreModel;
    const ids = core.getModel().parameters.ids;
    const left = ids.indexOf('ParamEyeLOpen'), right = ids.indexOf('ParamEyeROpen');
    const counts = { closed: 0, peek: 0, reclosed: 0, edits: 0, anonymous: true };
    let firstEdit;
    const unsubscribe = window.nekoCrossWindowBus.subscribe('neko-face-typing', ({ payload }) => {
        if (!counts.edits) firstEdit = performance.now();
        counts.edits++;
        counts.anonymous &&= payload.seat === true && typeof payload.at === 'number'
            && Object.keys(payload).length === 2;
    });
    const sample = () => {
        const l = core.getParameterValueByIndex(left), r = core.getParameterValueByIndex(right);
        if (l < .1 && r < .1) counts[counts.peek ? 'reclosed' : 'closed']++;
        if (l < .1 && r > .16 && r < .6) {
            if (!counts.peek && firstEdit != null) counts.afterEditMs = Math.round(performance.now() - firstEdit);
            counts.peek++;
        }
    };
    const stop = window.__seatAtDraw(model, sample);
    window.__endPeek = () => {
        stop();
        if (typeof unsubscribe === 'function') unsubscribe();
        delete window.__endPeek;
        return counts;
    };
}

function visibleCandy() {
    const candy = document.querySelector('body > img.y15-seat-candy');
    if (!candy || candy.hidden || !candy.naturalWidth || Number(getComputedStyle(candy).opacity) < .5) return '';
    const box = candy.getBoundingClientRect();
    return box.width && box.height && box.bottom > 0 && box.top < innerHeight
        && box.left < innerWidth && box.right > 0 ? candy.dataset.spot : '';
}

module.exports = async function seat({ pet, chat, evaluate, wait, click, delay, report, origin, choice, locale }) {
    const labels = require('../../../static/tutorial/icebreaker/locales/' + locale + '.json');
    const lines = require('../../../static/tutorial/yui15/dialogue/' + locale + '.json');
    const cushion = choice === 'cushion';
    const branch = cushion ? 'B' : 'A', spot = cushion ? 'cushion' : 'ear';
    const expected = ['0-1601', cushion ? '0-1603' : '0-1602', '0-1604', cushion ? '0-1605' : '0-1606'];
    const stats = async () => (await fetch(origin + '/qa/seat')).json();
    const traffic = async () => (await fetch(origin + '/qa/traffic')).json();
    const options = count => wait(chat, 'seat options: ' + count, n => {
        const buttons = [...document.querySelectorAll('.composer-choice-option')];
        return buttons.length === n && buttons.map(button => button.textContent.trim());
    }, count);
    const ended = key => wait(pet, key + ' ended', k => window.__seatLog.audio.some(c => c.key === k && c.ended), key);
    const draftIs = text => document.querySelector('textarea.composer-input')?.value === text;
    const waiting = () => window.reactChatWindowHost.captureSwitchSnapshot().choicePrompt?.seatStage === 'waiting';
    const focus = () => document.activeElement?.matches('textarea.composer-input');
    const edit = async () => {
        const selector = await evaluate(chat, () => document.querySelector('textarea.composer-input')?.getClientRects().length
            ? 'textarea.composer-input' : '[data-compact-hit-region-id="capsule:text"]');
        await click(chat, selector);
        await wait(chat, 'editable composer', focus);
    };
    const press = keyCode => {
        for (const type of ['keyDown', 'keyUp']) chat.webContents.sendInputEvent({ type, keyCode });
    };
    const first = report.input.length;
    await evaluate(pet, observe);
    const cues = expected.flatMap((key, clip) => lines[key].cues.map(([start, text], i, all) => ({
        clip, start, end: all[i + 1]?.[0] ?? lines[key].duration, text,
    })));
    await evaluate(chat, observe, cues.map(c => c.text));
    await click(pet, '#yui15-guide [data-yui15-action="finish"]');
    const tray = '#neko-day1-systray-intro-modal .neko-day1-systray-primary';
    await wait(pet, 'tray visible', selector => !!document.querySelector(selector), tray);
    await delay(750);
    assert.deepEqual((await stats()).calls, [], 'the route must wait for the tray');
    await click(pet, tray);
    assert.deepEqual(await options(2), [labels['seat.yes'], labels['seat.no']]);
    await ended(expected[0]);
    await delay(850);
    await click(chat, '.composer-choice-option:nth-child(' + (cushion ? 2 : 1) + ')');
    await wait(chat, 'waiting during response', waiting);
    await ended(expected[1]);
    assert.deepEqual(await options(2), [labels['seat.cushion'], labels['seat.ear']]);
    await ended(expected[2]);
    await wait(chat, 'write your own action', () => !!document.querySelector('.icebreaker-reply-hint button')?.getClientRects().length);
    await delay(250);
    await evaluate(pet, watchPeek);
    if (cushion) {
        // Let the quiet-room peek finish before choosing the cushion.
        await delay(5700);
    } else {
        await click(chat, '.icebreaker-reply-hint button');
        await wait(chat, 'write an action', focus);
        // Native IME commits. Pause after the first phrase, while she peeks.
        for (const [phrase, ms] of [['（我把', 1050], ['棒棒糖', 420], ['悄悄', 310],
            ['别在', 360], ['你', 195], ['左耳朵', 510], ['后面）', 660]]) {
            await chat.webContents.insertText(phrase);
            await delay(ms);
        }
        assert.ok(await evaluate(chat, draftIs, action), 'all native commits must remain in the composer');
    }
    const eyes = await evaluate(pet, () => window.__endPeek());
    assert.ok(eyes.closed && eyes.peek && eyes.reclosed, 'closed eyes → one small peek → closed eyes');
    assert.ok(eyes.anonymous, 'typing IPC must carry only a timestamp and the seat flag');
    if (cushion) assert.equal(eyes.edits, 0);
    else assert.ok(eyes.afterEditMs > 0 && eyes.afterEditMs < 1050, 'peek during the first pause');
    assert.equal(await evaluate(pet, visibleCandy), '');
    assert.equal(await evaluate(chat, () => window.__seatLog.submitted), 0);
    if (cushion) await click(chat, '.composer-choice-option:nth-child(1)');
    else press('Enter');
    await wait(chat, 'waiting during reveal', waiting);
    if (!cushion && !await evaluate(chat, focus)) await edit();
    assert.equal(await wait(pet, 'reveal candy', visibleCandy), spot);
    await ended(expected[3]);

    // Hold only the local HTTP acknowledgement. Both windows, native input,
    // rollback, and the handoff to the ordinary composer run unmodified.
    const deadline = Date.now() + 6000;
    while (!(await stats()).ending && Date.now() < deadline) await delay(100);
    assert.ok((await stats()).ending, 'the final clip must lead to route/end');
    assert.ok(await evaluate(pet, () => !!window.newUserIcebreaker.getActiveSession()));
    assert.ok(await evaluate(chat, waiting));
    await edit();
    const next = '这回换我找';
    assert.ok(await evaluate(chat, draftIs, ''), 'the committed action must leave an empty composer');
    await chat.webContents.insertText(next);
    await wait(chat, 'next draft', draftIs, next);
    assert.ok(await evaluate(chat, waiting));
    press('Enter');
    await delay(400);
    assert.ok(await evaluate(chat, draftIs, next), 'a rejected submission must restore its draft');
    assert.equal((await traffic()).stream_data, 0);
    assert.equal(await evaluate(chat, () => window.__seatLog.submitted), cushion ? 0 : 1);
    const ack = await fetch(origin + '/qa/seat/ack', { method: 'POST' });
    assert.ok((await ack.json()).ok);
    await wait(pet, 'handoff', () => !window.newUserIcebreaker.getActiveSession()
        && window.NekoNewUserIcebreakerState.hasCompletedDay(1));
    await wait(chat, 'ordinary composer', () => !window.reactChatWindowHost.captureSwitchSnapshot().choicePrompt);
    assert.deepEqual(await options(0), []);
    assert.equal(await evaluate(pet, visibleCandy), '');
    await edit();
    assert.ok(await evaluate(chat, draftIs, next), 'handoff must retain the unsent draft');
    press('End');
    await chat.webContents.insertText('？');
    await wait(chat, 'ordinary draft is editable', draftIs, next + '？');
    await delay(850);

    const state = await stats();
    assert.equal(state.active, false);
    assert.equal((await traffic()).stream_data, 0);
    assert.ok(state.calls.every(call => call.ok), 'every icebreaker payload must match its fixture');
    assert.deepEqual(state.calls.map(c => [c.path, c.clip || c.branch || '']), [
        ['route/start', ''], ['context', expected[0]], ['context', branch], ['choice', branch],
        ['context', expected[1]], ['context', expected[2]],
        ...(cushion ? [] : [['free-text/interpret', 'B']]),
        ['context', expected[3]], ['route/end', ''],
    ]);
    const voice = await evaluate(pet, () => window.__seatLog);
    const view = await evaluate(chat, () => { window.__stopSeatCues(); return window.__seatLog; });
    assert.deepEqual(voice.audio.map(c => c.key), expected);
    assert.ok(voice.audio.every(c => c.ended && c.audible && c.mouth > 0.08));
    assert.deepEqual(view.audio, []);
    assert.equal(voice.starts + view.starts, 0);
    assert.deepEqual(view.captions.map(c => c.index), cues.map((_, i) => i), 'all visible cues in order');
    for (const [i, cue] of view.captions.entries()) {
        const { clip, start, end } = cues[i];
        const audio = voice.audio[clip];
        const from = Math.max(cue.first, audio.start + start * 1000);
        const to = Math.min(cue.last, audio.end, audio.start + end * 1000);
        assert.ok(cue.frames >= 2 && to > from, 'readable cue during actual playback: ' + i);
    }
    if (!cushion) assert.ok(view.captions.at(-1).editing >= 2, 'readable while composing');
    assert.equal(view.submitted, cushion ? 0 : 1);
    const [ask, react, prompt, reveal] = expected.map(key => lines[key].text);
    const expectedMessages = [ask, labels[cushion ? 'seat.no' : 'seat.yes'], react, prompt,
        cushion ? labels['seat.cushion'] : action, reveal];
    assert.ok(await evaluate(chat, texts => {
        const messages = window.reactChatWindowHost.getState().messages.filter(m => m.id?.startsWith('icebreaker-'));
        return messages.length === texts.length && messages.every((m, i) => m.blocks[0].text === texts[i]);
    }, expectedMessages), 'the six visible chat messages must stay in order');
    const blocked = report.input.slice(first).filter(point => point.ignored === true).map(point => point.label);
    assert.deepEqual(blocked, [], 'the shell must accept clicks at each seat control');
    return { audio: voice.audio, captions: view.captions.length, cues: view.captions, submitted: view.submitted,
        spot, eyes, calls: state.calls, streams: 0 };
};
