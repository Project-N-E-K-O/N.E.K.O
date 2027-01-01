'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const base = path.resolve(__dirname, '../../static/tutorial/yui15');
const load = file => fs.readFileSync(path.join(base, file), 'utf8');
const languages = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'es', 'pt', 'ru'];

function exercise(day, opts = {}) {
    const lang = opts.lang || 'zh-CN';
    const copy = JSON.parse(load('lessons/0' + day + '/' + lang + '.json'));
    const lines = JSON.parse(load('dialogue/' + lang + '.json'));
    const signal = new AbortController();
    const actions = [], spoken = [], tips = [], notes = [], effects = [], cleaned = [];
    const props = new Set(), frames = new Set();
    const el = () => Object.assign(new EventTarget(), {
        children: [], style: {}, setAttribute() {}, classList: { toggle() {} },
        append(child) { this.children.push(child); }
    });
    const canvas = Object.assign(el(), {
        isConnected: true, lastWheelListener() {},
        getBoundingClientRect() { return { left: 50, top: 40, width: 600, height: 400, right: 650, bottom: 440 }; }
    });
    // Screen units are twice CSS pixels, and the canvas itself is offset.
    const parts = { ArtMesh195: [500, 380], ArtMesh217: [700, 380], ArtMesh230: [600, 520],
        ArtMesh169: [420, 100], ArtMesh172: [780, 100] };
    const transform = { apply: ({ x, y }) => ({ x, y }) };
    const model = {
        scale: { x: 1 }, worldTransform: transform,
        internalModel: {
            localTransform: transform,
            getDrawableBounds(id) {
                const [x, y] = parts[id];
                return { x: x - 5, y: y - 5, width: 10, height: 10 };
            }
        }
    };
    const window = {
        Yui15Lessons: {}, innerWidth: 760, innerHeight: 520,
        live2dManager: {
            pixi_app: { view: canvas, renderer: { screen: { width: 1200, height: 800 } } },
            currentModel: model, modelName: opts.otherModel ? 'other' : 'yui-lolita', isLocked: opts.locked
        }
    };
    const context = vm.createContext({
        window, document: { createElement: el }, AbortController,
        requestAnimationFrame(fn) { frames.add(fn); return fn; },
        cancelAnimationFrame(fn) { frames.delete(fn); },
        Audio: class {
            play() { effects.push('bite'); return Promise.resolve(); }
            pause() {}
        }
    });
    for (const script of ['avatar-practice', '0' + day]) vm.runInContext(load('lessons/' + script + '.js'), context);
    const event = (type, x, y) => {
        const e = Object.assign(new Event(type, { cancelable: true }), {
            clientX: x, clientY: y, pointerId: 1, button: 0, isPrimary: true
        });
        canvas.dispatchEvent(e);
        return e.defaultPrevented;
    };
    function hit(x, y) {
        event('pointerdown', x, y);
        event('pointerup', x, y);
    }
    const keyOf = key => { assert.equal(copy.steps[key]?.length, 2, key); return key; };
    const t = {
        lang, day, copy, muted: !!opts.muted, signal: signal.signal, anchor: canvas,
        line: id => lines['1-' + id].text,
        label(id) { assert.ok(copy.labels[id]); return copy.labels[id]; },
        cleanup(fn) { cleaned.push(fn); },
        prop(node) { props.add(node); return () => props.delete(node); },
        async say(id, pose) {
            assert.ok(pose);
            assert.ok(lines['1-' + id]?.text && lines['1-' + id].duration > 0 && lines['1-' + id].frames.length > 0, id);
            assert.ok(fs.statSync(path.join(base, '../../assets/tutorial/yui15', lang, '1-' + id + '.mp3')).size > 256);
            spoken.push(id);
        },
        wait: async () => {}, waitFor: async fn => fn() || null,
        caption(key) { if (key) tips.push(keyOf(key)); },
        async note(key) { notes.push(keyOf(key)); },
        async choice(key, ids) {
            assert.equal(keyOf(key), 'choice');
            assert.deepEqual([...ids], ['A', 'B']);
            return opts.answer;
        },
        async practice(key, { action, draft, fixedDraft, messages, choices }) {
            keyOf(key);
            actions.push(action);
            if (opts.skip === action) return null;
            if (opts.unavailable === action) return { ok: false, reason: 'unavailable' };
            if (action === 'send') {
                assert.equal(messages[0].text, t.line(101));
                assert.equal(draft, t.label('draft'));
                assert.equal(fixedDraft, true);
            }
            if (action === 'history') {
                assert.deepEqual(Array.from(messages, m => m.text), [t.label('mind'), t.label('guess')]);
                if (opts.full) return { ok: true, method: 'visible' };
            }
            if (action === 'choice' || action === 'inspiration') {
                assert.equal(messages[0].text, t.line(day === 1 ? 112 : 205));
                assert.deepEqual(Array.from(choices, c => c.text), [t.label('A'), t.label('B')]);
            }
            if (action === 'drop') {
                assert.equal(props.size, 1);
                if (opts.abort) { signal.abort(); throw new Error('cancel'); }
                // Outside the face and on the other exercise's hotspot.
                hit(90, 90);
                hit(350, day === 1 ? 160 : 300);
                assert.ok(!spoken.includes(day === 1 ? 104 : 204));
                if (opts.swap) window.live2dManager.currentModel = { ...model };
                for (let n = 0; n < (opts.hits ?? 4); n++) hit(350, day === 1 ? 300 : 160);
            }
            return { action, method: 'button', choiceId: opts.answer };
        },
        async showBar() {
            assert.equal(day, 1);
            assert.equal(props.size, 0, 'the candy must be put down before she answers');
            actions.push('view');
        },
        async closeChat() { actions.push('close'); },
        async act(key, view, { event, guard, until }) {
            assert.equal(keyOf(key), 'zoom');
            assert.equal(actions.at(-1), 'close', 'the bar gives the wheel its space');
            assert.ok(!spoken.includes(102) || spoken.includes(112), 'finish the greeting before zoom');
            assert.equal(event, 'wheel');
            assert.equal(view, canvas);
            assert.equal(guard({ deltaY: -10 }), false);
            assert.equal(guard({ deltaY: 10 }), true);
            assert.equal(until(), false);
            if (opts.skip === 'zoom') return false;
            if (!opts.zoomMiss) model.scale.x *= 0.95;
            return true;
        }
    };
    async function run() {
        try { await window.Yui15Lessons[day](t); }
        finally {
            cleaned.forEach(fn => fn());
            assert.equal(props.size, 0);
            assert.equal(frames.size, 0);
            assert.equal(event('pointerdown', 350, 300), false);
        }
    }
    return { run, actions, spoken, notes, tips, effects, copy };
}

