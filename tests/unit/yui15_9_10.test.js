'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '../../static/tutorial/yui15');
const read = name => fs.readFileSync(path.join(root, name), 'utf8');
const langList = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'es', 'ru', 'pt'];
const lesson = day => 'lessons/' + String(day).padStart(2, '0');
const copyFor = (day, lang) => JSON.parse(read(lesson(day) + '/' + lang + '.json'));

function setup(day, answer, opt = {}) {
    const lang = opt.lang || 'zh-CN', copy = copyFor(day, lang);
    const events = [], spoken = [], notes = [], sheets = new Set(), rows = [];
    let enabled = !!opt.peeking, active = !!opt.peeking, picked = false;
    const model = {};
    const host = {
        Yui15Lessons: {}, __NEKO_DESKTOP_RUNTIME__: !opt.web,
        live2dManager: {
            currentModel: opt.noModel ? null : model,
            isLocked: !!opt.locked,
            isLive2DPeekActive: () => active,
            getLive2DPeekHostStageInfo: () => active && ({ phase: 'peeking' }),
        },
        edgePeekLockEnabled: !!opt.edgeLock,
        nekoWidgetMode: {
            isEnabled: () => enabled,
            isStealthEnabled: () => !!opt.stealth,
            setEnabled: () => assert.fail('The lesson must never write settings'),
        },
    };
    const group = () => ({
        insertRow() {
            const cells = [];
            rows.push(cells);
            return { append: c => cells.push(c), insertCell() { const c = {}; cells.push(c); return c; } };
        },
    });
    const document = {
        createElement(tag) {
            assert.ok(['figure', 'figcaption', 'table', 'th'].includes(tag));
            return { append() {}, createTHead: group, createTBody: group, classList: { add() {} } };
        },
    };
    vm.runInNewContext(read(lesson(day) + '.js'), { window: host, document });
    const step = key => {
        assert.equal(copy.steps[key]?.length, 2, key);
        if (opt.abort === key) throw new Error('lesson cancelled');
        return key !== opt.skip;
    };
    const anchor = {}, returned = [];
    const signal = new AbortController().signal;
    host.NekoYui15Relay = { returnFromCard: current => returned.push(current === signal) };
    let settingsVisible = opt.preexisting;
    const t = {
        signal,
        anchor, lang, copy,
        find: selector => selector === '#neko-settings-window' && settingsVisible ? {} : null,
        prop(node) { sheets.add(node); return () => assert.ok(sheets.delete(node)); },
        async wait() {}, async waitFor(fn) { return fn() || null; },
        async say(id, pose) { assert.ok(pose); spoken.push(id); },
        async choice(key, ids) {
            assert.ok(step(key) && ids.includes(answer));
            for (const id of ids) assert.ok(copy.labels[id]?.trim());
            return answer;
        },
        async note(key) { step(key); notes.push(key); },
        async settings(star, settings) {
            settingsVisible = !opt.settingsClosed && !opt.remote;
            events.push('menu');
            return step(star) && step(settings);
        },
        async relay(key, page, { target, onRemote }) {
            if (onRemote && opt.remote) onRemote(opt.preexisting ? 1 : Date.now());
            events.push(page + '.' + target);
            if (!step(key)) return false;
            if (target === 'edgePeek') enabled = !opt.pending;
            if (target === 'lollipop') picked = true;
            if (target === 'variant' || target === 'drag') assert.ok(picked);
            return true;
        },
        async act(key, target, opts) {
            events.push(key);
            assert.equal(target, anchor);
            assert.equal(opts.event, 'pointerup');
            assert.equal(opts.guard(), false);
            if (!step(key)) return false;
            if (opt.missed === key) return true; // pointerup alone is not proof
            active = key === 'drag';
            assert.equal(opts.until(), true);
            return true;
        },
    };
    return { events, spoken, notes, sheets, rows, returned, run: () => host.Yui15Lessons[day](t) };
}

const visit = ['menu', 'settings.avatar', 'settings.edgePeek', 'settings.close'];
const editor = ['menu', 'settings.character', 'settings.card', 'character.currentCard', 'character.maker',
    'card_maker.lollipop', 'card_maker.drag', 'card_maker.variant', 'settings.close'];

