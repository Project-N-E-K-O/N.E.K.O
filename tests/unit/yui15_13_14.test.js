'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const base = path.resolve(__dirname, '../../static/tutorial/yui15');
const read = name => fs.readFileSync(path.join(base, name), 'utf8');
const copyFor = (day, lang) => JSON.parse(read('lessons/' + day + '/' + lang + '.json'));
const locales = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'pt', 'es'];

async function play(day, answer, {lang = 'zh-CN', mode = 'draw', skip, abort} = {}) {
    const copy = copyFor(day, lang);
    const bank = JSON.parse(read('dialogue/' + lang + '.json'));
    const lines = [], notes = [], steps = [], times = [], classes = [];
    const canvas = {dataset: {practiceState: 'ready'}};
    const props = new Set();
    const pen = {
        drawImage(source) {
            assert.equal(source, canvas);
            assert.equal(source.dataset.practiceState, 'finished');
            steps.push('sketch');
        },
        stroke() { steps.push('sample'); }
    };
    let open = false;
    const document = {
        createElement(tag) {
            return {
                tag, append() {}, setAttribute() {}, classList: {add: cls => classes.push(cls)},
                getContext: () => pen,
                contentDocument: {querySelector: () => skip === 'frame' ? null : canvas}
            };
        }
    };
    const window = {Yui15Lessons: {}, matchMedia: () => ({matches: true})};
    vm.runInNewContext(read('lessons/' + day + '.js'), {document, window, Path2D: class {}});
    const run = window.Yui15Lessons[day]({
        copy, lang,
        line: id => bank['2-' + id].text,
        async say(id, pose, onTime) {
            lines.push(id);
            assert.ok(pose);
            const voice = bank['2-' + id];
            assert.ok(voice?.text && voice.duration > 0);
            const key = '../../assets/tutorial/yui15/' + lang + '/2-' + id + '.mp3';
            assert.ok(fs.statSync(path.join(base, key)).size > 0);
            if (id === abort) throw new Error('stop');
            if (id === 1301) assert.equal(open, !skip);
            if (id !== 1303) return;
            const cues = voice.cues.map(([seconds]) => seconds);
            const clock = [...props].find(el => el.tag === 'time');
            for (const seconds of cues) {
                onTime(seconds, cues);
                times.push(clock.dateTime);
            }
        },
        async choice(key, names) {
            assert.ok(copy.steps[key]);
            assert.ok(names.every(name => copy.labels[name]));
            const id = key === 'start' ? mode : answer;
            assert.ok(names.includes(id));
            return id;
        },
        async practice(key, options) {
            assert.equal(key, 'export');
            assert.equal(options.action, 'export');
            assert.deepEqual(JSON.parse(JSON.stringify(options.messages)), [1304,1305].map(id => ({
                role: 'assistant', text: bank['2-' + id].text, time: '17:59:50'
            })));
            open = true;
            if (skip === 'unavailable') return {ok: false, action: 'export'};
            if (skip) return null;
            return {action: 'export', ok: true, method: 'preview'};
        },
        async closeChat() { open = false; },
        async frameStep(key) {
            assert.equal(key, 'draw');
            assert.equal(mode, 'draw');
            assert.equal(props.size, 0);
            await Promise.resolve();
            if (abort === 'mount') throw Error('stop');
            steps.push('ready');
        },
        prop(el) {
            if (el.tag === 'iframe') {
                assert.equal(mode, 'draw');
                assert.equal(el.src, '/drawing_guess_demo?yui15_practice=1');
                assert.equal(steps.at(-1), 'ready');
                steps.push('board');
            }
            if (el.tag === 'time') times.push(el.dateTime);
            props.add(el);
            return () => props.delete(el);
        },
        async note(key) { assert.ok(copy.steps[key]); notes.push(key); },
        async wait() {},
        async waitFor(check) { return check(); },
        async act(key, frame, {until}) {
            assert.equal(frame.tag, 'iframe');
            assert.ok(copy.steps[key]);
            steps.push(key);
            if (skip === key) return false;
            if (skip === 'empty') return true;
            canvas.dataset.practiceState = key === 'draw' ? 'drawn' : 'finished';
            return until();
        }
    });
    if (abort) await assert.rejects(run, /stop/);
    else await run;
    assert.equal(props.size, 0);
    assert.equal(open, false);
    return {lines, notes, steps, times, classes};
}

