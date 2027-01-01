'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const base = path.resolve(__dirname, '../../static/tutorial/yui15');
const load = file => fs.readFileSync(path.join(base, file), 'utf8');
const copy = (day, lang) => JSON.parse(load('lessons/0' + day + '/' + lang + '.json'));
const ids = {
    5: [501, 502, 503, 504, 505, 506],
    6: [601, 602, 603, 604, 605, 606, 607],
};
const endings = { lend: [507, 508], reject: [509, 510], report: [613, 612], toast: [610, 611] };

function rehearsal(day, { skip, offline, answer, abort, lang = 'zh-CN', side, width = 1360, height = 720 } = {}) {
    const actions = [], spoken = [], notes = [], props = new Set();
    const node = () => Object.assign(new EventTarget(), { closest: () => ({ dataset: { frame: side } }), classList: { add() {} }, setAttribute() {} });
    const power = node(), expand = node(), stop = node(), controller = new AbortController();
    let open = false, tasks, destroyed = 0, options, menu = false;
    const gemVisible = {};
    const window = { Yui15Lessons: {}, innerHeight: height, innerWidth: width, NekoUI: {} };
    if (!offline) window.NekoHudView = {
        create(host, opts) {
            assert.ok(props.has(host));
            options = opts;
            return {
                root: { querySelector: s => s === '.nkm-star' && expand },
                list: { querySelector: s => s === '.nkh-stop' && stop },
                isOpen: () => open, isMoving: () => false,
                setTasks(list) { tasks = list; }, destroy() { destroyed++; },
            };
        },
    };
    vm.runInNewContext(load('lessons/0' + day + '.js'), { window, document: { createElement: node } });
    const data = copy(day, lang);
    const confirm = key => {
        assert.ok(data.steps[key]?.length === 2, key);
        actions.push(key);
        if (abort === key) { controller.abort(); throw new Error('cancel'); }
        return !offline && key !== skip;
    };
    const t = {
        signal: controller.signal, label: id => data.labels[id],
        prop(el) { props.add(el); return () => props.delete(el); },
        find: s => menu && (s.endsWith('power-go') ? power : true),
        waitFor: async p => p() || null, wait: async () => {},
        async say(id, pose) {
            assert.ok(pose);
            if (day === 5 && props.size) gemVisible[id] = ![...props][0].hidden;
            spoken.push(id);
        },
        async note(key) { assert.ok(data.steps[key]); notes.push(key); },
        async choice(key, names) { assert.ok(data.steps[key]); assert.ok(names.every(n => data.labels[n])); return answer; },
        async relay(key, route, { target }) {
            gemVisible[key] = ![...props][0].hidden;
            const destinations = { character: 'settings.character', model: 'settings.model',
                modelSettings: 'model.modelSettings', chooseExpr: 'model.expression',
                pickExpression: 'model.pickExpression',
                play: 'model.preview', revert: 'model.close', back: 'settings.close' };
            assert.equal(route + '.' + target, destinations[key]);
            return confirm(key);
        },
        async act(key, el, opt) {
            if (!confirm(key)) return false;
            if (key === 'star') menu = true;
            if (key === 'power') { assert.equal(el, power); assert.equal(opt.block, true); }
            if (key === 'fold') menu = false;
            if (key === 'sill') {
                assert.equal(el(), expand);
                assert.equal(tasks.length, 1);
                assert.equal(tasks[0].title, data.labels.task);
                assert.equal(options.onStop({ id: 'unrelated' }), false);
                open = true;
            }
            if (key === 'stop') {
                assert.equal(el(), stop);
                assert.equal(options.onStop(tasks[0]), true);
                assert.equal(tasks.length, 0);
            }
            return true;
        },
    };
    return { run: () => window.Yui15Lessons[day](t), actions, spoken, notes, props, gemVisible, place: () => options.storage.load(), destroyed: () => destroyed };
}

test('both branches use the recorded lines and translated controls in all eight languages', async () => {
    for (const lang of ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'es', 'ru', 'pt']) {
        const bank = JSON.parse(load('dialogue/' + lang + '.json'));
        for (const day of [5, 6]) {
            const data = copy(day, lang), ref = copy(day, 'zh-CN');
            for (const key of ['steps', 'labels']) assert.deepEqual(Object.keys(data[key]), Object.keys(ref[key]));
            assert.ok([data.title, data.intro, data.outro, ...Object.values(data.steps).flat(),
                ...Object.values(data.labels)].every(x => typeof x === 'string' && x.trim()));
            for (const answer of day === 5 ? ['lend', 'reject'] : ['report', 'toast']) {
                const s = rehearsal(day, { lang, answer });
                await s.run();
                assert.deepEqual(s.spoken, ids[day].concat(endings[answer]));
                assert.ok(s.spoken.every(n => bank['1-' + n]?.text && bank['1-' + n].duration > 0));
                assert.deepEqual(s.actions, day === 5 ? ['star', 'settings', 'character', 'model', 'modelSettings', 'chooseExpr', 'pickExpression', 'play', 'revert', 'back']
                    : ['star', 'power', 'fold', 'sill', 'stop']);
                assert.equal(s.props.size, 0);
                assert.equal(s.destroyed(), day === 6 ? 1 : 0);
            }
        }
    }
});