test('9 and 10 use both endings and the original voiced lines in all eight languages', async () => {
    for (const lang of langList) {
        const bank = JSON.parse(read('dialogue/' + lang + '.json'));
        for (const day of [9, 10]) {
            const copy = copyFor(day, lang);
            for (const key of ['steps', 'labels']) {
                assert.deepEqual(Object.keys(copy[key]), Object.keys(copyFor(day, 'zh-CN')[key]));
            }
            for (const text of [copy.title, copy.intro, copy.outro, ...Object.values(copy.steps).flat(),
                ...Object.values(copy.labels)]) {
                assert.ok(text.trim() && !/[{}]|主人|搭档|搭檔|老师|老師/.test(text), lang);
            }
            for (const answer of Object.keys(copy.labels)) {
                const s = setup(day, answer, { lang });
                await s.run();
                const expected = day === 9 ? [904, 905, 901, answer === 'stay' ? 902 : 903]
                    : [1004, 1006, 1005, 1001, answer === 'restore' ? 1002 : 1003];
                assert.deepEqual(s.spoken, expected);
                assert.deepEqual(s.notes, []);
                assert.equal(s.sheets.size, 0);
                if (day === 9) {
                    assert.deepEqual(s.events, [...visit, 'drag', ...(answer === 'back' ? ['pull'] : [])]);
                    assert.equal(s.rows.length, 4);
                    assert.ok(s.rows.every(row => row.length === 3 && row.every(cell => cell.textContent.trim())));
                    assert.match(s.rows[1][2].textContent, /9:40/);
                } else {
                    assert.deepEqual(s.events, [...editor, ...(answer === 'restore' ? ['card_maker.variant'] : []),
                        'card_maker.close']);
                }
                for (const id of expected) {
                    const key = '2-' + id, clip = bank[key];
                    assert.ok(clip.text && clip.duration > 0 && clip.frames.length && clip.cues.length);
                    const file = path.resolve(root, '../../assets/tutorial/yui15', lang, key + '.mp3');
                    assert.ok(fs.statSync(file).size > 1024);
                }
            }
        }
    }
});

test('9 keeps the itinerary and the invitation when the desktop control is unavailable', async () => {
    for (const opt of [{ web: true }, { noModel: true }, { skip: 'star' }, { skip: 'avatar' },
        { skip: 'enable' }, { skip: 'close' }, { pending: true }, { locked: true }, { stealth: true },
        { skip: 'drag' }, { missed: 'drag' }]) {
        const s = setup(9, 'back', opt);
        await s.run();
        assert.deepEqual(s.notes, [opt.web || opt.noModel ? 'unavailable' : 'notMoved']);
        assert.ok(!s.events.includes('pull'));
        if (opt.web || opt.noModel) assert.deepEqual(s.events, []);
        if (opt.pending || opt.locked || opt.stealth) assert.ok(!s.events.includes('drag'));
        assert.deepEqual(s.spoken, [904, 905, 901, 903]);
        assert.equal(s.sheets.size, 0);
    }
});

test('9 respects edge lock, previously anchored avatars and aborted visits', async () => {
    for (const opt of [{ peeking: true, edgeLock: true }, { peeking: true, missed: 'pull' },
        { peeking: true, skip: 'pull' }]) {
        const s = setup(9, 'back', opt);
        await s.run();
        assert.deepEqual(s.events, opt.edgeLock ? [] : ['pull']);
        assert.deepEqual(s.notes, ['stillAtEdge']);
    }
    const locked = setup(9, 'back', { edgeLock: true, skip: 'unlock' });
    await locked.run();
    assert.deepEqual(locked.events, [...visit.slice(0, 3), 'settings.edgeUnlock', 'settings.close', 'drag']);
    assert.deepEqual(locked.notes, ['stillAtEdge']);
    const s = setup(9, 'stay', { abort: 'enable' });
    await assert.rejects(s.run(), /cancelled/);
    assert.equal(s.sheets.size, 0);
    assert.deepEqual(s.spoken, [904, 905]);
});

test('10 requires real navigation and a selected sticker before variant practice', async () => {
    for (const key of ['star', 'settings', 'character', 'card', 'select', 'edit', 'sugar']) {
        const s = setup(10, 'restore', { skip: key });
        await s.run();
        assert.deepEqual(s.notes, ['unavailable']);
        assert.ok(!s.events.includes('card_maker.variant') && !s.events.includes('card_maker.drag'));
        assert.deepEqual(s.spoken, [1004, 1006, 1005, 1001, 1002]);
    }
});

test('10 does not confirm a skipped drag or repeat a failed first switch', async () => {
    for (const skip of ['drag', 'bite', 'repair']) {
        const s = setup(10, 'restore', { skip });
        await s.run();
        assert.deepEqual(s.notes, [skip === 'drag' ? 'placement' : 'unchanged']);
        assert.equal(s.events.filter(action => action === 'card_maker.variant').length, skip === 'bite' ? 1 : 2);
        assert.equal(s.events.at(-1), 'card_maker.close');
    }
    const s = setup(10, 'keep', { abort: 'sugar' });
    await assert.rejects(s.run(), /cancelled/);
    assert.deepEqual(s.spoken, [1004]);
});