test('days 13 and 14 retain both endings and sync the clock to each dubbed take', async () => {
    for (const lang of locales) {
        for (const day of [13, 14]) {
            const copy = copyFor(day, lang);
            for (const group of ['steps','labels']) {
                assert.deepEqual(Object.keys(copy[group]), Object.keys(copyFor(day, 'zh-CN')[group]));
            }
            assert.ok(Object.values(copy.steps).every(row => Array.isArray(row) && row.length === 2));
            assert.ok([copy.title, copy.intro, copy.outro, ...Object.values(copy.steps).flat(),
                ...Object.values(copy.labels)].every(value => typeof value === 'string' && value.trim()));
        }
        const both = await play(13, 'both', {lang});
        assert.deepEqual(both.lines, [1304, 1305, 1301, 1302]);
        assert.deepEqual(both.times, ['17:59:50', '18:00:00']);
        const count = await play(13, 'count', {lang});
        assert.deepEqual(count.lines, [1304, 1305, 1301, 1303]);
        assert.deepEqual(count.times, ['17:59:50','17:59:57','17:59:57','17:59:57','17:59:58','17:59:59','18:00:00']);
        const tails = await play(14, 'tails', {lang});
        assert.deepEqual(tails.lines, [1404, 1405, 1401, 1402]);
        assert.deepEqual(tails.steps, ['ready','board','draw','done','sketch']);
        assert.deepEqual(tails.classes, ['yui15-d14-turn','yui15-d14-keepsake']);
        const you = await play(14, 'you', {lang, mode: 'watch'});
        assert.deepEqual(you.steps, ['sample']);
        assert.deepEqual(you.lines, [1404, 1405, 1401, 1403]);
        assert.deepEqual(you.classes, ['yui15-d14-room','yui15-d14-keepsake']);
    }
});

test('skip and unavailable never count as a preview or a finished drawing', async () => {
    for (const skip of ['export', 'unavailable']) {
        const result = await play(13, 'both', {skip});
        assert.deepEqual(result.notes, ['miss']);
        assert.deepEqual(result.lines, [1304, 1305, 1301, 1302]);
    }
    for (const skip of ['frame', 'draw', 'empty', 'done']) {
        const result = await play(14, 'you', {skip});
        assert.deepEqual(result.notes, ['sample']);
        assert.ok(!result.steps.includes('sketch'));
        assert.deepEqual(result.lines, [1404, 1405, 1401, 1403]);
    }
});

test('interrupted lines unmount the clock, game and paper', async () => {
    for (const abort of [1304,1301,1303]) await play(13, 'count', {abort});
    for (const abort of ['mount',1405,1402]) await play(14, 'tails', {abort});
});

test('practice uses the game’s own brush, history and Done handler without a game session', () => {
    // Exercise the real game closure with a one-pixel canvas. No command,
    // timer, audio, storage, or serialization API is available to this frame.
    let alpha = 0;
    const ctx = {
        save() {}, restore() {}, setTransform() {}, beginPath() {}, moveTo() {}, arc() {},
        clearRect() { alpha = 0; },
        fill() { alpha = this.globalCompositeOperation === 'destination-out' ? 0 : 255; },
        getImageData() { return {data: [0, 0, 0, alpha]}; },
        putImageData(image) { alpha = image.data[3]; }
    };
    const ids = new Map();
    function get(id) {
        if (['side-pane','model-stage','side-resizer','chat-form','tutorial-start-button'].includes(id)) return null;
        if (!ids.has(id)) ids.set(id, {
            width: 1, height: 1, style: {setProperty() {}, removeProperty() {}}, dataset: {},
            setAttribute() {}, classList: {add() {}, remove() {}}, handlers: {},
            getBoundingClientRect: () => ({left: 0, top: 0, width: 1, height: 1}),
            getContext: () => ctx,
            addEventListener(name, fn) { this.handlers[name] = fn; },
            emit(name, trusted = true) {
                this.handlers[name]({isTrusted: trusted, button: 0, clientX: 0, clientY: 0, preventDefault() {}});
            }
        });
        return ids.get(id);
    }
    const document = {
        readyState: 'complete', body: {hasAttribute: key => key === 'data-drawing-practice'},
        getElementById: get, querySelector: () => null, querySelectorAll: () => []
    };
    const window = {get NekoMiniGame() { throw Error('No live rounds in practice'); }};
    vm.runInNewContext(read('../../game/games/drawing_guess/drawing-guess.js'),
        {window, document, clearTimeout, clearInterval});
    const canvas = get('user-canvas'), done = get('done-button');
    const stroke = trusted => {
        canvas.emit('pointerdown', trusted);
        canvas.emit('pointerup', trusted);
    };
    assert.equal(canvas.dataset.practiceState, 'ready');
    stroke(false);
    assert.equal(done.disabled, true);
    stroke(true);
    assert.equal(canvas.dataset.practiceState, 'drawn');
    get('undo-tool').emit('click');
    assert.equal(done.disabled, true);
    get('redo-tool').emit('click');
    assert.equal(done.disabled, false);
    get('eraser-tool').emit('click');
    stroke(true);
    assert.equal(done.disabled, true);
    get('brush-tool').emit('click');
    stroke(true);
    get('clear-canvas-button').emit('click');
    assert.equal(done.disabled, true);
    stroke(true);
    done.emit('click', false);
    assert.equal(canvas.dataset.practiceState, 'drawn');
    done.emit('click');
    assert.equal(canvas.dataset.practiceState, 'finished');
    assert.equal(document.body.inert, true);
});