test('D1 and D2 exercise real tool steps and both recorded endings across eight languages', async () => {
    for (const day of [1, 2]) {
        const reference = exercise(day).copy;
        for (const lang of languages) {
            for (const answer of ['A', 'B']) {
                const s = exercise(day, { lang, answer });
                for (const key of ['steps', 'labels']) assert.deepEqual(Object.keys(s.copy[key]), Object.keys(reference[key]));
                assert.ok([s.copy.title, s.copy.intro, s.copy.outro, ...Object.values(s.copy.labels),
                    ...Object.values(s.copy.steps).flat()].every(line => typeof line === 'string' && line.trim()));
                await s.run();
                if (day === 1) {
                    assert.deepEqual(s.actions, ['send', 'tools', 'lollipop', 'drop', 'view', 'choice', 'close']);
                    assert.deepEqual(s.spoken, [101, 102, 103, 104, 112, answer === 'A' ? 108 : 109]);
                    assert.deepEqual(s.tips.slice(-3), ['eat', 'lastBite', 'drop']);
                    assert.equal(s.effects.length, 3);
                } else {
                    assert.deepEqual(s.actions, ['history', 'fold', 'tools', 'paw', 'drop', 'inspiration', 'choice', 'close']);
                    assert.deepEqual(s.spoken, [201, 202, 203, 204, 205, ...(answer === 'A' ? [211] : [212, 208])]);
                    assert.deepEqual(s.tips.slice(-2), ['againPet', 'pawDrop']);
                }
            }
        }
    }
});

test('no bite/pat acknowledgement without a real hit, even on early drop, skipped tools or model changes', async () => {
    for (const day of [1, 2]) {
        for (const option of [{ hits: 0 }, { swap: true }, { skip: 'tools' }, { unavailable: day === 1 ? 'lollipop' : 'paw' }, { otherModel: true }]) {
            const s = exercise(day, { ...option, answer: day === 1 ? 'A' : 'B' });
            await s.run();
            assert.ok(!s.spoken.some(id => [104, 105, 106, 108, 204, 208].includes(id)));
            if (day === 2) assert.ok(s.notes.includes('mindRule'));
        }
        const aborted = exercise(day, { abort: true });
        await assert.rejects(aborted.run(), /cancel/);
    }
});

test('skips, compact history unavailable, alternate replies, muted feedback and real zoom state', async () => {
    for (const opts of [{ skip: 'send' }, { unavailable: 'send' }]) {
        const s = exercise(1, opts);
        await s.run();
        assert.deepEqual(s.spoken, [101]);
    }
    for (const opts of [{ locked: true }, { zoomMiss: true }, { skip: 'zoom' }]) {
        const s = exercise(1, { ...opts, muted: true, hits: 1, skip: opts.skip || 'choice' });
        await s.run();
        assert.equal(s.effects.length, 0);
        assert.equal(s.notes.includes('noZoom'), !opts.skip);
        assert.equal(s.spoken.at(-1), 112);
    }
    const full = exercise(2, { unavailable: 'history', answer: 'A' });
    await full.run();
    assert.ok(!full.actions.includes('fold'));
    assert.ok(full.notes.includes('readRules'));
    assert.ok(full.actions.includes('view'));
    const visible = exercise(2, { full: true, answer: 'B' });
    await visible.run();
    assert.deepEqual(visible.actions, ['history', 'tools', 'paw', 'drop', 'inspiration', 'choice', 'close']);
    assert.deepEqual(visible.notes, ['readRules']);
    for (const action of ['inspiration', 'choice']) {
        const skipped = exercise(2, { skip: action, answer: 'A' });
        await skipped.run();
        assert.equal(skipped.spoken.at(-1), 205);
        const unavailable = exercise(2, { unavailable: action, answer: 'A' });
        await unavailable.run();
        assert.equal(unavailable.spoken.at(-1), 211);
    }
});