test('a skipped model step cannot report a preview and a missing host still permits either story', async () => {
    for (const skip of ['star', 'settings', 'character', 'model', 'modelSettings', 'chooseExpr', 'pickExpression', 'play']) {
        const s = rehearsal(5, { skip, answer: 'reject' });
        await s.run();
        assert.equal(s.actions.at(-1), skip);
        assert.deepEqual(s.notes, ['withoutPreview']);
        assert.deepEqual(s.spoken, ids[5].concat(endings.reject));
    }
    for (const day of [5, 6]) {
        const s = rehearsal(day, { offline: true });
        await s.run();
        assert.deepEqual(s.actions, ['star']);
        assert.deepEqual(s.notes, day === 5 ? ['withoutPreview'] : ['withoutConsole', 'withoutHud']);
        assert.deepEqual(s.spoken, ids[day]);
        assert.equal(s.props.size, 0);
    }
});

test('skipping a control never opens the console or stops another task', async () => {
    for (const skip of ['star', 'power', 'sill', 'stop']) {
        const s = rehearsal(6, { skip, answer: 'toast' });
        await s.run();
        if (skip === 'star' || skip === 'power') assert.ok(s.notes.includes('withoutConsole') && !s.actions.includes('fold'));
        if (skip === 'sill') assert.ok(!s.actions.includes('stop') && s.notes.includes('withoutHud'));
        assert.equal(s.destroyed(), 1);
        assert.deepEqual(s.spoken, ids[6].concat(endings.toast));
    }
});

test('cancelling a lesson releases the rehearsal view and props immediately', async () => {
    for (const [day, abort] of [[5, 'play'], [6, 'power'], [6, 'sill'], [6, 'stop']]) {
        const s = rehearsal(day, { abort });
        await assert.rejects(s.run, /cancel/);
        assert.equal(s.props.size, 0);
        assert.equal(s.destroyed(), abort === 'sill' || abort === 'stop' ? 1 : 0);
    }
});

function framing(day) {
    const window = { Yui15Layouts: {} };
    vm.runInNewContext(load('layouts/0' + day + '.js'), { window });
    return window.Yui15Layouts[day];
}

test('the guide holds its camera while a real menu or practice control is active', () => {
    const five = framing(5), six = framing(6);
    for (const [plan, id, group] of [
        [five, 503, ['star', 'settings']],
        [six, 603, ['star', 'power', 'fold']],
        [six, 604, ['sill', 'stop']],
    ]) {
        for (const key of group) assert.deepEqual(plan.steps[key], plan.lines[id]);
    }
    assert.deepEqual(six.lines[605], six.steps.sill);
    assert.deepEqual(six.lines[606], six.steps.stop);
    assert.deepEqual(five.lines[506], five.steps.choice);
    assert.deepEqual(six.lines[607], six.steps.choice);
    assert.ok(six.lines[611].actor.x < six.lines[610].actor.x);
    for (const [day, plan] of [[5, five], [6, six]]) {
        for (const key of Object.keys(copy(day, 'zh-CN').steps)) assert.ok(plan.steps[key], key);
        const lines = day === 5 ? [...endings.lend, ...endings.reject] : [...endings.report, ...endings.toast];
        for (const id of ids[day].concat(lines)) assert.ok(plan.lines[id], String(id));
    }
});

test('the jewel clears both settings layers and returns for the reply', async () => {
    const s = rehearsal(5, { answer: 'lend' });
    await s.run();
    assert.equal(s.gemVisible[505], true);
    assert.equal(s.gemVisible.revert, false);
    assert.equal(s.gemVisible.back, false);
    assert.equal(s.gemVisible[506], true);
});

test('practice window is centred under its card on both sides of the actor', async () => {
    const task = framing(6).steps.sill;
    for (const [width, height] of [[1920,1080], [1360,790], [1024,768]]) {
        for (const side of ['left', 'right']) {
            const s = rehearsal(6, { answer: 'toast', side, width, height });
            await s.run();
            const {x,y,w} = s.place();
            const center = x - 30 + w / 2;
            const wanted = (side === 'left' ? task.card.x : 1 - task.card.x) * width;
            assert.ok(Math.abs(center - wanted) <= 1);
            assert.ok(x >= 42 && x - 30 + w <= width - 12);
            assert.ok(y > task.card.y * height + 240 && y + 160 < height);
        }
    }
    const fallback = rehearsal(6, { answer: 'report' });
    await fallback.run();
    assert.deepEqual({ ...fallback.place() }, { x: 72, y: 252, w: 360 });
});