test('10 only asks to dismiss the actual settings window and keeps the editor for the second variant', async () => {
    const closed = setup(10, 'keep', { settingsClosed: true });
    await closed.run();
    assert.equal(closed.events.includes('settings.close'), false);
    const skipped = setup(10, 'restore', { skip: 'returnHome' });
    await skipped.run();
    assert.deepEqual(skipped.events.slice(-3), ['settings.close', 'card_maker.variant', 'card_maker.close']);
});

test('10 hands back only its own settings and waits for a real exit from the maker', async () => {
    for (const remote of [false, true]) for (const preexisting of [false, true]) {
        for (const skip of ['sugar', 'leave', undefined]) {
            const s = setup(10, 'keep', { remote, preexisting, skip });
            await s.run();
            assert.equal(s.events.includes('settings.close'), !preexisting);
            assert.deepEqual(s.returned, skip === 'leave' ? [] : [true]);
        }
    }
});

function frame(day, side = 'left', width = 1920) {
    const layer = { dataset: {}, hasAttribute: name => name === 'data-card-window' && !!layer.editor };
    const bars = [];
    const camera = {
        active: false, placements: 0,
        place() { this.active = true; this.placements++; },
        restore() { this.active = false; },
    };
    const window = {
        Yui15Layouts: {}, Yui15ActorFrame: { create: () => camera },
        innerWidth: width, innerHeight: Math.round(width * 9 / 16),
        addEventListener() {},
        document: { getElementById: id => id === 'live2d-floating-buttons' ? {dataset: {nkSide:side}} : layer },
        NekoYui15Chat: {place(bar) { bars.push(bar); }},
    };
    const context = vm.createContext({window});
    for (const script of ['framing.js', 'layouts/' + String(day).padStart(2, '0') + '.js']) {
        vm.runInContext(read(script), context);
    }
    const view = {layer, move() {}};
    const controller = window.Yui15Framing.create({day, signal:new AbortController().signal, view});
    const step = name => { controller.step(name); return controller.layout; };
    const line = id => { controller.line('2-' + id, false); return controller.layout; };
    return {camera, layer, step, line, bars};
}

test('9 releases the camera before dragging and never takes the model back from either edge', () => {
    for (const side of ['left', 'right']) {
        const {camera, layer, step, line, bars} = frame(9, side);
        const {actor:anchor,bar} = step('intro');
        assert.ok(bar);
        assert.equal(layer.dataset.frame, side);
        for (const shot of [line(904), line(905), step('star'), step('settings')]) {
            assert.deepEqual(shot.actor, anchor);
            assert.ok(Math.abs(shot.card.x - anchor.x) > .2);
        }
        const count = camera.placements;
        for (const shot of [step('avatar'), step('enable'), step('unlock'), step('close'), step('drag'),
            step('unavailable'), step('notMoved'), line(901), step('choice'), line(902), line(903),
            step('pull'), step('stillAtEdge'), step('outro')]) assert.equal(shot.actor, null);
        assert.deepEqual(bars,[bar,null],'only the greeting borrows chat');
        assert.equal(camera.placements, count);
        assert.equal(camera.active, false);
    }
});

test('10 keeps both story branches outside the central maker and falls back to the opening if declined', () => {
    for (const width of [1680, 1920, 2560]) for (const side of ['left', 'right']) {
        const {layer, step, line, bars} = frame(10, side, width);
        const intro = step('intro');
        assert.ok(intro.bar);
        assert.deepEqual(line(1004), intro);
        const base = step('star');
        assert.equal(base.bar,null);
        assert.deepEqual(base.actor,intro.actor);
        assert.deepEqual(step('settings'),base);
        assert.deepEqual(step('unavailable'), base);
        assert.deepEqual(line(1006), base);
        assert.deepEqual(step('choice'), base);
        const shared = step('character');
        assert.deepEqual(step('card'),shared);
        layer.editor = true;
        const edge = (width - 1240) / 2;
        for (const shot of [step('select'), step('edit'), step('sugar'), line(1006), step('drag'),
            line(1005), step('bite'), step('returnHome'), line(1001), step('choice'), step('repair'),
            line(1002), line(1003), step('leave'), step('outro')]) {
            const cardX = (side === 'left' ? shot.card.x : 1 - shot.card.x) * width;
            const headX = (side === 'left' ? shot.actor.x : 1 - shot.actor.x) * width;
            assert.ok(cardX + Math.min(364, edge - 44) / 2 < edge);
            assert.ok(headX > width - edge && headX < width);
            assert.equal(layer.dataset.frame, side);
            assert.equal(shot.bar, null);
            assert.deepEqual(shot.actor,shared.actor);
        }
        assert.deepEqual(bars,[intro.bar,null],'the editor never requests a chat exercise');
    }
});
